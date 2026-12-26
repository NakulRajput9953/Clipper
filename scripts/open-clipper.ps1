# Start or reuse a Stage 5 backend and frontend, then open the browser.
# Services run hidden; logs are saved under storage/work.

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
$storageRoot = Join-Path $projectRoot "storage"
$workPath = Join-Path $storageRoot "work"
$null = New-Item -ItemType Directory -Force -Path $workPath
$launcherLog = Join-Path $workPath "launcher.log"
$statusPath = "/api/jobs/00000000-0000-4000-8000-000000000001/clips/1/rerender-status"
$openApiPath = "/api/jobs/{job_id}/clips/{clip_number}/rerender-status"
$latestJobFile = Get-ChildItem (Join-Path $storageRoot "jobs") -Filter "*.json" -ErrorAction SilentlyContinue |
    Sort-Object LastWriteTime -Descending | Select-Object -First 1
$knownJobId = if ($latestJobFile) { [System.IO.Path]::GetFileNameWithoutExtension($latestJobFile.Name) } else { $null }

function Write-LauncherLog([string]$message) {
    $line = "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] $message`r`n"
    [System.IO.File]::AppendAllText($launcherLog, $line, [System.Text.Encoding]::UTF8)
}

function Test-Stage5Backend([int]$port) {
    try {
        $spec = Invoke-RestMethod -Uri "http://127.0.0.1:$port/openapi.json" -TimeoutSec 2
        if (-not ($spec.paths.PSObject.Properties.Name -contains $openApiPath)) { return $false }
        if ($knownJobId) {
            $job = Invoke-RestMethod -Uri "http://127.0.0.1:$port/api/jobs/$knownJobId" -TimeoutSec 2
            return $job.job_id -eq $knownJobId
        }
        return $true
    } catch {
        return $false
    }
}

function Test-PortAvailable([int]$port) {
    $listener = $null
    try {
        $listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, $port)
        $listener.Start()
        return $true
    } catch {
        return $false
    } finally {
        if ($listener) { $listener.Stop() }
    }
}

function Test-FrontendProxy([int]$port) {
    if ($knownJobId) {
        try {
            $job = Invoke-RestMethod -Uri "http://127.0.0.1:$port/api/jobs/$knownJobId" -TimeoutSec 2
            return $job.job_id -eq $knownJobId
        } catch {
            return $false
        }
    }
    $body = & curl.exe -sS --max-time 2 "http://127.0.0.1:$port$($statusPath)" 2>$null
    return ($LASTEXITCODE -eq 0) -and (($body -join "`n") -match '"detail"\s*:\s*"Job not found\.')
}

