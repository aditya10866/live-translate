@echo off
rem One-time setup for offline mode: installs the local AI packages and downloads the models (~3.6 GB total).
cd /d "%~dp0"
if not exist .venv (
  python -m venv .venv || goto :err
  .venv\Scripts\python -m pip install -r requirements.txt || goto :err
)
.venv\Scripts\python -m pip install -r requirements-local.txt || goto :err
.venv\Scripts\python -m live_translate --download-models || goto :err
echo.
echo Done. In .env set ENGINE=local (and SOURCE_LANGUAGE if you know it), then run run.bat
pause
exit /b
:err
echo Setup failed.
pause
