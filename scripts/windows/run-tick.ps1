# Run by Windows Task Scheduler (see install-lgo-task.ps1). One `lgo tick`, output to the log.
# --no-sync: a scheduled run never installs, upgrades or rebuilds anything.
param(
    [Parameter(Mandatory = $true)][string]$Uv,
    [Parameter(Mandatory = $true)][string]$LogDir
)

$log = Join-Path $LogDir "tick.log"
# Keep the last 5 logs of about 2 MB each.
if ((Test-Path $log) -and ((Get-Item $log).Length -gt 2MB)) {
    $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
    Move-Item $log (Join-Path $LogDir "tick-$stamp.log") -ErrorAction SilentlyContinue
    Get-ChildItem $LogDir -Filter "tick-*.log" | Sort-Object LastWriteTime -Descending |
        Select-Object -Skip 5 | Remove-Item -ErrorAction SilentlyContinue
}
"--- $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')" | Out-File -Append -Encoding utf8 $log
& $Uv run --no-sync lgo tick 2>&1 | ForEach-Object { "$_" } | Out-File -Append -Encoding utf8 $log
exit $LASTEXITCODE
