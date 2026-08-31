$ErrorActionPreference = 'Stop'

$frontendRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$backendRoot = (Resolve-Path (Join-Path $frontendRoot '..\backend')).Path
$backendPython = Join-Path $backendRoot '.venv\Scripts\python.exe'
$backendEntry = Join-Path $backendRoot 'main.py'
$desktopBackendRoot = Join-Path $frontendRoot 'desktop\backend'
$workRoot = Join-Path $backendRoot 'build\electron-backend'

if (-not (Test-Path -LiteralPath $backendPython)) {
    throw "Backend Python runtime was not found: $backendPython"
}
if (-not (Test-Path -LiteralPath $backendEntry)) {
    throw "Backend entry point was not found: $backendEntry"
}

New-Item -ItemType Directory -Force -Path $desktopBackendRoot | Out-Null
New-Item -ItemType Directory -Force -Path $workRoot | Out-Null

& $backendPython -m PyInstaller `
    --noconfirm `
    --clean `
    --onedir `
    --console `
    --name AstraCoreBackend `
    --distpath $desktopBackendRoot `
    --workpath $workRoot `
    --specpath $workRoot `
    $backendEntry

if ($LASTEXITCODE -ne 0) {
    throw "Backend packaging failed with exit code $LASTEXITCODE"
}

$backendExecutable = Join-Path $desktopBackendRoot 'AstraCoreBackend\AstraCoreBackend.exe'
if (-not (Test-Path -LiteralPath $backendExecutable)) {
    throw "Packaged backend executable was not generated: $backendExecutable"
}

$backendFile = Get-Item -LiteralPath $backendExecutable
Write-Host "Packaged backend ready: $($backendFile.FullName) ($($backendFile.Length) bytes)"
