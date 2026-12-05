@echo off
cd /d "%~dp0"
if exist "F:\Argus\.venv\Scripts\pythonw.exe" (
  start "Local Agent" "F:\Argus\.venv\Scripts\pythonw.exe" "%~dp0launcher.py"
  exit /b
)
where pyw >nul 2>nul
if not errorlevel 1 (
  start "Local Agent" pyw -3 "%~dp0launcher.py"
  exit /b
)
where python >nul 2>nul
if not errorlevel 1 (
  python "%~dp0launcher.py"
  if errorlevel 1 pause
  exit /b
)
echo Python 3.10+ not found. Install Python with Tcl/Tk or edit start.cmd.
pause
