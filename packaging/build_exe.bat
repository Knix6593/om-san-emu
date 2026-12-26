@echo off
rem Builds dist\om-san-emu.exe on this PC. Needs Python 3 from python.org and, this once, the internet.
rem   build_exe.bat          asks whether to include movies
rem   build_exe.bat movies   includes them; build_exe.bat plain does not. Neither asks
cd /d "%~dp0.."
set OM_SAN_EMU_MOVIES=
if /i "%~1"=="movies" set OM_SAN_EMU_MOVIES=1
if not "%~1"=="" goto chosen
echo Movies need FFmpeg. It is not part of this project; it can be downloaded from pypi.org now ("av", about 30 MB)
echo and put into your om-san-emu.exe. Keep such an .exe to yourself: the licences may not allow passing it on.
choice /c YN /n /m "Include movie recording and playback? [Y/N] "
if errorlevel 2 goto chosen
set OM_SAN_EMU_MOVIES=1
:chosen
where py >nul 2>nul || (echo Python was not found. Install it from https://www.python.org/downloads/ and try again. & pause & exit /b 1)
if not exist .venv\Scripts\python.exe py -3 -m venv .venv || goto failed
.venv\Scripts\python -m pip install --upgrade -r requirements.txt pyinstaller || goto failed
if defined OM_SAN_EMU_MOVIES .venv\Scripts\python -m pip install --upgrade -r requirements-movies.txt || goto failed
.venv\Scripts\python -m PyInstaller --noconfirm --clean packaging\om-san-emu.spec || goto failed
echo Checking the program...
start /wait "" dist\om-san-emu.exe --self-test
if errorlevel 1 goto failed
echo.
echo Done: %cd%\dist\om-san-emu.exe
if defined OM_SAN_EMU_MOVIES (echo It can record and play movies.) else (echo Without movies. Run "build_exe.bat movies" to include them.)
echo Copy it wherever you like. It needs neither Python nor the internet.
explorer dist
pause
exit /b 0
:failed
echo.
echo The build did not finish. The lines above say why.
pause
exit /b 1
