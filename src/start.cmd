@echo off
cd /d "%~dp0"
setlocal
set "LA_PY="
where py.exe >nul 2>nul
if not errorlevel 1 (
  py.exe -3.13 -I -c "import sys,platform; assert sys.version_info[:2]==(3,13) and sys.maxsize>2**32" >nul 2>nul
  if not errorlevel 1 set "LA_PY=py.exe -3.13"
)
if not defined LA_PY (
  where python.exe >nul 2>nul
  if not errorlevel 1 (
    python.exe -I -c "import sys; assert sys.version_info[:2]==(3,13) and sys.maxsize>2**32" >nul 2>nul
    if not errorlevel 1 set "LA_PY=python.exe"
  )
)
if not defined LA_PY (
  echo Install Windows x64 CPython 3.13 with Python Launcher from python.org, then retry.
  pause
  exit /b 1
)
if "%~1"=="" goto desktop
%LA_PY% -I -B "%~dp0launcher.py" %*
exit /b %errorlevel%
:desktop
%LA_PY% -I -B "%~dp0launcher.py" --guided
set "LA_EXIT=%errorlevel%"
if not "%LA_EXIT%"=="0" pause
exit /b %LA_EXIT%
