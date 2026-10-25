<#
One-time setup of the Windows trading node (Contabo Windows VPS). Guide: docs\deploy-contabo.md, step 7.
Run in PowerShell **as Administrator** from the unpacked/cloned repository (e.g. C:\trading-bot):

  powershell -ExecutionPolicy Bypass -File C:\trading-bot\deploy\contabo\windows\setup-node.ps1 `
      -WireGuardConfig C:\Users\Administrator\Desktop\windows-node.conf -AllowRdpFrom 203.0.113.7

What it does (safe to run again):
  1. power plan: never sleep;
  2. Python 3.11.9 (64-bit, python.org) if missing, the virtualenv and the bot's packages (MetaTrader5 pinned);
  3. WireGuard: installs it and the tunnel to the services server as a Windows service (starts at boot), keeping
     the config in C:\ProgramData\trading-bot\wireguard (Administrators/SYSTEM only);
  4. .env for a node: MT5_BRIDGE=native, ROLE, DATABASE_URL/REDIS_URL on the services server (asks for the two
     passwords from deploy/contabo/.env on that server; nothing is echoed);
  5. optional: Remote Desktop only from your IP (-AllowRdpFrom). Keep Contabo's VNC console as the way back in;
  6. the "TradingBot" scheduled task: at your log-on it starts run-bot.ps1, which keeps the bot running
     (restarts it if it exits or hangs). MT5 is a desktop app, so the bot runs in your (auto-logged-on) session.
It never starts a trading mode: the bot boots in Off, you switch modes from Telegram or the dashboard.
#>
param(
    [string]$WireGuardConfig = "",
    [string]$AllowRdpFrom = "",
    [string]$ServicesIp = "10.8.0.1",
    [string]$Mt5Path = "C:\Program Files\MetaTrader 5\terminal64.exe",
    [ValidateSet("single", "signal", "executor")][string]$Role = "single",
    [int]$AccountId = 1
)
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"   # Invoke-WebRequest is very slow with the progress bar on PS 5.1
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "Run PowerShell as Administrator (right-click > Run as administrator)."
}
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..\..\..")).Path
Set-Location $Root
$Downloads = Join-Path $env:TEMP "trading-bot-setup"
New-Item -ItemType Directory -Force -Path $Downloads | Out-Null
function Step([string]$msg) { Write-Host ""; Write-Host "== $msg" -ForegroundColor Cyan }

Step "power plan: never sleep"
powercfg /change standby-timeout-ac 0
powercfg /change hibernate-timeout-ac 0
powercfg /change monitor-timeout-ac 0

Step "Python 3.11 (64-bit)"
$PyBase = "C:\Program Files\Python311\python.exe"
if (-not (Test-Path $PyBase)) {
    $exe = Join-Path $Downloads "python-3.11.9-amd64.exe"
    Invoke-WebRequest -UseBasicParsing "https://www.python.org/ftp/python/3.11.9/python-3.11.9-amd64.exe" -OutFile $exe
    Start-Process -Wait -FilePath $exe -ArgumentList "/quiet", "InstallAllUsers=1", "PrependPath=1", "Include_test=0"
}
if (-not (Test-Path $PyBase)) { throw "Python 3.11 did not install to $PyBase" }

Step "virtualenv and packages (MetaTrader5 pinned by pyproject.toml)"
$Py = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $Py)) { & $PyBase -m venv .venv }
& $Py -m pip install --quiet --upgrade pip
& $Py -m pip install --quiet -e ".[native,dev]"
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }

Step "WireGuard tunnel to the services server ($ServicesIp)"
$WgExe = "C:\Program Files\WireGuard\wireguard.exe"
if (-not (Test-Path $WgExe)) {
    $inst = Join-Path $Downloads "wireguard-installer.exe"
    Invoke-WebRequest -UseBasicParsing "https://download.wireguard.com/windows-client/wireguard-installer.exe" -OutFile $inst
    Start-Process -Wait -FilePath $inst
}
if ($WireGuardConfig) {
    $WgDir = "C:\ProgramData\trading-bot\wireguard"
    New-Item -ItemType Directory -Force -Path $WgDir | Out-Null
    icacls $WgDir /inheritance:r /grant:r "SYSTEM:(OI)(CI)F" "Administrators:(OI)(CI)F" | Out-Null
    $WgConf = Join-Path $WgDir "trading.conf"
    Copy-Item -Force $WireGuardConfig $WgConf
    if (Get-Service -Name 'WireGuardTunnel$trading' -ErrorAction SilentlyContinue) {
        & $WgExe /uninstalltunnelservice trading
        Start-Sleep -Seconds 3
    }
    & $WgExe /installtunnelservice $WgConf
    Write-Host "tunnel service installed; delete $WireGuardConfig now (a copy is kept in $WgDir)"
}
Write-Host "waiting for Postgres at ${ServicesIp}:5432 through the tunnel" -NoNewline
$reached = $false
for ($i = 0; $i -lt 30; $i++) {
    if ((Test-NetConnection $ServicesIp -Port 5432 -WarningAction SilentlyContinue).TcpTestSucceeded) { $reached = $true; break }
    Write-Host "." -NoNewline
    Start-Sleep -Seconds 2
}
if ($reached) { Write-Host " ok" } else {
    Write-Host " NOT reachable: is the tunnel up (WireGuard app) and are the services running on the server?" -ForegroundColor Yellow
}

Step ".env for this node (ROLE=$Role, ACCOUNT_ID=$AccountId)"
& $Py scripts\init_env.py --bridge native --remote-services $ServicesIp --role $Role --account-id $AccountId --mt5-path $Mt5Path
if ($LASTEXITCODE -ne 0) { throw "init_env.py failed" }
icacls (Join-Path $Root ".env") /inheritance:r /grant:r "SYSTEM:F" "Administrators:F" "$($env:USERNAME):F" | Out-Null
if (-not (Test-Path $Mt5Path)) {
    Write-Host "MetaTrader 5 not found at ${Mt5Path}: install Exness MT5, log in once, enable Algo Trading, then run this again (or pass -Mt5Path)." -ForegroundColor Yellow
}

if ($AllowRdpFrom) {
    Step "Remote Desktop only from $AllowRdpFrom (Contabo's VNC console stays available)"
    Get-NetFirewallRule -DisplayGroup "Remote Desktop" | Set-NetFirewallRule -RemoteAddress $AllowRdpFrom
}

Step "scheduled task 'TradingBot' (at log-on of $env:USERNAME, keeps the bot running)"
$runner = Join-Path $Root "deploy\contabo\windows\run-bot.ps1"
$action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$runner`"" -WorkingDirectory $Root
$trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew
$taskPrincipal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Highest
Register-ScheduledTask -TaskName "TradingBot" -Action $action -Trigger $trigger -Settings $settings `
    -Principal $taskPrincipal -Force | Out-Null

Step "done"
Write-Host "Next (docs\deploy-contabo.md, steps 8-9):"
Write-Host "  1. MT5: log in to the demo account, Tools > Options > Expert Advisors > allow algorithmic trading; Algo Trading button green."
Write-Host "  2. Auto log-on after reboots: Sysinternals Autologon (https://learn.microsoft.com/sysinternals/downloads/autologon)."
Write-Host "  3. Check: powershell -ExecutionPolicy Bypass -File deploy\contabo\windows\status.ps1"
Write-Host "  4. Start:  Start-ScheduledTask -TaskName TradingBot   (it also starts at every log-on). The bot boots in Off."
Write-Host "  5. Close Remote Desktop with the X (disconnect), never 'Sign out': signing out stops MT5 and the bot."
