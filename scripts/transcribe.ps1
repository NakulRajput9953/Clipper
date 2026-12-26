# Helper script to transcribe a video on Windows.
# Automatically detects uv or the project .venv to run Stage 1 speech-to-text.
# Usage: powershell -ExecutionPolicy Bypass -File scripts\transcribe.ps1 test.mp4

param(
    [Parameter(Position = 0)]
    [string]$VideoPath = "test.mp4"
)

$projectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $projectRoot

$localUv = Join-Path $env:USERPROFILE ".local\bin\uv.exe"

if (Get-Command uv -ErrorAction SilentlyContinue) {
    uv run python -m app.pipeline.transcribe $VideoPath
} elseif (Test-Path $localUv) {
    & "$localUv" run python -m app.pipeline.transcribe $VideoPath
} elseif (Test-Path (Join-Path $projectRoot ".venv\Scripts\python.exe")) {
    & (Join-Path $projectRoot ".venv\Scripts\python.exe") -m app.pipeline.transcribe $VideoPath
} else {
    Write-Error "Neither uv nor .venv Python was found. Please ensure dependencies are installed."
}
