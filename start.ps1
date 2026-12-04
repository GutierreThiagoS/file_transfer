$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$port = if ($env:PORT) { $env:PORT } else { "8000" }
.\.venv\Scripts\python -m uvicorn app.main:app --host 0.0.0.0 --port $port --timeout-keep-alive 120
