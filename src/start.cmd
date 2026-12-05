@echo off
cd /d "%~dp0"
where py.exe >nul 2>nul
if errorlevel 1 (
  echo Windows x64 CPython 3.13 and the Python Launcher are required.
  exit /b 1
)
py.exe -3.13 -I -B "%~dp0launcher.py" %*
