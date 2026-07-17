# Start Butler API (loads local .env, uses local data dir).
# Usage:
#   .\start.ps1
#   .\start.ps1 -Dev          # also start Vite UI on :5173
#   .\start.ps1 -NoBrowser

param(
    [switch]$Dev,
    [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"
$Root = $PSScriptRoot
$VenvPython = Join-Path $Root ".venv\Scripts\python.exe"
$DataDir = Join-Path $Root "data"

# Prefer project .env; optionally fall back to sibling grok-master/.env
$EnvCandidates = @(
    (Join-Path $Root ".env"),
    (Join-Path (Split-Path $Root -Parent) "grok-master\.env")
)

if (-not (Test-Path $VenvPython)) {
    Write-Host "Missing venv at $VenvPython"
    Write-Host "Run: python -m venv .venv; .\.venv\Scripts\Activate.ps1; pip install -e ."
    exit 1
}

$loadedEnv = $null
foreach ($EnvFile in $EnvCandidates) {
    if (-not (Test-Path $EnvFile)) { continue }
    Get-Content $EnvFile | ForEach-Object {
        $line = $_.Trim()
        if (-not $line -or $line.StartsWith("#") -or -not $line.Contains("=")) { return }
        $parts = $line.Split("=", 2)
        $key = $parts[0].Trim()
        $value = $parts[1].Trim().Trim("'").Trim('"')
        if ($key -and -not [System.Environment]::GetEnvironmentVariable($key, "Process")) {
            [System.Environment]::SetEnvironmentVariable($key, $value, "Process")
        }
    }
    $loadedEnv = $EnvFile
    break
}
if ($loadedEnv) {
    Write-Host "Loaded env from $loadedEnv"
} else {
    Write-Host "No .env found (continuing)"
}

$env:BUTLER_HOME = $DataDir
Set-Location $Root

# Free port 8787 if something stale is listening
try {
    Get-NetTCPConnection -LocalPort 8787 -ErrorAction SilentlyContinue |
        ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }
} catch { }

if ($Dev) {
    $frontend = Join-Path $Root "frontend"
    if (-not (Test-Path (Join-Path $frontend "node_modules"))) {
        Write-Host "frontend/node_modules missing - run npm install in frontend first"
        exit 1
    }
    Write-Host "Starting Vite on http://127.0.0.1:5173/"
    Start-Process -FilePath "npm" -ArgumentList "run","dev" -WorkingDirectory $frontend -WindowStyle Normal
}

Write-Host "Butler API -> http://127.0.0.1:8787/"
Write-Host "Data dir   -> $DataDir"
Write-Host "Ctrl+C to stop."
Write-Host ""

if (-not $NoBrowser) {
    Start-Process "http://127.0.0.1:8787/"
}

& $VenvPython -m butler.main
