@echo off
set "ROOT=%~dp0"
set "PYTHON=%ROOT%.venv\Scripts\python.exe"
if not exist "%PYTHON%" (
  echo Virtual environment not found. Run setup.ps1 first. 1>&2
  exit /b 1
)
"%PYTHON%" "%ROOT%server.py"
