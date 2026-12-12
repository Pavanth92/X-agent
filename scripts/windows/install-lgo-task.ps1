# Registers the Lokesh Growth OS daily-operations trigger in Windows Task Scheduler.
#
# What it does: runs `lgo tick` at logon and every 30 minutes while you are logged on.
# Each tick is short: it checks the schedule set in the dashboard (time, days, on/off),
# runs today's research and drafting once, unloads the local model and exits.
# It never publishes anything. It runs as you (no administrator rights, no stored password).
#
# Install:   powershell -ExecutionPolicy Bypass -File scripts\windows\install-lgo-task.ps1
# Remove:    Unregister-ScheduledTask -TaskName "LokeshGrowthOS-Tick" -Confirm:$false
# Check:     Get-ScheduledTask -TaskName "LokeshGrowthOS-Tick" | Get-ScheduledTaskInfo

param(
    [string]$RepoPath = (Resolve-Path "$PSScriptRoot\..\..").Path,
    [int]$EveryMinutes = 30
)

$ErrorActionPreference = "Stop"
$taskName = "LokeshGrowthOS-Tick"

$uv = (Get-Command uv -ErrorAction SilentlyContinue).Source
if (-not $uv) {
    $candidate = Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Packages\astral-sh.uv_Microsoft.Winget.Source_8wekyb3d8bbwe\uv.exe"
    if (Test-Path $candidate) { $uv = $candidate } else { throw "uv.exe not found. Install uv first." }
}

$logDir = Join-Path (Split-Path $RepoPath -Parent) "lgo-logs"
New-Item -ItemType Directory -Force $logDir | Out-Null
$log = Join-Path $logDir "tick.log"
$wrapper = Join-Path $RepoPath "scripts\windows\run-tick.ps1"

# Hidden PowerShell window; the wrapper appends output to the log and keeps the log small.
$arguments = "-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$wrapper`" -Uv `"$uv`" -LogDir `"$logDir`""
$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $arguments -WorkingDirectory $RepoPath

$atLogon = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$repeat = New-ScheduledTaskTrigger -Once -At (Get-Date).Date.AddMinutes(5) `
    -RepetitionInterval (New-TimeSpan -Minutes $EveryMinutes) -RepetitionDuration (New-TimeSpan -Days 3650)

$settings = New-ScheduledTaskSettingsSet `
    -MultipleInstances IgnoreNew `
    -StartWhenAvailable `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Hours 2) `
    -RestartCount 0

$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $taskName -Action $action -Trigger @($atLogon, $repeat) `
    -Settings $settings -Principal $principal `
    -Description "Lokesh Growth OS: daily research and drafting tick (never publishes)" -Force | Out-Null

Write-Host "Registered '$taskName': at logon and every $EveryMinutes minutes. Log: $log"
Write-Host "Turn the daily run on and set its time in the dashboard (Operations page)."
