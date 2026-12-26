param([switch]$Dev)

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
$workPath = Join-Path $projectRoot "storage\work"
$null = New-Item -ItemType Directory -Force -Path $workPath
$pidFile = Join-Path $workPath "clipper-processes.json"

function Stop-StartedProcesses {
    if (Test-Path $pidFile) {
        try {
            $saved = Get-Content $pidFile -Raw | ConvertFrom-Json
            foreach ($processId in $saved.process_ids) {
                & taskkill.exe /PID $processId /T /F 2>$null | Out-Null
            }
        } catch { }
        Remove-Item -LiteralPath $pidFile -Force -ErrorAction SilentlyContinue
    }
}

function Get-EnvValue([string]$name) {
    $envFile = Join-Path $projectRoot ".env"
    if (-not (Test-Path $envFile)) { return "" }
    $line = Get-Content $envFile | Where-Object { $_ -match "^\s*$name\s*=" } | Select-Object -Last 1
    if (-not $line) { return "" }
    return (($line -split "=", 2)[1]).Trim().Trim('"').Trim("'")
}

function Require-Command([string]$name, [string]$fix) {
    if (-not (Get-Command $name -ErrorAction SilentlyContinue)) {
        throw "$name is missing. Fix: $fix"
    }
}

try {
    Require-Command "uv" 'powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"'
    Require-Command "npm" 'winget install OpenJS.NodeJS.LTS'
    Require-Command "ffmpeg" 'winget install Gyan.FFmpeg'
    Require-Command "ffprobe" 'winget install Gyan.FFmpeg'

    $denoCommand = Get-Command deno -ErrorAction SilentlyContinue
    if (-not $denoCommand) {
        Write-Warning 'Deno is missing; YouTube links will not work. Fix: winget install DenoLand.Deno'
    } else {
        $denoOutput = & $denoCommand.Source --version 2>&1 | Out-String
        $denoMatch = [regex]::Match($denoOutput, 'deno\s+(\d+)\.(\d+)\.(\d+)')
        $denoVersion = if ($denoMatch.Success) { "$($denoMatch.Groups[1].Value).$($denoMatch.Groups[2].Value).$($denoMatch.Groups[3].Value)" } else { "0.0.0" }
        if ([version]$denoVersion -lt [version]'2.3.0') {
            Write-Warning 'Deno 2.3 or newer is required for YouTube links. Fix: winget upgrade DenoLand.Deno'
        }
    }

    if (-not (Test-Path (Join-Path $projectRoot ".env"))) {
        throw 'The .env file is missing. Fix: Copy-Item .env.example .env; then add GEMINI_API_KEY to .env.'
    }
    $geminiKey = Get-EnvValue "GEMINI_API_KEY"
    $geminiModel = Get-EnvValue "GEMINI_MODEL"
    if (-not $geminiKey -or $geminiKey -eq "your_gemini_api_key_here") {
        throw 'GEMINI_API_KEY is missing. Fix: edit .env and set GEMINI_API_KEY to your Google AI Studio key. (Value is never displayed.)'
    }
    if (-not $geminiModel) {
        throw 'GEMINI_MODEL is missing. Fix: set GEMINI_MODEL=gemini-3.5-flash-lite in .env.'
    }

    Stop-StartedProcesses
    $frontendDir = Join-Path $projectRoot "frontend"
    if (-not (Test-Path (Join-Path $frontendDir "node_modules"))) {
        Push-Location $frontendDir
        try { & npm.cmd install; if ($LASTEXITCODE -ne 0) { throw "npm install failed ($LASTEXITCODE)." } } finally { Pop-Location }
    }

    $backendPort = Get-EnvValue "PORT"
    if (-not $backendPort) { $backendPort = "8000" }
    $hostName = Get-EnvValue "HOST"
    if (-not $hostName) { $hostName = "127.0.0.1" }
    if ($hostName -in @("0.0.0.0", "::") -and -not (Get-EnvValue "APP_PASSWORD")) {
        throw 'HOST allows network connections but APP_PASSWORD is empty. Fix: set a strong APP_PASSWORD in .env, or set HOST=127.0.0.1.'
    }
    $processIds = @()
    $backendOut = Join-Path $workPath "backend.log"
    $backendErr = Join-Path $workPath "backend-error.log"

    if ($Dev) {
        $env:CLIPPER_MODE = "dev"
        $backend = Start-Process uv -ArgumentList @("run", "uvicorn", "backend.app.main:app", "--host", $hostName, "--port", $backendPort) -WorkingDirectory $projectRoot -WindowStyle Hidden -PassThru -RedirectStandardOutput $backendOut -RedirectStandardError $backendErr
        $processIds += $backend.Id
        $env:CLIPPER_API_TARGET = "http://127.0.0.1:$backendPort"
        $frontendOut = Join-Path $workPath "frontend.log"
        $frontendErr = Join-Path $workPath "frontend-error.log"
        $cmdLine = "npm.cmd run dev -- --host 127.0.0.1 --strictPort"
        $frontend = Start-Process $env:ComSpec -ArgumentList @("/c", $cmdLine) -WorkingDirectory $frontendDir -WindowStyle Hidden -PassThru -RedirectStandardOutput $frontendOut -RedirectStandardError $frontendErr
        $processIds += $frontend.Id
        $appUrl = "http://127.0.0.1:5173"
        $healthUrl = "http://127.0.0.1:$backendPort/health"
    } else {
        Push-Location $frontendDir
        try { & npm.cmd run build; if ($LASTEXITCODE -ne 0) { throw "Frontend build failed ($LASTEXITCODE)." } } finally { Pop-Location }
        $env:CLIPPER_MODE = "production"
        $backend = Start-Process uv -ArgumentList @("run", "uvicorn", "backend.app.main:app", "--host", $hostName, "--port", $backendPort) -WorkingDirectory $projectRoot -WindowStyle Hidden -PassThru -RedirectStandardOutput $backendOut -RedirectStandardError $backendErr
        $processIds += $backend.Id
        $appUrl = "http://127.0.0.1:$backendPort"
        $healthUrl = "$appUrl/health"
    }
    @{ process_ids = $processIds } | ConvertTo-Json | Set-Content -LiteralPath $pidFile -Encoding utf8

    $ready = $false
    for ($attempt = 0; $attempt -lt 45; $attempt++) {
        Start-Sleep -Seconds 1
        try {
            $health = Invoke-RestMethod -Uri $healthUrl -TimeoutSec 2
            if ($health.status -eq "ok") {
                if ($Dev) {
                    $page = Invoke-WebRequest -Uri "$appUrl/" -TimeoutSec 2
                    if ($page.StatusCode -eq 200) { $ready = $true; break }
                } else {
                    $page = Invoke-WebRequest -Uri $appUrl -TimeoutSec 2
                    if ($page.StatusCode -eq 200 -and $page.Content.Contains("/assets/")) { $ready = $true; break }
                }
            }
        } catch { }
    }
    if (-not $ready) { throw "Clipper did not become ready. Check logs in $workPath; stop it with scripts/stop.ps1." }
    Start-Process $appUrl
    Write-Host "Clipper is ready: $appUrl"
    if ($Dev) { Write-Host "Development mode: Vite UI on port 5173; API on port $backendPort." }
    else { Write-Host "Production mode: frontend and API share port $backendPort." }
} catch {
    Write-Error $_.Exception.Message
    exit 1
}
