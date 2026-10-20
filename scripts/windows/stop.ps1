# Stop the bot (it switches to Off first; open positions keep their broker-side SL/TP).
#   powershell -ExecutionPolicy Bypass -File scripts\windows\stop.ps1 [-All]   (-All also stops Docker)
param([switch]$All)
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
Set-Location $Root
$task = Get-ScheduledTask -TaskName "TradingBot" -ErrorAction SilentlyContinue
if ($task) { Stop-ScheduledTask -TaskName "TradingBot" -ErrorAction SilentlyContinue }
$procs = Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like "*-m bot.main*" }
foreach ($p in $procs) {
    Write-Host "stopping bot pid $($p.ProcessId) (falls back to Off)"
    Stop-Process -Id $p.ProcessId -ErrorAction SilentlyContinue
}
if ($All) { docker compose --profile telegram stop }
