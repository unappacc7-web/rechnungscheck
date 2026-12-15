@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\rechnungscheck.exe" (
    echo First run detected - running setup.bat...
    call "%~dp0setup.bat"
    if errorlevel 1 (
        echo.
        echo [ERROR] Setup failed. See the output above.
        pause
        exit /b 1
    )
)

echo Starting RechnungsCheck local web interface...
echo Close this window or press Ctrl+C to stop.
echo.
".venv\Scripts\rechnungscheck.exe" serve
if errorlevel 1 (
    echo.
    echo [ERROR] RechnungsCheck exited with an error.
    pause
)
