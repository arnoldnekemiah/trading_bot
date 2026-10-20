# One-screen health check on the Windows VPS: Docker services, MT5, bot heartbeat/mode, database.
#   powershell -ExecutionPolicy Bypass -File scripts\windows\status.ps1
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
Set-Location $Root
$Py = Join-Path $Root ".venv\Scripts\python.exe"
Write-Host "== docker"
docker compose --profile telegram ps --format '  {{.Service}}: {{.Status}}' 2>$null
Write-Host "== mt5"
if (Get-Process -Name "terminal64" -ErrorAction SilentlyContinue) { Write-Host "  MT5 terminal: running" }
else { Write-Host "  MT5 terminal: NOT running (start MetaTrader 5 and log in)" }
Write-Host "== bot"
$code = @"
import time
from bot.bus import Bus
from bot.config import get_settings
s = get_settings()
try:
    b = Bus.from_url(s.redis_url)
    hb = b.heartbeat()
    st = b.read_state() or {}
    if hb is None:
        print('  no heartbeat yet')
    else:
        age = time.time() - hb['ts']
        print(f"  heartbeat {age:.0f}s ago ({'online' if age <= s.heartbeat_stale_s else 'STALE'}), mode {hb.get('mode')}, MT5 {'connected' if hb.get('connected') else 'disconnected'} ({hb.get('bridge')})")
        acc = st.get('account') or {}
        if acc:
            print(f"  account {acc.get('login')} {acc.get('trade_mode')}: equity {acc.get('equity')} {acc.get('currency')}")
        if st.get('risk_missing'):
            print('  risk settings missing:', ', '.join(st['risk_missing']))
except Exception as e:
    print('  redis unavailable:', e)
"@
$code | & $Py -
Write-Host "== database"
$db = @"
from bot.config import get_settings
from bot.main import schema_ready
from db.repo import Repo
try:
    repo = Repo(get_settings().database_url)
    print('  postgres:', 'ok' if repo.ping() and schema_ready(repo) else 'NOT ready (docker compose up -d)')
    err = repo.errors(1)
    if err:
        print(f"  last error: {err[0].time:%Y-%m-%d %H:%M:%S} UTC [{err[0].component}] {err[0].message}")
except Exception as e:
    print('  database check failed:', e)
"@
$db | & $Py -