try {
    $backendPort = $null
    foreach ($candidate in 8000..8005) {
        if (Test-Stage5Backend $candidate) {
            $backendPort = $candidate
            Write-LauncherLog "Reusing Stage 5 backend on port $backendPort."
            break
        }
    }

    if ($null -eq $backendPort) {
        foreach ($candidate in 8001..8005) {
            if (Test-PortAvailable $candidate) {
                $backendPort = $candidate
                break
            }
        }
        if ($null -eq $backendPort) { throw "No free backend port found in 8001-8005." }

        $uv = Get-Command uv -ErrorAction SilentlyContinue
        if (-not $uv) { throw "uv is not installed. Follow the Environment Setup commands in AGENTS.md." }

        $env:STORAGE_DIR = $storageRoot
        $env:UV_CACHE_DIR = Join-Path $workPath "uv-cache"
        $backendOut = Join-Path $workPath "backend-$backendPort.log"
        $backendErr = Join-Path $workPath "backend-$backendPort-error.log"
        Start-Process -FilePath $uv.Source `
            -ArgumentList @("run", "uvicorn", "backend.app.main:app", "--reload", "--host", "127.0.0.1", "--port", "$backendPort") `
            -WorkingDirectory $projectRoot -WindowStyle Hidden `
            -RedirectStandardOutput $backendOut -RedirectStandardError $backendErr | Out-Null

        $ready = $false
        for ($attempt = 0; $attempt -lt 30; $attempt++) {
            Start-Sleep -Seconds 1
            if (Test-Stage5Backend $backendPort) { $ready = $true; break }
        }
        if (-not $ready) { throw "Backend did not start. Check $backendErr." }
        Write-LauncherLog "Started Stage 5 backend on port $backendPort."
    }

    $frontendPort = $null
    foreach ($candidate in 5173..5178) {
        if (-not (Test-PortAvailable $candidate) -and (Test-FrontendProxy $candidate)) {
            $frontendPort = $candidate
            Write-LauncherLog "Reusing frontend on port $frontendPort."
            break
        }
    }

    if ($null -eq $frontendPort) {
        foreach ($candidate in 5173..5178) {
            if (Test-PortAvailable $candidate) { $frontendPort = $candidate; break }
        }
        if ($null -eq $frontendPort) { throw "No free frontend port found in 5173-5178." }

        $frontendDir = Join-Path $projectRoot "frontend"
        if (-not (Test-Path (Join-Path $frontendDir "node_modules"))) {
            Push-Location $frontendDir
            try { & npm.cmd install } finally { Pop-Location }
        }

        $env:CLIPPER_API_TARGET = "http://127.0.0.1:$backendPort"
        $frontendOut = Join-Path $workPath "frontend-$frontendPort.log"
        $frontendErr = Join-Path $workPath "frontend-$frontendPort-error.log"
        $frontendCommand = "npm.cmd run dev -- --host 127.0.0.1 --port $frontendPort --strictPort"
        Start-Process -FilePath $env:ComSpec -ArgumentList @("/c", $frontendCommand) `
            -WorkingDirectory $frontendDir -WindowStyle Hidden `
            -RedirectStandardOutput $frontendOut -RedirectStandardError $frontendErr | Out-Null

        $ready = $false
        for ($attempt = 0; $attempt -lt 30; $attempt++) {
            Start-Sleep -Seconds 1
            try {
                $response = Invoke-WebRequest -Uri "http://127.0.0.1:$frontendPort/" -TimeoutSec 2
                if ($response.StatusCode -eq 200 -and (Test-FrontendProxy $frontendPort)) {
                    $ready = $true
                    break
                }
            } catch { }
        }
        if (-not $ready) { throw "Frontend did not start or its API proxy is incorrect. Check $frontendErr." }
        Write-LauncherLog "Started frontend on port $frontendPort with API target $backendPort."
    }

    $appUrl = "http://127.0.0.1:$frontendPort"
    try {
        Start-Process -FilePath $appUrl -ErrorAction Stop
    } catch {
        $chromePath = "C:\Program Files\Google\Chrome\Application\chrome.exe"
        if (Test-Path $chromePath) {
            Start-Process -FilePath $chromePath -ArgumentList @("--new-window", $appUrl) -ErrorAction Stop
        } else {
            Write-LauncherLog "Could not auto-open the browser. Open $appUrl manually."
        }
    }
    Write-LauncherLog "Opened $appUrl in the default browser."
    Write-Host "Clipper is open: $appUrl" -ForegroundColor Green
    Write-Host "Backend/API: http://127.0.0.1:$backendPort" -ForegroundColor DarkGray
} catch {
    Write-LauncherLog "Launch failed: $($_.Exception.Message)"
    try {
        Add-Type -AssemblyName System.Windows.Forms
        [System.Windows.Forms.MessageBox]::Show(
            "Clipper start nahi ho paya. Details: $launcherLog",
            "Clipper startup error",
            [System.Windows.Forms.MessageBoxButtons]::OK,
            [System.Windows.Forms.MessageBoxIcon]::Error
        ) | Out-Null
    } catch { }
    Write-Error "$($_.Exception.Message) Details: $launcherLog"
    exit 1
}
