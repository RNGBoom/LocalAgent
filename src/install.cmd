@echo off
cd /d "%~dp0"
call "%~dp0start.cmd" --install
if errorlevel 1 pause
