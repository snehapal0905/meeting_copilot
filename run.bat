@echo off
cd /d "%~dp0"
rem Any arguments given (e.g. run.bat --visible) are passed straight through.
if not "%~1"=="" (
    start "" pythonw copilot.py %*
    exit /b
)
choice /c YN /t 10 /d N /m "Also listen to your microphone? (No in 10s)"
if errorlevel 2 (
    start "" pythonw copilot.py
) else (
    start "" pythonw copilot.py --mic
)
