@echo off
rem Starts AURA and opens it in the browser. The first run prepares everything.
setlocal
cd /d "%~dp0"
set "PY=.venv\Scripts\python.exe"
set "READY=import fastapi, uvicorn, sqlalchemy, apscheduler, numpy, pypdf, pypdfium2, docx, tzdata"

"%PY%" -c "pass" >nul 2>nul
if not errorlevel 1 goto :packages

echo Preparing Aura. This happens once and takes a minute or two.
set "FOUND="
rem An installed Python may be too old, or listed but since removed, so each is tried.
rem "call" because python itself may be a batch file (pyenv).
for %%P in ("py -3.12" "py -3.13" "py -3.11" "py -3" "python" "python3") do if not defined FOUND (
  call %%~P -c "import sys; sys.exit(sys.version_info < (3, 11))" >nul 2>nul && set "FOUND=%%~P"
)
if defined FOUND (
  call %FOUND% -m venv --clear .venv
) else (
  uv venv --clear --seed --python 3.12 .venv 2>nul
)
"%PY%" -c "pass" >nul 2>nul
if errorlevel 1 goto :nopython

:packages
"%PY%" -c "%READY%" >nul 2>nul
if not errorlevel 1 goto :run
"%PY%" -m pip --version >nul 2>nul || "%PY%" -m ensurepip --upgrade >nul 2>nul
"%PY%" -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 goto :failed

:run
echo Aura is starting. Close this window to stop it.
"%PY%" backend\run_backend.py --open
if errorlevel 1 goto :failed
exit /b 0

:nopython
echo.
echo Aura needs Python 3.11 or newer: https://www.python.org/downloads/
pause
exit /b 1

:failed
echo.
echo Aura could not start. The message above says why.
pause
exit /b 1
