@echo off
cd /d "%~dp0"
if "%PORT%"=="" set PORT=8000
echo Abrindo em http://localhost:%PORT%  (feche esta janela para parar)
start "" http://localhost:%PORT%
".venv\Scripts\python.exe" -m uvicorn app.main:app --host 0.0.0.0 --port %PORT% --timeout-keep-alive 120
pause
