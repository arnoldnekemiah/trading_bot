<#
Stops the bot on the Windows trading node: the bot goes Off first (open positions keep their broker-side SL/TP;
nothing is closed), then the supervisor and the bot processes end. Start again with:
  Start-ScheduledTask -TaskName TradingBot
#>
$ErrorActionPreference = "Continue"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..\..\..")).Path
Set-Location $Root
$Py = Join-Path $Root ".venv\Scripts\python.exe"
New-Item -ItemType Directory -Force -Path (Join-Path $Root "logs") | Out-Null
New-Item -ItemType File -Force -Path (Join-Path $Root "logs\.stop") | Out-Null   # the supervisor will not restart

$code = @"
from bot.bus import CENTRAL_NS, Bus, Command, CommandType
from bot.config import get_settings
s = get_settings()
bus = Bus.from_url(s.redis_url, account_id=s.account_id, namespace=CENTRAL_NS if s.role == 'signal' else None)
try:
    ack = bus.send_command(Command(CommandType.STOP, {'close_positions': False, 'reason': 'stop-bot.ps1'},
                                   actor='owner', source='node'), 10.0)
    print('bot:', ack.message if ack else 'no answer (not running?)')
except Exception as e:
    print('bot: could not reach Redis:', e)
"@
$code | & $Py -

Stop-ScheduledTask -TaskName "TradingBot" -ErrorAction SilentlyContinue
Start-Sleep -Seconds 2
# the supervisor (powershell running run-bot.ps1) and the bot (launcher + interpreter running -m bot.main)
Get-CimInstance Win32_Process | Where-Object {
    ($_.Name -eq "python.exe" -and $_.CommandLine -like "*-m bot.main*") -or
    ($_.Name -eq "powershell.exe" -and $_.CommandLine -like "*run-bot.ps1*")
} | ForEach-Object {
    Write-Host "stopping $($_.Name) pid $($_.ProcessId)"
    Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
}
Write-Host "stopped. Start again: Start-ScheduledTask -TaskName TradingBot"
