<#
Keeps the bot running on the Windows trading node. Started by the "TradingBot" scheduled task at log-on
(setup-node.ps1); by hand: Start-ScheduledTask -TaskName TradingBot.

- starts `python -m bot.main` (it boots in Off and waits for Postgres/Redis through the WireGuard tunnel);
- restarts it 10 s after it exits;
- every 60 s runs bot.liveness: a bot whose heartbeat is older than 180 s is hung; liveness terminates it (the
  heartbeat carries the real interpreter's pid: on Windows the venv's python.exe is only a launcher) and this
  loop starts a fresh one, which boots in Off;
- logs\.stop (created by stop-bot.ps1) ends the loop without a restart.
Logs: logs\bot.jsonl (the bot), logs\supervise.log (this loop), logs\bot.out.log / bot.err.log (console output).
#>
$ErrorActionPreference = "Continue"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..\..\..")).Path
Set-Location $Root
$Py = Join-Path $Root ".venv\Scripts\python.exe"
$Logs = Join-Path $Root "logs"
New-Item -ItemType Directory -Force -Path $Logs | Out-Null
$StopFile = Join-Path $Logs ".stop"
Remove-Item -Force $StopFile -ErrorAction SilentlyContinue
$SupLog = Join-Path $Logs "supervise.log"
function Log([string]$msg) {
    Add-Content -Path $SupLog -Value ("{0} supervise: {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $msg)
}

$mutex = New-Object System.Threading.Mutex($false, "Local\TradingBotSupervisor")
if (-not $mutex.WaitOne(0)) { Log "another supervisor is already running; exiting"; exit 0 }

Log "started (pid $PID)"
try {
    while (-not (Test-Path $StopFile)) {
        foreach ($f in @("bot.out.log", "bot.err.log")) {
            $p = Join-Path $Logs $f
            if (Test-Path $p) { Move-Item -Force $p "$p.1" }
        }
        $bot = Start-Process -FilePath $Py -ArgumentList "-m", "bot.main" -WorkingDirectory $Root -WindowStyle Hidden `
            -PassThru -RedirectStandardOutput (Join-Path $Logs "bot.out.log") `
            -RedirectStandardError (Join-Path $Logs "bot.err.log")
        $null = $bot.Handle   # keep the handle, or ExitCode is lost when the process ends
        Log "bot started (launcher pid $($bot.Id))"
        $lastCheck = Get-Date
        while (-not $bot.HasExited) {
            Start-Sleep -Seconds 5
            if (Test-Path $StopFile) { break }
            if (((Get-Date) - $lastCheck).TotalSeconds -ge 60) {
                $lastCheck = Get-Date
                $out = & $Py -m bot.liveness --max-age 180 --kill 2>&1
                if ($LASTEXITCODE -eq 1) { Log ("hung bot: " + ($out -join " ")) }
            }
        }
        if (Test-Path $StopFile) { break }
        Log "bot exited with code $($bot.ExitCode); restarting in 10 s"
        Start-Sleep -Seconds 10
    }
    Log "stopped (logs\.stop)"
} finally {
    $mutex.ReleaseMutex()
}
