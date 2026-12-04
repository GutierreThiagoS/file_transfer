# Giga File Transfer

API em Python (FastAPI) + página web para **upload e download de arquivos grandes** (16 GB, 100 GB… sem limite fixo).

## Como rodar

```powershell
cd giga-file-transfer
py -3 -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\start.ps1
```

Abra <http://localhost:8000>. Para acessar de outra máquina da rede, use `http://IP-DA-MAQUINA:8000` (o `start.ps1` escuta em `0.0.0.0`; libere a porta no firewall do Windows).

## Configuração (variáveis de ambiente)

| Variável | Padrão | O que faz |
|---|---|---|
| `MAX_FILE_SIZE_GB` | `0` (sem limite) | Tamanho máximo por arquivo. Ex.: `16`, `100` |
| `DATA_DIR` | `./data` | Onde os arquivos ficam salvos |
| `CHUNK_SIZE_MB` | `32` | Tamanho de cada pedaço do upload |
| `DISK_RESERVE_GB` | `1` | Espaço livre mínimo que deve sobrar no disco |
| `API_TOKEN` | vazio | Se definido, exige token (a página pede na primeira vez) |
| `PORT` | `8000` | Porta (usada pelo `start.ps1`) |

Exemplo com limite de 16 GB e token:

```powershell
$env:MAX_FILE_SIZE_GB = "16"; $env:API_TOKEN = "minha-senha"; .\start.ps1
```

## Por que aguenta arquivos enormes

- **Upload em pedaços**: o navegador fatia o arquivo (32 MB por vez) e o servidor grava direto no disco. Nada é carregado inteiro na memória.
- **Retomável**: se a conexão cair, o front tenta de novo sozinho (até 20 vezes). Se fechar a aba, é só selecionar o mesmo arquivo de novo que ele continua de onde parou. Também tem botão Pausar/Continuar.
- **Download em streaming com Range**: dá para retomar downloads (navegador, `curl -C -`, `wget -c`, gerenciadores de download).
- Antes de começar, o servidor confere se há espaço em disco suficiente.

## API

| Método | Rota | Descrição |
|---|---|---|
| `GET` | `/api/config` | Limites e espaço livre |
| `POST` | `/api/uploads` | Inicia upload `{"filename", "size"}` → `upload_id` |
| `GET` | `/api/uploads/{id}` | Quanto já foi recebido (`received`) |
| `PUT` | `/api/uploads/{id}?offset=N` | Envia um pedaço (corpo binário). `N` = bytes já recebidos |
| `POST` | `/api/uploads/{id}/complete` | Finaliza o upload |
| `DELETE` | `/api/uploads/{id}` | Cancela upload em andamento |
| `GET` | `/api/files` | Lista arquivos |
| `GET` | `/api/files/{id}/download` | Baixa (aceita `Range`) |
| `DELETE` | `/api/files/{id}` | Exclui |

Documentação interativa: <http://localhost:8000/docs>.

### Baixar pelo terminal

```powershell
curl.exe -OJ -C - http://localhost:8000/api/files/<id>/download
```

## Observações para produção

- Se colocar atrás de **Nginx**, ajuste `client_max_body_size 64m;` (ou maior que `CHUNK_SIZE_MB`) e `proxy_request_buffering off;`.
- Use HTTPS se for expor na internet, e defina `API_TOKEN`.
- Uploads abandonados ficam em `data/uploads/*.part`; pode apagar os antigos manualmente.
