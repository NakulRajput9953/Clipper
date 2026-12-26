$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
$pidFile = Join-Path $projectRoot "storage\work\clipper-processes.json"
if (-not (Test-Path $pidFile)) {
    Write-Host "Clipper is not running (no launcher process record)."
    exit 0
}
$saved = Get-Content $pidFile -Raw | ConvertFrom-Json
foreach ($processId in $saved.process_ids) {
    & taskkill.exe /PID $processId /T /F 2>$null | Out-Null
}
Remove-Item -LiteralPath $pidFile -Force
Write-Host "Clipper stopped."
