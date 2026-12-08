@echo off
setlocal
cd /d "%~dp0"

set "PYTHON_CMD="
py -3.11 --version >nul 2>nul
if not errorlevel 1 set "PYTHON_CMD=py -3.11"
if not defined PYTHON_CMD (
    py -3.10 --version >nul 2>nul
    if not errorlevel 1 set "PYTHON_CMD=py -3.10"
)
if not defined PYTHON_CMD (
    python -c "import sys; raise SystemExit(0 if sys.version_info[:2] in ((3, 10), (3, 11)) else 1)" >nul 2>nul
    if not errorlevel 1 set "PYTHON_CMD=python"
)

if not defined PYTHON_CMD (
    echo Python 3.10 or 3.11 was not found.
    echo Install Python 3.11 from python.org, then run this file again.
    pause
    exit /b 1
)

if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -c "import sys; raise SystemExit(0 if sys.version_info[:2] in ((3, 10), (3, 11)) else 1)" >nul 2>nul
    if errorlevel 1 (
        echo The existing .venv was created with an unsupported Python version.
        echo Close this window, delete only the .venv folder in the project, and run start.bat again.
        pause
        exit /b 1
    )
)

if not exist ".venv\Scripts\python.exe" (
    echo Creating the project's Python environment...
    %PYTHON_CMD% -m venv .venv
    if errorlevel 1 (
        echo Could not create the Python environment.
        pause
        exit /b 1
    )
)

echo Installing or checking required packages. This may take several minutes the first time...
".venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 (
    echo Could not update pip. Check your internet connection and try again.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
    echo Package installation failed. Check your internet connection and Python version.
    pause
    exit /b 1
)

echo Opening the app at http://127.0.0.1:8000
start "" http://127.0.0.1:8000
".venv\Scripts\python.exe" app.py

pause
