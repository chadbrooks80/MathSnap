@echo off
rem Double-click friendly launcher. Pass --dev for development mode (http://localhost:3000).
rem Production: http://127.0.0.1:54827. Open the URL yourself; MathSnap never opens a browser.
cd /d "%~dp0.."
if not exist .venv\Scripts\python.exe (
  echo No .venv yet. Run:  powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1
  pause
  exit /b 1
)
.venv\Scripts\python.exe main.py %*
