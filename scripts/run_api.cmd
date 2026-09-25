@echo off
REM Deterministic local API launcher for Windows. Run this file; do not paste a
REM multi-line block into cmd (extra lines reach the server's console and
REM terminate uvicorn right after startup).
REM
REM Runs from services\pulse_api so the git-ignored .env there is found: the
REM backend reads ".env" relative to the working directory, and there is no
REM .env at the repository root.
cd /d "%~dp0..\services\pulse_api"
if not exist ".venv\Scripts\python.exe" (
  echo [run_api] Missing .venv\Scripts\python.exe under services\pulse_api. 1>&2
  pause
  exit /b 1
)
set APP_ENV=development
REM .env is the single source of truth for the voice providers. A value left
REM behind by an earlier "set VOICE_STT_PROVIDER=mock" in the same shell would
REM otherwise be inherited here and override .env -- the process environment
REM wins over .env -- and the mock's fixed sentence would replace real speech
REM recognition. Clear both so .env decides.
set "VOICE_STT_PROVIDER="
set "VOICE_TTS_PROVIDER="
echo [run_api] Starting Pulse API on http://0.0.0.0:8000  (Ctrl+C to stop)
call .venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --log-level info
echo.
echo [run_api] The server process has exited.
pause
