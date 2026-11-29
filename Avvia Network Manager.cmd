@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv-web\Scripts\python.exe" (
  where py >nul 2>nul
  if errorlevel 1 (
    python -m venv .venv-web
  ) else (
    py -3 -m venv .venv-web
  )
  if errorlevel 1 goto failed
)
fc /b requirements-web.txt ".venv-web\installed-requirements.txt" >nul 2>nul
if errorlevel 1 (
  ".venv-web\Scripts\python.exe" -m pip install -r requirements-web.txt
  if errorlevel 1 goto failed
  copy /y requirements-web.txt ".venv-web\installed-requirements.txt" >nul
)
".venv-web\Scripts\python.exe" run_web.py --open
if not errorlevel 1 exit /b 0
:failed
echo Avvio fallito. Verificare Python 3.10 o successivo e il messaggio precedente.
pause
exit /b 1
