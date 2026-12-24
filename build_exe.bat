@echo off
rem Builds dist\om-san-emu.exe on this PC. Needs Python 3 from python.org and, this once, the internet.
cd /d "%~dp0"
where py >nul 2>nul || (echo Python was not found. Install it from https://www.python.org/downloads/ and try again. & pause & exit /b 1)
if not exist .venv\Scripts\python.exe py -3 -m venv .venv || goto failed
.venv\Scripts\python -m pip install --upgrade -r requirements.txt pyinstaller || goto failed
.venv\Scripts\python -m PyInstaller --noconfirm --clean packaging\om-san-emu.spec || goto failed
echo Checking the program...
start /wait "" dist\om-san-emu.exe --self-test
if errorlevel 1 goto failed
echo.
echo Done: %cd%\dist\om-san-emu.exe
echo Copy it wherever you like. It needs neither Python nor the internet.
explorer dist
pause
exit /b 0
:failed
echo.
echo The build did not finish. The lines above say why.
pause
exit /b 1
