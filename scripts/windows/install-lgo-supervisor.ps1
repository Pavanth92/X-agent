# Registers the always-on supervisor in Windows Task Scheduler.
#
# Starts `lgo supervise` at logon. Every 5 minutes Windows checks: if it is still running,
# nothing happens; if it crashed, it is started again. Runs as you, normal rights, no password.
# It does nothing while operator_enabled is false or the stop switch is on.
#
# Install:  powershell -ExecutionPolicy Bypass -File scripts\windows\install-lgo-supervisor.ps1
# Remove:   Unregister-ScheduledTask -TaskName "LokeshGrowthOS-Supervisor" -Confirm:$false

param([string]$RepoPath = (Resolve-Path "$PSScriptRoot\..\..").Path)

$ErrorActionPreference = "Stop"
$taskName = "LokeshGrowthOS-Supervisor"
$uv = (Get-Command uv -ErrorAction SilentlyContinue).Source
if (-not $uv) {
    $candidate = Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Packages\astral-sh.uv_Microsoft.Winget.Source_8wekyb3d8bbwe\uv.exe"
    if (Test-Path $candidate) { $uv = $candidate } else { throw "uv.exe not found. Install uv first." }
}
$logDir = Join-Path (Split-Path $RepoPath -Parent) "lgo-logs"
New-Item -ItemType Directory -Force $logDir | Out-Null
$wrapper = Join-Path $RepoPath "scripts\windows\run-supervisor.ps1"
$arguments = "-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$wrapper`" -Uv `"$uv`" -LogDir `"$logDir`""
$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $arguments -WorkingDirectory $RepoPath
$user = "$env:USERDOMAIN\$env:USERNAME"
$atLogon = New-ScheduledTaskTrigger -AtLogOn -User $user
$repeat = New-ScheduledTaskTrigger -Once -At (Get-Date).Date `
    -RepetitionInterval (New-TimeSpan -Minutes 5) -RepetitionDuration (New-TimeSpan -Days 3650)
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero)
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger @($atLogon, $repeat) `
    -Settings $settings -Principal $principal `
    -Description "Lokesh Growth OS: always-on supervisor (never contacts X)" -Force | Out-Null
Write-Host "Registered '$taskName'. Log: $(Join-Path $logDir 'supervisor.log')"
