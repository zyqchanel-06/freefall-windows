@echo off
setlocal
set "ROOT=%~dp0.."
if exist "%ROOT%\.venv\Scripts\pythonw.exe" (
  start "" "%ROOT%\.venv\Scripts\pythonw.exe" "%ROOT%\windows\run_freefall.pyw"
  exit /b 0
)
echo Freefall is not installed yet. Run windows\install.ps1 first.
pause
exit /b 1