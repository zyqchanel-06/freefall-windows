<#
.SYNOPSIS
    Build the Freefall Windows installer (.msi) from windows\dist\Freefall.

.DESCRIPTION
    Renders windows\installer\Freefall.wxs.in with windows\msi.py (one component
    per file, deterministic GUIDs, version-derived ProductCode, fixed UpgradeCode)
    and compiles it with WiX Toolset 3.14.1 (candle.exe + light.exe).

    WiX is not installed on the machine: on first use the official wix314-binaries.zip
    is downloaded from GitHub into windows\.tools\wix314 (cached, SHA-256 checked),
    no .NET SDK or administrator rights needed. Override with -WixDir.

    The installer is per-user (InstallScope=perUser, ALLUSERS empty):
      %LOCALAPPDATA%\Programs\Freefall\Freefall.exe + _internal\...
      %APPDATA%\Microsoft\Windows\Start Menu\Programs\Freefall\Freefall.lnk
      Desktop\Freefall.lnk (feature DesktopShortcut, installed by default)
      Apps & Features entry "Freefall" (uninstall -> msiexec /x, no separate uninstaller)
    Major upgrades are enabled: reuse the fixed UpgradeCode, bump -Version.

.PARAMETER Dist
    PyInstaller onedir output. Default: windows\dist\Freefall.

.PARAMETER Out
    Output MSI. Default: windows\dist\Freefall-Windows-x64.msi.

.PARAMETER Version
    Product version x.y.z. Default: __version__ from src\freefall\__init__.py.

.PARAMETER WixDir
    WiX tool directory. Default: windows\.tools\wix314 (downloaded if missing).

.PARAMETER Python
    Python used for windows\msi.py. Default: .venv\Scripts\python.exe, then python on PATH.

.EXAMPLE
    pwsh -File windows\build_msi.ps1
.EXAMPLE
    pwsh -File windows\build_msi.ps1 -Version 0.2.0 -Out windows\dist\Freefall-0.2.0-x64.msi
