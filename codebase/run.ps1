# Start SetuForge:   powershell -ExecutionPolicy Bypass -File run.ps1           (uses .env: Supabase / live providers)
#                    powershell -ExecutionPolicy Bypass -File run.ps1 -Local    (ignores .env: SQLite, demo logins)
param([switch]$Local, [int]$Port = 8000)
Set-Location $PSScriptRoot
if (-not $env:APP_SECRET) { $env:APP_SECRET = [guid]::NewGuid().ToString("N") + [guid]::NewGuid().ToString("N") }
if (-not $Local -and (Test-Path .env)) { python -m uvicorn app.api:app --host 127.0.0.1 --port $Port --env-file .env }
else { python -m uvicorn app.api:app --host 127.0.0.1 --port $Port }
