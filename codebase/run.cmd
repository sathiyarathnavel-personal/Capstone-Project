@echo off
rem Start SetuForge from Command Prompt.   run.cmd          -> uses .env (Supabase / live providers) if present
rem                                         run.cmd local    -> ignores .env: SQLite and demo logins
rem                                         run.cmd 8010     -> other port
cd /d "%~dp0"
set PORT=8000
set USEENV=1
for %%A in (%*) do (
  if /I "%%A"=="local" set USEENV=0
  echo %%A| findstr /R "^[0-9][0-9]*$" >nul && set PORT=%%A
)
if "%USEENV%"=="1" if exist .env (
  python -m uvicorn app.api:app --host 127.0.0.1 --port %PORT% --env-file .env
) else (
  python -m uvicorn app.api:app --host 127.0.0.1 --port %PORT%
)
if "%USEENV%"=="0" python -m uvicorn app.api:app --host 127.0.0.1 --port %PORT%
