@echo off
setlocal
cd /d "%~dp0"
if not exist "NetworkManagerWeb.exe" goto failed
set "NMWAPP=%LOCALAPPDATA%\Programs\NetworkManagerWeb"
if not exist "%NMWAPP%" mkdir "%NMWAPP%"
if errorlevel 1 goto failed
copy /y "NetworkManagerWeb.exe" "%NMWAPP%\NetworkManagerWeb.exe" >nul
if errorlevel 1 goto failed
powershell -NoProfile -Command "$s=(New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path ([Environment]::GetFolderPath('Programs')) 'Network Manager Web.lnk')); $s.TargetPath=(Join-Path $env:NMWAPP 'NetworkManagerWeb.exe'); $s.WorkingDirectory=$env:NMWAPP; $s.Save()"
if errorlevel 1 goto failed
echo Installato. Apri Network Manager Web dal menu Start.
pause
exit /b 0
:failed
echo Installazione fallita. Estrarre lo ZIP e chiudere eventuali istanze prima di riprovare.
pause
exit /b 1
