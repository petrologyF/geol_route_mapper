param(
    [string]$Profile = "default",
    [string]$QgisPython = "",
    [switch]$SkipTests,
    [switch]$Push
)

$ErrorActionPreference = "Stop"
$RepoDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$PluginName = "geol_route_mapper"
$PluginDest = Join-Path $env:APPDATA "QGIS\QGIS3\profiles\$Profile\python\plugins\$PluginName"
$DistDir = Join-Path $RepoDir "dist"
$ZipPath = Join-Path $DistDir "$PluginName.zip"

function Resolve-QgisPython {
    param([string]$ExplicitPath)
    if ($ExplicitPath) {
        if (Test-Path $ExplicitPath) { return $ExplicitPath }
        throw "Specified QgisPython not found: $ExplicitPath"
    }

    $candidates = @()
    $qgisRoots = Get-ChildItem "C:\Program Files\QGIS*" -Directory -ErrorAction SilentlyContinue |
        Sort-Object Name -Descending
    foreach ($root in $qgisRoots) {
        $candidates += (Join-Path $root.FullName "bin\python-qgis-ltr.bat")
        $candidates += (Join-Path $root.FullName "bin\python-qgis.bat")
    }
    $candidates += "C:\OSGeo4W\bin\python-qgis-ltr.bat"
    $candidates += "C:\OSGeo4W\bin\python-qgis.bat"
    $candidates += "C:\OSGeo4W64\bin\python-qgis.bat"

    foreach ($c in $candidates) {
        if (Test-Path $c) { return $c }
    }
    return "python"
}

$PythonExe = Resolve-QgisPython -ExplicitPath $QgisPython

if (-not $SkipTests) {
    Write-Host "[1/3] Running unit tests ($PythonExe)..."
    & $PythonExe -m unittest discover -s (Join-Path $RepoDir "tests") -v
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} else {
    Write-Host "[1/3] Skipping unit tests."
}

Write-Host "[2/3] Deploying to QGIS plugin folder: $PluginDest"
if (Test-Path $PluginDest) {
    Remove-Item -LiteralPath $PluginDest -Recurse -Force
}
New-Item -ItemType Directory -Path $PluginDest -Force | Out-Null
New-Item -ItemType Directory -Path $DistDir -Force | Out-Null
if (Test-Path $ZipPath) {
    Remove-Item -LiteralPath $ZipPath -Force
}

Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem

$ExcludeDirs = @('.git', '.github', '.claude', '.agents', '__pycache__', '.pytest_cache', 'tests', 'dist', 'docs', 'dev_notes', 'graphify-out', 'skills')
$ExcludeFiles = @('.gitignore', 'reinstall.ps1', 'reinstall.bat', 'REVIEW_BUNDLE.md', 'TODO.md', 'plan.md',
    'AGENTS.md', 'CLAUDE.md', 'TASKS.md', 'MEMORY.md', 'PRD.md', 'ARCHITECTURE.md', 'DESIGN.md', 'SPEC.md', 'RULES.md', '.env')
$ExcludeExts = @('.pyc', '.pyo', '.bundle', '.log', '.db', '.db-wal', '.db-shm', '.db-journal')

$zip = [System.IO.Compression.ZipFile]::Open($ZipPath, [System.IO.Compression.ZipArchiveMode]::Create)
try {
    $files = Get-ChildItem -LiteralPath $RepoDir -Recurse -File | Sort-Object FullName
    foreach ($f in $files) {
        $rel = $f.FullName.Substring($RepoDir.Length).TrimStart('\', '/')
        $parts = $rel -split '[\\/]'
        $skipDir = $false
        foreach ($part in $parts) {
            if ($ExcludeDirs -contains $part) { $skipDir = $true; break }
        }
        if ($skipDir) { continue }
        if ($ExcludeFiles -contains $f.Name) { continue }
        if ($ExcludeExts -contains $f.Extension.ToLower()) { continue }

        $destFile = Join-Path $PluginDest $rel
        $destParent = Split-Path -Parent $destFile
        if (-not (Test-Path $destParent)) {
            New-Item -ItemType Directory -Path $destParent -Force | Out-Null
        }
        [System.IO.File]::Copy($f.FullName, $destFile, $true)

        $entryName = "$PluginName/" + ($rel -replace '\\', '/')
        [System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile($zip, $f.FullName, $entryName) | Out-Null
    }
} finally {
    $zip.Dispose()
}

# Shown in the panel so that the tested version is unambiguous.
$commit = git -C $RepoDir rev-parse --short HEAD
if (git -C $RepoDir status --porcelain) { $commit = "$commit+uncommitted" }
$build = "$commit / installed $(Get-Date -Format 'yyyy-MM-dd HH:mm')"
[System.IO.File]::WriteAllText((Join-Path $PluginDest "build.txt"), $build)
Write-Host "Deployed and packaged: $ZipPath"

if ($Push) {
    if (Test-Path (Join-Path $RepoDir ".git")) {
        Write-Host "[3/3] Pushing to GitHub..."
        git -C $RepoDir add -A
        git -C $RepoDir commit -m "chore: update $PluginName" 2>$null
        git -C $RepoDir push
    } else {
        Write-Host "[3/3] Git repository not found in $RepoDir; skipping push."
    }
} else {
    Write-Host "[3/3] Done! Restart QGIS or press Ctrl+F5 (Plugin Reloader) to reload $PluginName."
}
