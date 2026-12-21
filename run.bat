@echo off
cd /d "%~dp0"
if not exist .venv (
  echo Creating virtual environment...
  python -m venv .venv || goto :err
  .venv\Scripts\python -m pip install -r requirements.txt || goto :err
)
if not exist .env (
  copy .env.example .env >nul
  echo Created .env - add your GEMINI_API_KEY, then run again.
  notepad .env
  exit /b
)
.venv\Scripts\python -m live_translate %*
exit /b
:err
echo Setup failed.
pause
