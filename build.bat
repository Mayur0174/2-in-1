@echo off
rem ---------------------------------------------------------------------------
rem  DualAudio build script (Windows 10/11, 64-bit)
rem  Creates .venv, installs requirements, builds dist\DualAudio.exe and
rem  dist\DualAudio-CLI-Test.exe with PyInstaller.  If Inno Setup 6 is
rem  installed it also builds dist\DualAudio-Setup.exe.
rem ---------------------------------------------------------------------------
setlocal
cd /d "%~dp0"

rem Pick a Python 3.10+ (prefer 3.12 / 3.11 via the py launcher)
set "PY="
for %%V in (3.12 3.11 3.10 3.13) do (
    if not defined PY (
        py -%%V -c "import sys" >nul 2>&1 && set "PY=py -%%V"
    )
)
if not defined PY (
    python -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)" >nul 2>&1 && set "PY=python"
)
if not defined PY (
    echo ERROR: Python 3.10 or newer was not found. Install it from https://www.python.org/downloads/
    exit /b 1
)
echo Using %PY%

if not exist .venv (
    %PY% -m venv .venv || goto :error
)
call .venv\Scripts\activate.bat || goto :error

python -m pip install --upgrade pip || goto :error
python -m pip install -r requirements-dev.txt || goto :error

echo.
echo === Running engine tests ===
python -m pytest -q tests || echo WARNING: tests failed - continuing with the build

echo.
echo === Building DualAudio.exe ===
pyinstaller --noconfirm --clean --onefile --windowed ^
    --name DualAudio ^
    --icon assets\dualaudio.ico ^
    --add-data "assets\dualaudio.ico;assets" ^
    --version-file version_info.txt ^
    --collect-data soundcard ^
    --hidden-import _cffi_backend ^
    main.py || goto :error

echo.
echo === Building DualAudio-CLI-Test.exe ===
pyinstaller --noconfirm --onefile --console ^
    --name DualAudio-CLI-Test ^
    --icon assets\dualaudio.ico ^
    --collect-data soundcard ^
    --hidden-import _cffi_backend ^
    cli_test.py || goto :error

echo.
echo === Self-test of the packaged exe ===
start "" /wait dist\DualAudio.exe --selftest "%TEMP%\dualaudio_selftest.txt"
type "%TEMP%\dualaudio_selftest.txt"

rem Optional installer (needs Inno Setup 6: https://jrsoftware.org/isdl.php)
set "ISCC="
if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if exist "%ProgramFiles%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe"
if exist "%LocalAppData%\Programs\Inno Setup 6\ISCC.exe" set "ISCC=%LocalAppData%\Programs\Inno Setup 6\ISCC.exe"
if defined ISCC (
    echo.
    echo === Building DualAudio-Setup.exe ===
    "%ISCC%" installer\DualAudio.iss || goto :error
) else (
    echo.
    echo Inno Setup not found - skipping the installer. dist\DualAudio.exe runs on its own.
)

echo.
echo Done. Output is in the dist folder:
dir /b dist\*.exe
exit /b 0

:error
echo.
echo BUILD FAILED (error %errorlevel%)
exit /b 1
