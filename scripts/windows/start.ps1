# Start everything on a Windows VPS (MT5_BRIDGE=native): Docker services, then the bot.
#   powershell -ExecutionPolicy Bypass -File scripts\windows\start.ps1
# Written on a Mac from the bash scripts; not yet run on Windows (docs/vps-windows.md).
$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
Set-Location $Root
$Py = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path ".env")) { & $Py scripts\init_env.py --bridge native }
& $Py scripts\init_env.py | Out-Null   # adds any new keys, keeps your values

docker compose --profile telegram up -d --build
Write-Host "waiting for the API" -NoNewline
do {
    Start-Sleep -Seconds 2
    Write-Host "." -NoNewline
    try { $ok = (Invoke-WebRequest -UseBasicParsing "http://127.0.0.1:8000/health").StatusCode -eq 200 }
    catch { $ok = $false }
} until ($ok)
Write-Host " ok"

if (-not (Get-Process -Name "terminal64" -ErrorAction SilentlyContinue)) {
    Write-Host "MetaTrader 5 is not running: start it, log in to the demo account and enable Algo Trading."
}
New-Item -ItemType Directory -Force -Path "logs" | Out-Null
$task = Get-ScheduledTask -TaskName "TradingBot" -ErrorAction SilentlyContinue
if ($task) {
    Start-ScheduledTask -TaskName "TradingBot"
    Write-Host "bot started by the TradingBot scheduled task (restarts on failure)"
} else {
    Start-Process -FilePath $Py -ArgumentList "-m", "bot.main" -WorkingDirectory $Root -WindowStyle Hidden `
        -RedirectStandardOutput "logs\bot.out.log" -RedirectStandardError "logs\bot.err.log"
    Write-Host "bot started in the background (install the TradingBot scheduled task for auto-restart: docs/vps-windows.md)"
}
Write-Host "dashboard: http://127.0.0.1:8501   api: http://127.0.0.1:8000/docs   status: scripts\windows\status.ps1"
