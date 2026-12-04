"""
API de upload/download de arquivos grandes (16 GB+).

Como funciona:
- O upload e' feito em pedacos (chunks). O navegador fatia o arquivo e envia
  cada pedaco com PUT; o servidor grava direto no disco (nada fica na memoria).
- O upload e' retomavel: se cair a conexao ou fechar a aba, basta selecionar o
  mesmo arquivo de novo que ele continua de onde parou.
- O download usa streaming com suporte a Range (retomavel em gerenciadores de
  download, curl -C -, wget -c, etc.).
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import time
import uuid
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

# ---------------------------------------------------------------------------
# Configuracao (variaveis de ambiente)
# ---------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("DATA_DIR", BASE_DIR / "data")).resolve()
UPLOADS_DIR = DATA_DIR / "uploads"  # uploads em andamento (.part)
FILES_DIR = DATA_DIR / "files"  # arquivos concluidos

# 0 = sem limite (so' o espaco livre em disco limita)
MAX_FILE_SIZE = int(float(os.getenv("MAX_FILE_SIZE_GB", "0")) * 1024**3)
CHUNK_SIZE = int(os.getenv("CHUNK_SIZE_MB", "32")) * 1024**2
# Espaco livre minimo que deve sobrar no disco depois do upload
DISK_RESERVE = int(float(os.getenv("DISK_RESERVE_GB", "1")) * 1024**3)
# Se definido, exige "Authorization: Bearer <token>" (ou ?token= no download)
API_TOKEN = os.getenv("API_TOKEN", "")

WRITE_BUFFER = 4 * 1024**2  # grava no disco em blocos de 4 MB

UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
FILES_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="File Transfer", version="1.0.0")
_locks: dict[str, asyncio.Lock] = {}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def require_token(
    authorization: str | None = Header(default=None),
    token: str | None = Query(default=None),
) -> None:
    if not API_TOKEN:
        return
    supplied = token
    if authorization and authorization.lower().startswith("bearer "):
        supplied = authorization[7:]
    if supplied != API_TOKEN:
        raise HTTPException(status_code=401, detail="Token invalido")


def _valid_id(value: str) -> str:
    try:
        return uuid.UUID(value).hex
    except ValueError:
        raise HTTPException(status_code=404, detail="Nao encontrado")


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _upload_paths(upload_id: str) -> tuple[Path, Path]:
    return UPLOADS_DIR / f"{upload_id}.part", UPLOADS_DIR / f"{upload_id}.json"


def _file_paths(file_id: str) -> tuple[Path, Path]:
    return FILES_DIR / f"{file_id}.bin", FILES_DIR / f"{file_id}.json"


def _load_upload(upload_id: str) -> tuple[dict, Path, Path]:
    upload_id = _valid_id(upload_id)
    part, meta_path = _upload_paths(upload_id)
    if not meta_path.exists() or not part.exists():
        raise HTTPException(status_code=404, detail="Upload nao encontrado")
    return _read_json(meta_path), part, meta_path


def _upload_status(meta: dict, part: Path) -> dict:
    return {
        "upload_id": meta["id"],
        "filename": meta["filename"],
        "size": meta["size"],
        "received": part.stat().st_size,
    }


def _clean_filename(name: str) -> str:
    name = name.replace("\\", "/").split("/")[-1].strip()
    name = "".join(c for c in name if c >= " " and c not in '<>:"|?*')
    return name[:255] or "arquivo"


# ---------------------------------------------------------------------------
# Modelos
# ---------------------------------------------------------------------------
class UploadInit(BaseModel):
    filename: str = Field(min_length=1, max_length=1024)
    size: int = Field(ge=0)
    content_type: str | None = None


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------
@app.get("/api/config")
def config() -> dict:
    usage = shutil.disk_usage(DATA_DIR)
    return {
        "chunk_size": CHUNK_SIZE,
        "max_file_size": MAX_FILE_SIZE or None,
        "auth_required": bool(API_TOKEN),
        "disk_free": usage.free,
    }


@app.post("/api/uploads", dependencies=[Depends(require_token)])
def create_upload(body: UploadInit) -> dict:
    if MAX_FILE_SIZE and body.size > MAX_FILE_SIZE:
        raise HTTPException(
            status_code=413,
            detail=f"Arquivo maior que o limite de {MAX_FILE_SIZE / 1024**3:.1f} GB",
        )
    free = shutil.disk_usage(DATA_DIR).free
    if body.size + DISK_RESERVE > free:
        raise HTTPException(
            status_code=507,
            detail=f"Espaco insuficiente no servidor ({free / 1024**3:.1f} GB livres)",
        )

    upload_id = uuid.uuid4().hex
    part, meta_path = _upload_paths(upload_id)
    part.touch()
    meta = {
        "id": upload_id,
        "filename": _clean_filename(body.filename),
        "size": body.size,
        "content_type": body.content_type or "application/octet-stream",
        "created_at": time.time(),
    }
    _write_json(meta_path, meta)
    return _upload_status(meta, part)


@app.get("/api/uploads/{upload_id}", dependencies=[Depends(require_token)])
def upload_status(upload_id: str) -> dict:
    meta, part, _ = _load_upload(upload_id)
    return _upload_status(meta, part)


@app.put("/api/uploads/{upload_id}", dependencies=[Depends(require_token)])
async def upload_chunk(upload_id: str, request: Request, offset: int = Query(ge=0)) -> dict:
    """Recebe um pedaco do arquivo. `offset` precisa ser igual ao total ja' recebido."""
    meta, part, _ = _load_upload(upload_id)
    lock = _locks.setdefault(meta["id"], asyncio.Lock())
    if lock.locked():
        raise HTTPException(status_code=409, detail="Outro pedaco ja' esta' sendo enviado")

    async with lock:
        received = part.stat().st_size
        if offset != received:
            # O cliente deve consultar o status e continuar de `received`
            raise HTTPException(
                status_code=409,
                detail={"message": "Offset incorreto", "received": received},
            )

        size = meta["size"]
        f = await run_in_threadpool(open, part, "ab")
        buffer = bytearray()
        try:
            async for data in request.stream():
                if received + len(buffer) + len(data) > size:
                    raise HTTPException(status_code=400, detail="Dados alem do tamanho do arquivo")
                buffer += data
                if len(buffer) >= WRITE_BUFFER:
                    await run_in_threadpool(f.write, bytes(buffer))
                    received += len(buffer)
                    buffer.clear()
        finally:
            # Mesmo se a conexao cair, grava o que chegou (o upload continua dali)
            if buffer:
                await run_in_threadpool(f.write, bytes(buffer))
            await run_in_threadpool(f.close)

    return _upload_status(meta, part)


