# Build the FastAPI service as a windowless, pre-extracted Tauri sidecar.
# A one-file PyInstaller executable must unpack roughly a gigabyte of runtime
# files on every cold start.  The onedir layout is installed once by NSIS and
# starts directly from the bundled resource directory.

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$backendRoot = Join-Path (Split-Path -Parent $projectRoot) 'backend'
$python = Join-Path $backendRoot '.venv\Scripts\python.exe'
$binaryDirectory = Join-Path $projectRoot 'src-tauri\binaries'
$sidecarDirectory = Join-Path $binaryDirectory 'AstraCoreBackend'

if (-not (Test-Path -LiteralPath $python)) {
    throw "未找到后端虚拟环境：$python"
}

& $python -m PyInstaller --noconfirm --clean --onedir --noconsole `
    --name AstraCoreBackend `
    --distpath $binaryDirectory `
    --workpath (Join-Path $backendRoot 'build\tauri-backend-onedir') `
    --specpath (Join-Path $backendRoot 'build\tauri-backend-onedir') `
    (Join-Path $backendRoot 'sidecar_entry.py')

if ($LASTEXITCODE -ne 0) {
    throw "后端 sidecar 打包失败，退出代码：$LASTEXITCODE"
}

$sidecarExecutable = Join-Path $sidecarDirectory 'AstraCoreBackend.exe'
if (-not (Test-Path -LiteralPath $sidecarExecutable)) {
    throw "后端 sidecar 输出不存在：$sidecarExecutable"
}
