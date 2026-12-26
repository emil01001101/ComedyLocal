@echo off
rem Starts ComedyLocal. The first run prepares a private Python environment in .venv
rem (this is the only step that needs the internet).
setlocal
cd /d "%~dp0"

".venv\Scripts\python.exe" -c "import fastapi, uvicorn, PIL" >nul 2>&1
if not errorlevel 1 goto run

set "PYTHON=py -3"
%PYTHON% -c "import sys" >nul 2>&1
if errorlevel 1 set "PYTHON=python"
%PYTHON% -c "import sys; sys.exit(sys.version_info < (3, 11))" >nul 2>&1
if errorlevel 1 (
    echo ComedyLocal needs Python 3.11 or newer. Install it with:
    echo   winget install Python.Python.3.13
    echo then open a new window and start again.
    goto failed
)
echo Preparing the Python environment...
%PYTHON% -m venv .venv
if errorlevel 1 goto failed
".venv\Scripts\python.exe" -m pip install --quiet -r requirements.txt
if errorlevel 1 goto failed

:run
".venv\Scripts\python.exe" -m comedylocal %*
if errorlevel 1 goto failed
exit /b 0

:failed
rem Keep the window open when started with a double click, so the message can be read.
if not defined COMEDYLOCAL_NO_PAUSE pause
exit /b 1
