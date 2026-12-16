<#
.SYNOPSIS
    Package the built Freefall onedir folder into Freefall-Windows-x64.zip.
.DESCRIPTION
    Compresses windows\dist\Freefall into windows\dist\Freefall-Windows-x64.zip
    atomically (temporary file + move). Run it again after signing Freefall.exe so
    the zip carries the signed binary; sign.ps1 does this automatically.
.PARAMETER DistDir
    Folder produced by build.ps1. Default: windows\dist\Freefall.
.PARAMETER OutputZip
    Zip to write. Default: windows\dist\Freefall-Windows-x64.zip.
#>
[CmdletBinding()]
param(
    [string]$DistDir = "",
    [string]$OutputZip = ""
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$windowsDir = $PSScriptRoot
if (-not $DistDir) { $DistDir = Join-Path $windowsDir "dist\Freefall" }
if (-not $OutputZip) { $OutputZip = Join-Path $windowsDir "dist\Freefall-Windows-x64.zip" }
if (!(Test-Path -LiteralPath $DistDir -PathType Container)) { throw "Build output not found: $DistDir (run windows\build.ps1 first)." }
$dist = (Resolve-Path -LiteralPath $DistDir).Path
$exePath = Join-Path $dist "Freefall.exe"
$internalDir = Join-Path $dist "_internal"
if (!(Test-Path -LiteralPath $exePath -PathType Leaf)) { throw "Freefall.exe was not produced at $exePath" }
if (!(Test-Path -LiteralPath $internalDir -PathType Container)) { throw "_internal was not produced at $internalDir" }

$outDir = Split-Path -Parent $OutputZip
if (-not (Test-Path -LiteralPath $outDir -PathType Container)) { New-Item -ItemType Directory -Path $outDir -Force | Out-Null }
$tempZip = Join-Path $outDir ("Freefall-" + [guid]::NewGuid() + ".zip")
try {
    Compress-Archive -LiteralPath $dist -DestinationPath $tempZip -ErrorAction Stop
    Move-Item -LiteralPath $tempZip -Destination $OutputZip -Force -ErrorAction Stop
} finally {
    if (Test-Path -LiteralPath $tempZip) { Remove-Item -LiteralPath $tempZip -Force }
}
Write-Host "Packaged: $OutputZip"
