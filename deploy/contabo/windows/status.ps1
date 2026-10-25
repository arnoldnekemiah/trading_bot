<#
One-screen health check of the Windows trading node:
  powershell -ExecutionPolicy Bypass -File deploy\contabo\windows\status.ps1
#>
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..\..\..")).Path
Set-Location $Root
$Py = Join-Path $Root ".venv\Scripts\python.exe"

Write-Host "== tunnel to the services server"
$hostLine = & $Py -c "from urllib.parse import urlsplit; from bot.config import get_settings; print(urlsplit(get_settings().database_url).hostname)"
foreach ($port in @(5432, 6379)) {
    $ok = (Test-NetConnection $hostLine -Port $port -WarningAction SilentlyContinue).TcpTestSucceeded
    if ($ok) { $state = "reachable" } else { $state = "NOT reachable (WireGuard tunnel down? services stopped?)" }
    Write-Host ("  {0}:{1} {2}" -f $hostLine, $port, $state)
}
$wg = Get-Service -Name 'WireGuardTunnel$trading' -ErrorAction SilentlyContinue
if ($wg) { Write-Host "  WireGuard tunnel service: $($wg.Status)" } else { Write-Host "  WireGuard tunnel service: not installed" }

Write-Host "== mt5 and supervisor"
if (Get-Process -Name "terminal64" -ErrorAction SilentlyContinue) { Write-Host "  MT5 terminal: running" }
else { Write-Host "  MT5 terminal: NOT running (the bot starts it; check MT5_PATH in .env)" }
$task = Get-ScheduledTask -TaskName "TradingBot" -ErrorAction SilentlyContinue
if ($task) { Write-Host "  TradingBot task: $($task.State)" } else { Write-Host "  TradingBot task: not installed (setup-node.ps1)" }
$sup = Join-Path $Root "logs\supervise.log"
if (Test-Path $sup) { Get-Content $sup -Tail 3 | ForEach-Object { Write-Host "  $_" } }

Write-Host "== bot"
$code = @"
import time
from bot.bus import CENTRAL_NS, Bus
from bot.config import get_settings
from bot.main import schema_ready
from db.repo import Repo
s = get_settings()
print(f'  role {s.role}, account {s.account_id}, bridge {s.mt5_bridge}')
try:
    b = Bus.from_url(s.redis_url, account_id=s.account_id, namespace=CENTRAL_NS if s.role == 'signal' else None)
    hb = b.heartbeat()
    st = b.read_state() or {}
    if hb is None:
        print('  no heartbeat yet')
    else:
        age = time.time() - hb['ts']
        print(f"  heartbeat {age:.0f}s ago ({'online' if age <= s.heartbeat_stale_s else 'STALE'}), mode {hb.get('mode')}, "
              f"MT5 {'connected' if hb.get('connected') else 'disconnected'}")
        acc = st.get('account') or {}
        if acc:
            print(f"  account {acc.get('login')} {acc.get('trade_mode')}: equity {acc.get('equity')} {acc.get('currency')}")
        if st.get('risk_missing'):
            print('  risk settings missing:', ', '.join(st['risk_missing']))
except Exception as e:
    print('  redis unavailable:', e)
try:
    repo = Repo(s.database_url)
    print('  database: ' + ('ok' if schema_ready(repo) else 'reachable but NOT at the newest migration (restart the api on the services server)'))
except Exception as e:
    print('  database unavailable:', e)
"@
$code | & $Py -
