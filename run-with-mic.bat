@echo off
cd /d "%~dp0"
start "" pythonw copilot.py --mic %*