@app.post("/api/uploads/{upload_id}/complete", dependencies=[Depends(require_token)])
def complete_upload(upload_id: str) -> dict:
    meta, part, meta_path = _load_upload(upload_id)
    received = part.stat().st_size
    if received != meta["size"]:
        raise HTTPException(
            status_code=409,
            detail={"message": "Upload incompleto", "received": received},
        )
    blob, file_meta_path = _file_paths(meta["id"])
    os.replace(part, blob)
    info = {
        "id": meta["id"],
        "filename": meta["filename"],
        "size": meta["size"],
        "content_type": meta["content_type"],
        "uploaded_at": time.time(),
    }
    _write_json(file_meta_path, info)
    meta_path.unlink(missing_ok=True)
    _locks.pop(meta["id"], None)
    return info


@app.delete("/api/uploads/{upload_id}", dependencies=[Depends(require_token)])
def cancel_upload(upload_id: str) -> dict:
    upload_id = _valid_id(upload_id)
    for p in _upload_paths(upload_id):
        p.unlink(missing_ok=True)
    _locks.pop(upload_id, None)
    return {"ok": True}


@app.get("/api/files", dependencies=[Depends(require_token)])
def list_files() -> list[dict]:
    files = []
    for meta_path in FILES_DIR.glob("*.json"):
        try:
            files.append(_read_json(meta_path))
        except (OSError, ValueError):
            continue
    return sorted(files, key=lambda f: f["uploaded_at"], reverse=True)


@app.get("/api/files/{file_id}/download", dependencies=[Depends(require_token)])
def download_file(file_id: str) -> FileResponse:
    file_id = _valid_id(file_id)
    blob, meta_path = _file_paths(file_id)
    if not blob.exists() or not meta_path.exists():
        raise HTTPException(status_code=404, detail="Arquivo nao encontrado")
    meta = _read_json(meta_path)
    # FileResponse faz streaming do disco e suporta Range (download retomavel)
    return FileResponse(
        blob,
        filename=meta["filename"],
        media_type=meta.get("content_type") or "application/octet-stream",
    )


@app.delete("/api/files/{file_id}", dependencies=[Depends(require_token)])
def delete_file(file_id: str) -> dict:
    file_id = _valid_id(file_id)
    blob, meta_path = _file_paths(file_id)
    if not meta_path.exists():
        raise HTTPException(status_code=404, detail="Arquivo nao encontrado")
    blob.unlink(missing_ok=True)
    meta_path.unlink(missing_ok=True)
    return {"ok": True}


# Front-end (index.html) servido na raiz
app.mount("/", StaticFiles(directory=BASE_DIR / "static", html=True), name="static")
