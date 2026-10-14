param([string]$Python)
$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
if (-not $Python) { $Python = Join-Path $projectRoot '.venv\Scripts\python.exe' }
$assetRoot = Join-Path $projectRoot 'backend\native\appcontainer'
$runtimeRoot = Join-Path $assetRoot 'python-runtime'
$receiptPath = Join-Path $assetRoot 'appcontainer-integrity.json'
if ((Test-Path -LiteralPath $runtimeRoot) -or (Test-Path -LiteralPath $receiptPath)) {
    throw 'Build requires a clean checkout without generated native runtime assets.'
}
$version = & $Python -c 'import sys; print("%s.%s" % sys.version_info[:2])'
if ($LASTEXITCODE -ne 0 -or $version.Trim() -ne '3.12') { throw 'CPython 3.12 is required.' }
$basePython = & $Python -c 'import sys; print(sys.base_prefix)'
if ($LASTEXITCODE -ne 0) { throw 'Cannot resolve the trusted Python installation.' }
$compiler = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path -LiteralPath $compiler)) { throw 'Windows x64 .NET Framework C# compiler is required.' }
$helper = Join-Path $assetRoot 'XingShu.AppContainerRunner.exe'
$sources = @('Runner.cs', 'RuntimeFiles.cs', 'TokenVerification.cs', 'Win32.cs') | ForEach-Object { Join-Path $assetRoot $_ }
& $compiler /nologo /target:exe /platform:x64 /optimize+ "/out:$helper" @sources
if ($LASTEXITCODE -ne 0) { throw 'Native helper compilation failed.' }
& $Python (Join-Path $PSScriptRoot 'build_appcontainer_runtime.py') $basePython.Trim() $runtimeRoot
if ($LASTEXITCODE -ne 0) { throw 'Isolated runtime build failed; no readiness receipt was issued.' }
$runtimeLock = Get-Content -LiteralPath (Join-Path $runtimeRoot 'runtime-lock.json') -Raw | ConvertFrom-Json
$receipt = [ordered]@{
    schema_version = 1
    helper_sha256 = (Get-FileHash -LiteralPath $helper -Algorithm SHA256).Hash.ToLowerInvariant()
    runtime_sha256 = $runtimeLock.tree_sha256
}
[IO.File]::WriteAllText($receiptPath, ($receipt | ConvertTo-Json), [Text.UTF8Encoding]::new($false))
Write-Output 'Development assets built. Readiness is only a candidate; native acceptance must still pass.'
