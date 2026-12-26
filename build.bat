@echo off
rem Builds dist\om-san-emu.exe on this PC. Needs Python 3 from python.org and, this once, the internet.
rem   build.bat            asks whether to include movies
rem   build.bat --movies   includes them; build.bat --plain does not. Neither asks
cd /d "%~dp0"
where py >nul 2>nul || (echo Python was not found. Install it from https://www.python.org/downloads/ and try again. & pause & exit /b 1)
py -3 packaging\build.py %*
if errorlevel 1 (pause & exit /b 1)
if "%~1"=="" (explorer dist & pause)
exit /b 0
