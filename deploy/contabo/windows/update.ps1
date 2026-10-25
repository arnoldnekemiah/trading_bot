<#
Update the code on the Windows trading node. Update the services server first (services.sh update): it migrates
the database, and the bot waits for the newest migration before it starts.
  powershell -ExecutionPolicy Bypass -File deploy\contabo\windows\update.ps1                 # git checkout
  powershell -ExecutionPolicy Bypass -File deploy\contabo\windows\update.ps1 -Zip C:\x.zip   # zip from mac/package.sh
.env, logs and the virtualenv are kept. The bot boots in Off afterwards: switch the mode again.
#>
param([string]$Zip = "")
$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..\..\..")).Path
Set-Location $Root
$Py = Join-Path $Root ".venv\Scripts\python.exe"

& powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Root "deploy\contabo\windows\stop-bot.ps1")
if ($Zip) {
    Expand-Archive -Force -Path $Zip -DestinationPath $Root
} elseif (Test-Path (Join-Path $Root ".git")) {
    git -C $Root pull --ff-only
    if ($LASTEXITCODE -ne 0) { throw "git pull failed" }
} else {
    throw "not a git checkout: pass -Zip with a package from deploy/contabo/mac/package.sh"
}
& $Py -m pip install --quiet -e ".[native,dev]"
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }
& $Py scripts\init_env.py | Out-Null   # adds keys new in .env.example, keeps your values
Start-ScheduledTask -TaskName "TradingBot"
Write-Host "updated and restarted; the bot boots in Off (status: deploy\contabo\windows\status.ps1)"
