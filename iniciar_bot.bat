@echo off
cd /d "%~dp0"
if not exist config.env (
  copy config.env.example config.env >nul
  echo Se creo config.env. Completalo con tu usuario y clave y volve a ejecutar.
  notepad config.env
  pause
  exit /b
)
pip install -r requirements.txt --quiet
start "" dashboard.html
REM El bot queda corriendo: no cierres esta ventana (podes minimizarla)
python ypf_ruta_bot.py --ver
pause
