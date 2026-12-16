<#
.SYNOPSIS
    Build a standalone Freefall.exe (PyInstaller) next to the checkout.
.DESCRIPTION
    Bundles the panel, the Freefall brain and its dependencies into one windowed executable:
    windows\dist\Freefall.exe. Needs the developer environment from install.ps1.
#>
param([switch]$Clean)

$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot
$venvPy = Join-Path $repo ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPy)) { throw "Run windows\install.ps1 first." }

$have = & $venvPy -c "import PyInstaller, sys; print(PyInstaller.__version__)" 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Installing PyInstaller ..."
    & $venvPy -m pip install --disable-pip-version-check "pyinstaller==6.22.3"
}
if ($Clean) { Remove-Item -Recurse -Force (Join-Path $PSScriptRoot "build"), (Join-Path $PSScriptRoot "dist") -ErrorAction SilentlyContinue }

& $venvPy -m PyInstaller `
    --noconfirm --clean --windowed --name Freefall `
    --icon (Join-Path $PSScriptRoot "assets\freefall.ico") `
    --add-data "$PSScriptRoot\assets;assets" `
    --paths (Join-Path $repo "src") `
    --collect-submodules freefall `
    --distpath (Join-Path $PSScriptRoot "dist") `
    --workpath (Join-Path $PSScriptRoot "build") `
    --specpath (Join-Path $PSScriptRoot "build") `
    (Join-Path $PSScriptRoot "run_freefall.pyw")
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed." }
$distDir = Join-Path $PSScriptRoot "dist\Freefall"
$exePath = Join-Path $distDir "Freefall.exe"
$zipPath = Join-Path $PSScriptRoot "dist\Freefall-Windows-x64.zip"
& (Join-Path $PSScriptRoot "package.ps1") -DistDir $distDir -OutputZip $zipPath
Write-Host "Built: $exePath"
Write-Host "Built: $zipPath"