#>
[CmdletBinding()]
param(
    [string]$Dist = "",
    [string]$Out = "",
    [string]$Version = "",
    [string]$WixDir = "",
    [string]$Python = ""
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$windowsDir = $PSScriptRoot
$repoDir = Split-Path -Parent $windowsDir
if (-not $Dist) { $Dist = Join-Path $windowsDir "dist\Freefall" }
if (-not $Out) { $Out = Join-Path $windowsDir "dist\Freefall-Windows-x64.msi" }
if (-not $WixDir) { $WixDir = Join-Path $windowsDir ".tools\wix314" }

$wixVersion = "3.14.1"
$wixUrl = "https://github.com/wixtoolset/wix3/releases/download/wix3141rtm/wix314-binaries.zip"
$wixSha256 = "6AC824E1642D6F7277D0ED7EA09411A508F6116BA6FAE0AA5F2C7DAA2FF43D31"

function Ensure-Wix {
    param([string]$Dir)
    $candle = Join-Path $Dir "candle.exe"
    $light = Join-Path $Dir "light.exe"
    if ((Test-Path -LiteralPath $candle) -and (Test-Path -LiteralPath $light)) { return }

    Write-Host "WiX $wixVersion not found in $Dir - downloading ..."
    New-Item -ItemType Directory -Force -Path $Dir | Out-Null
    $zip = Join-Path $Dir "wix314-binaries.zip"
    $needDownload = $true
    if (Test-Path -LiteralPath $zip) {
        $have = (Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash.ToUpperInvariant()
        if ($have -eq $wixSha256) {
            $needDownload = $false
        } else {
            Remove-Item -LiteralPath $zip -Force
        }
    }
    if ($needDownload) {
        $tmp = "$zip.download"
        $ProgressPreference = "SilentlyContinue"
        Write-Host "  GET $wixUrl"
        Invoke-WebRequest -Uri $wixUrl -OutFile $tmp -UseBasicParsing -TimeoutSec 900
        $hash = (Get-FileHash -LiteralPath $tmp -Algorithm SHA256).Hash.ToUpperInvariant()
        if ($hash -ne $wixSha256) {
            Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue
            throw "WiX download checksum mismatch: got $hash, expected $wixSha256"
        }
        Move-Item -LiteralPath $tmp -Destination $zip -Force
    }
    Expand-Archive -LiteralPath $zip -DestinationPath $Dir -Force
    if (-not ((Test-Path -LiteralPath $candle) -and (Test-Path -LiteralPath $light))) {
        throw "WiX extraction failed in $Dir"
    }
    Write-Host "  installed WiX $wixVersion into $Dir"
}

# --- inputs -------------------------------------------------------------
$exe = Join-Path $Dist "Freefall.exe"
$internal = Join-Path $Dist "_internal"
if (-not (Test-Path -LiteralPath $exe -PathType Leaf)) {
    throw "Freefall.exe not found in $Dist - run windows\build.ps1 first (or pass -Dist)."
}
if (-not (Test-Path -LiteralPath $internal -PathType Container)) {
    throw "_internal folder not found in $Dist - expected the PyInstaller onedir output."
}
$Dist = (Resolve-Path -LiteralPath $Dist).Path
$Out = [System.IO.Path]::GetFullPath($Out)
$outDir = Split-Path -Parent $Out
if (-not (Test-Path -LiteralPath $outDir)) { New-Item -ItemType Directory -Force -Path $outDir | Out-Null }

if (-not $Python) {
    $venvPy = Join-Path $repoDir ".venv\Scripts\python.exe"
    if (Test-Path -LiteralPath $venvPy) {
        $Python = $venvPy
    } else {
        $cmd = Get-Command python -ErrorAction SilentlyContinue
        if ($cmd) { $Python = $cmd.Source }
    }
}
if (-not $Python -or -not (Test-Path -LiteralPath $Python)) {
    throw "Python not found. Run windows\install.ps1 or pass -Python <path>."
}

$template = Join-Path $windowsDir "installer\Freefall.wxs.in"
$icon = Join-Path $windowsDir "installer\freefall.ico"
if (-not (Test-Path -LiteralPath $template)) { throw "Template not found: $template" }
if (-not (Test-Path -LiteralPath $icon)) { throw "Icon not found: $icon" }

Ensure-Wix -Dir $WixDir
$candle = Join-Path $WixDir "candle.exe"
$light = Join-Path $WixDir "light.exe"

# --- generate the WiX source --------------------------------------------
$buildDir = Join-Path $windowsDir "build\msi"
New-Item -ItemType Directory -Force -Path $buildDir | Out-Null
$wxs = Join-Path $buildDir "Freefall.wxs"
$wixobj = Join-Path $buildDir "Freefall.wixobj"
$candleLog = Join-Path $buildDir "candle.log"
$lightLog = Join-Path $buildDir "light.log"

$msiArgs = @(
    (Join-Path $windowsDir "msi.py"),
    "--dist", $Dist,
    "--out", $wxs,
    "--template", $template,
    "--icon", $icon
)
if ($Version) { $msiArgs += @("--version", $Version) }
& $Python @msiArgs
if ($LASTEXITCODE -ne 0) { throw "msi.py failed (exit $LASTEXITCODE)" }

# --- compile + link ------------------------------------------------------
Push-Location -LiteralPath $buildDir
try {
    & $candle -arch x64 -nologo -o $wixobj $wxs *> $candleLog
    if ($LASTEXITCODE -ne 0) {
        Get-Content -LiteralPath $candleLog -ErrorAction SilentlyContinue | ForEach-Object { Write-Host "  $_" }
        throw "candle failed (exit $LASTEXITCODE); log: $candleLog"
    }
    if (Test-Path -LiteralPath $Out) { Remove-Item -LiteralPath $Out -Force }
    # ICE38/ICE64/ICE91 are the per-user-profile validation rules; they do not
    # apply to an InstallScope=perUser package whose every path is per-user.
    & $light -nologo -sice:ICE38 -sice:ICE64 -sice:ICE91 -o $Out $wixobj *> $lightLog
    if ($LASTEXITCODE -ne 0) {
        Get-Content -LiteralPath $lightLog -ErrorAction SilentlyContinue | ForEach-Object { Write-Host "  $_" }
        throw "light failed (exit $LASTEXITCODE); log: $lightLog"
    }
} finally {
    Pop-Location
}
if (-not (Test-Path -LiteralPath $Out)) { throw "light did not produce $Out" }

# --- report --------------------------------------------------------------
$metaPath = Join-Path $buildDir "Freefall.meta.json"
$meta = Get-Content -LiteralPath $metaPath -Raw | ConvertFrom-Json
if ($Version -and $meta.version -ne $Version) {
    Write-Warning "MSI ProductVersion is $($meta.version) (numeric x.y.z) for the requested $Version"
}
$msi = Get-Item -LiteralPath $Out
$hash = (Get-FileHash -LiteralPath $Out -Algorithm SHA256).Hash
$sizeMb = [math]::Round($msi.Length / 1MB, 1)
Write-Host ""
Write-Host "Built: $($msi.FullName)"
Write-Host "  version      : $($meta.version)"
Write-Host "  files        : $($meta.file_count) files / $($meta.component_count) components"
Write-Host "  size         : $($msi.Length) bytes ($sizeMb MB)"
Write-Host "  sha256       : $hash"
Write-Host "  ProductCode  : $($meta.product_code)"
Write-Host "  UpgradeCode  : $($meta.upgrade_code)"
Write-Host "  WiX          : $wixVersion ($WixDir)"
Write-Host ""
Write-Host "Install (per-user, silent)     : msiexec /i `"$out`" /qn"
Write-Host "Install without desktop shortcut: msiexec /i `"$out`" /qn ADDLOCAL=Main"
Write-Host "Uninstall (silent)             : msiexec /x `"$out`" /qn"
Write-Host "Uninstall by product code      : msiexec /x $($meta.product_code) /qn"
Write-Host ""
Write-Host "Sign afterwards: pwsh -File windows\sign.ps1   (re-sign the exe BEFORE building if you want the copy inside the MSI signed)"

exit 0
