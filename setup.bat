@echo off
setlocal
cd /d "%~dp0"

echo ==================================================
echo  RechnungsCheck v0.3.1 - First-Time Local Setup
echo ==================================================
echo.

where python >nul 2>nul
if errorlevel 1 (
    echo [ERROR] Python was not found in PATH.
    echo Please install Python 3.10+ from https://www.python.org/downloads/
    echo and check "Add Python to PATH".
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo Creating local virtual environment .venv...
    python -m venv .venv
    if errorlevel 1 (
        echo [ERROR] Failed to create virtual environment.
        pause
        exit /b 1
    )
)

echo Installing RechnungsCheck and test dependencies...
".venv\Scripts\python.exe" -m pip install --upgrade pip >nul 2>nul
".venv\Scripts\python.exe" -m pip install -e ".[dev]"
if errorlevel 1 (
    echo [ERROR] Package installation failed.
    pause
    exit /b 1
)

echo.
echo Running self-test suite...
".venv\Scripts\python.exe" -m pytest -q
if errorlevel 1 (
    echo [ERROR] Some tests failed. Please check the output above.
    pause
    exit /b 1
)

echo.
echo Setup complete! Double-click start.bat to launch RechnungsCheck.
pause
