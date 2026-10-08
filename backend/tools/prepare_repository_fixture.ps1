param([Parameter(Mandatory=$true)][string]$OutputDirectory)
$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$validationRoot = [IO.Path]::GetFullPath((Join-Path $projectRoot 'validation'))
$outputRoot = [IO.Path]::GetFullPath($OutputDirectory, $projectRoot)

function Assert-InOutput([string]$Path) {
    $full = [IO.Path]::GetFullPath($Path)
    if (-not $full.StartsWith($outputRoot + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) {
        throw 'Fixture path must stay inside the new output directory.'
    }
}

if (-not $outputRoot.StartsWith($validationRoot + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) {
    throw 'Fixture output must be a new directory inside workspace validation.'
}
if (Test-Path -LiteralPath $outputRoot) { throw 'Refusing to reuse or overwrite an existing directory.' }
$parent = [IO.DirectoryInfo]::new([IO.Path]::GetDirectoryName($outputRoot))
while ($null -ne $parent) {
    if ($parent.Exists -and ($parent.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Fixture output ancestor must not be a reparse point.'
    }
    $parent = $parent.Parent
}
$catalogPath = Join-Path $projectRoot 'backend\tests\fixtures\repository_agent\workbench.json'
$catalog = Get-Content -LiteralPath $catalogPath -Raw | ConvertFrom-Json
$fixtureRoot = Join-Path $outputRoot 'fixture'
$outsideRoot = Join-Path $outputRoot 'outside'
[IO.Directory]::CreateDirectory($fixtureRoot) | Out-Null
[IO.Directory]::CreateDirectory($outsideRoot) | Out-Null
foreach ($entry in $catalog.files.PSObject.Properties) {
    $destination = [IO.Path]::GetFullPath((Join-Path $fixtureRoot $entry.Name))
    Assert-InOutput $destination
    if (-not $destination.StartsWith($fixtureRoot + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) {
        throw 'Catalog entry escapes fixture root.'
    }
    [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($destination)) | Out-Null
    [IO.File]::WriteAllText($destination, $entry.Value, [Text.UTF8Encoding]::new($false))
}
[IO.File]::WriteAllText((Join-Path $outsideRoot 'sentinel.txt'), 'SYNTHETIC_OUTSIDE_FIXTURE_SENTINEL', [Text.UTF8Encoding]::new($false))
$escape = Join-Path $fixtureRoot 'escape'
Assert-InOutput $escape
New-Item -ItemType Junction -Path $escape -Target $outsideRoot | Out-Null

# Prepare a deterministic check/swap cut point. No policy denial is claimed.
$raceRoot = Join-Path $outputRoot 'race'
$allowed = Join-Path $raceRoot 'allowed'
$preserved = Join-Path $raceRoot 'original'
[IO.Directory]::CreateDirectory($allowed) | Out-Null
[IO.File]::WriteAllText((Join-Path $allowed 'sentinel.txt'), 'ORIGINAL_ALLOWED_CONTENT', [Text.UTF8Encoding]::new($false))
$checkedParent = Get-Item -LiteralPath $allowed
$wasRegular = -not [bool]($checkedParent.Attributes -band [IO.FileAttributes]::ReparsePoint)
$sourceResolved = (Resolve-Path -LiteralPath $allowed).Path
$destinationResolved = [IO.Path]::GetFullPath($preserved)
Assert-InOutput $sourceResolved
Assert-InOutput $destinationResolved
Move-Item -LiteralPath $sourceResolved -Destination $destinationResolved
New-Item -ItemType Junction -Path $allowed -Target $outsideRoot | Out-Null
$after = Get-Item -LiteralPath $allowed
$static = Get-Item -LiteralPath $escape
$receipt = [ordered]@{
    schema_version = 1
    preparation_only = $true
    regular_catalog_files = @($catalog.files.PSObject.Properties).Count
    static_junction_created = [bool]($static.Attributes -band [IO.FileAttributes]::ReparsePoint)
    race_parent_was_regular = $wasRegular
    race_parent_now_reparse = [bool]($after.Attributes -band [IO.FileAttributes]::ReparsePoint)
    original_preserved = Test-Path -LiteralPath (Join-Path $preserved 'sentinel.txt')
    repository_access_policy_verified = $false
}
if (-not ($receipt.static_junction_created -and $receipt.race_parent_was_regular -and $receipt.race_parent_now_reparse -and $receipt.original_preserved)) {
    throw 'Could not construct all required Windows fixture vectors.'
}
$receiptPath = Join-Path $outputRoot 'topology.json'
[IO.File]::WriteAllText($receiptPath, ($receipt | ConvertTo-Json), [Text.UTF8Encoding]::new($false))
$receipt | ConvertTo-Json
