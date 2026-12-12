# Run by Windows Task Scheduler (see install-lgo-supervisor.ps1).
param(
    [Parameter(Mandatory = $true)][string]$Uv,
    [Parameter(Mandatory = $true)][string]$LogDir
)

$log = Join-Path $LogDir "supervisor.log"
if ((Test-Path $log) -and ((Get-Item $log).Length -gt 2MB)) {
    $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
    Move-Item $log (Join-Path $LogDir "supervisor-$stamp.log") -ErrorAction SilentlyContinue
    Get-ChildItem $LogDir -Filter "supervisor-*.log" | Sort-Object LastWriteTime -Descending |
        Select-Object -Skip 5 | Remove-Item -ErrorAction SilentlyContinue
}
& $Uv run --no-sync lgo supervise 2>&1 | ForEach-Object { "$_" | Out-File -Append -Encoding utf8 $log }
exit $LASTEXITCODE
