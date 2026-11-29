# Photo Cropper — 통합 검증 스크립트 (PowerShell)
# Python exit code만 신뢰합니다 (stderr 로그로 인한 false negative 방지).

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot

function Resolve-AppDir {
    param([string]$Root)
    foreach ($name in @("opencv", ";opencv")) {
        $candidate = Join-Path $Root $name
        if (Test-Path -LiteralPath $candidate) {
            return $candidate
        }
    }
    throw "App directory not found (expected opencv/ or ;opencv/ under $Root)"
}

$AppDir = Resolve-AppDir -Root $RepoRoot
Write-Host "==> App directory: $AppDir"

# Prefer the project venv when it exists so the gate runs against the
# pinned dependency set even if the ambient Python lacks them (CI has
# no .venv and falls back to PATH binaries, unchanged behavior there).
function Resolve-ToolPath {
    param([string]$Name)
    $VenvBin = Join-Path $AppDir ".venv/Scripts/$Name"
    if (Test-Path -LiteralPath $VenvBin) {
        return $VenvBin
    }
    return $Name
}

$Python = Resolve-ToolPath "python.exe"
$Ruff = Resolve-ToolPath "ruff.exe"
$Pyright = Resolve-ToolPath "pyright.exe"
Write-Host "==> Python: $Python"

$env:PYTHONUTF8 = "1"
$env:QT_QPA_PLATFORM = "offscreen"
$env:PHOTOCROPPER_OFFLINE = "1"

Push-Location -LiteralPath $AppDir
try {
    Write-Host "==> compileall"
    & $Python -m compileall -q photo_cropper
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    Write-Host "==> selftest"
    & $Python -m photo_cropper.selftest
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    Write-Host "==> pytest (unit)"
    & $Python -m pytest tests/test_path_validation.py tests/test_ui_fluent.py -q
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    Write-Host "==> ruff"
    & $Ruff check photo_cropper
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    Write-Host "==> pyright"
    $PyrightConfig = Join-Path $RepoRoot "pyrightconfig.json"
    if (-not (Test-Path -LiteralPath $PyrightConfig)) {
        $PyrightConfig = Join-Path $AppDir "pyrightconfig.json"
    }
    & $Pyright --project $PyrightConfig
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    Write-Host "VERIFY OK"
    exit 0
}
finally {
    Pop-Location
}