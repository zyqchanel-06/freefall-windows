<#
.SYNOPSIS
    Install Freefall for Windows: a Python environment, the brain, the tray/voice extras and shortcuts.

.DESCRIPTION
    Creates .venv in the repository root, installs the freefall package in editable mode with the
    Windows desktop extras (pystray for the tray icon, sounddevice for push-to-talk audio), and adds
    Freefall shortcuts to the Desktop and Start Menu.

.PARAMETER Python
    Full path to a Python 3.11+ interpreter. Default: py -3, then python on PATH.

.PARAMETER NoShortcut
    Do not create Desktop / Start Menu shortcuts.

.PARAMETER Voice
    Also enable the microphone (sounddevice) extra, on top of the desktop panel.
#>
param(
    [string]$Python = "",
    [switch]$NoShortcut,
    [switch]$Voice
)

$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot
$venv = Join-Path $repo ".venv"
$venvPy = Join-Path $venv "Scripts\python.exe"
$venvPyw = Join-Path $venv "Scripts\pythonw.exe"

function Find-Python {
    if ($Python) {
        if (-not (Test-Path $Python)) { throw "Python not found: $Python" }
        return @($Python)
    }
    $py = Get-Command py -ErrorAction SilentlyContinue
    if ($py) { return @("py", "-3") }
    $python = Get-Command python -ErrorAction SilentlyContinue
    if ($python) { return @("python") }
    throw "No Python 3.11+ found. Install it from python.org, or pass -Python <path>."
}

if (-not (Test-Path $venvPy)) {
    Write-Host "Creating .venv ..."
    $cmd = Find-Python
    $uv = Get-Command uv -ErrorAction SilentlyContinue
    if ($uv) {
        & uv venv --python ">=3.11" --quiet $venv
    } else {
        $rest = @()
        if ($cmd.Count -gt 1) { $rest = $cmd[1..($cmd.Count - 1)] }
        & $cmd[0] @rest -m venv $venv
    }
    if (-not (Test-Path $venvPy)) { throw "Could not create $venv" }
    $ok = & $venvPy -c "import sys; print(sys.version_info >= (3, 11))"
    if ($ok -ne "True") { throw "Freefall needs Python 3.11 or later; got $(& $venvPy -c 'import sys; print(sys.version)')" }
}

$extra = if ($Voice) { ".[windows,voice,dev]" } else { ".[windows,dev]" }
Write-Host "Installing Freefall and its dependencies ($extra) ..."
$uv = Get-Command uv -ErrorAction SilentlyContinue
if ($uv) {
    Push-Location $repo
    try { & uv pip install --python $venvPy -e $extra } finally { Pop-Location }
} else {
    Push-Location $repo
    try { & $venvPy -m pip install --disable-pip-version-check -e $extra } finally { Pop-Location }
}

if (-not $NoShortcut) {
    $wsh = New-Object -ComObject WScript.Shell
    $icon = Join-Path $PSScriptRoot "assets\freefall.ico"
    $launcher = Join-Path $PSScriptRoot "run_freefall.pyw"
    $targets = @()
    $desktop = [Environment]::GetFolderPath("Desktop")
    if ($desktop) { $targets += (Join-Path $desktop "Freefall.lnk") }
    $startMenu = [Environment]::GetFolderPath("Programs")
    if ($startMenu) { $targets += (Join-Path $startMenu "Freefall.lnk") }
    foreach ($path in $targets) {
        $lnk = $wsh.CreateShortcut($path)
        $lnk.TargetPath = $venvPyw
        $lnk.Arguments = "`"$launcher`""
        $lnk.WorkingDirectory = $repo
        $lnk.IconLocation = $icon
        $lnk.Description = "Freefall - talk, it clicks"
        $lnk.Save()
        Write-Host "Shortcut: $path"
    }
}

Write-Host ""
Write-Host "Done. Start Freefall with the shortcut, or:"
Write-Host "    $venvPyw $PSScriptRoot\run_freefall.pyw"
Write-Host "Then check the setup with:"
Write-Host "    $venvPy -m freefall.cli doctor"
