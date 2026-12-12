@echo off
setlocal
cd /d "%~dp0.."

if not exist ".venv\Scripts\python.exe" (
    echo Creating Python virtual environment...
    python -m venv .venv
    if errorlevel 1 (
        echo Failed to create .venv. Please install Python 3.11+ from python.org.
        pause
        exit /b 1
    )
    ".venv\Scripts\pip.exe" install -e .
)

if "%~1"=="--cli" (
    shift
    ".venv\Scripts\python.exe" -m noborders.mac.cli --open %*
    exit /b %errorlevel%
)

start "" ".venv\Scripts\pythonw.exe" -m noborders.windows.app %*
