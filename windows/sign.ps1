<#
.SYNOPSIS
    Authenticode-sign Freefall.exe and the Freefall MSI (self-signed certificate by default).

.DESCRIPTION
    Signs every file with signtool.exe (Windows SDK) using SHA-256 and an RFC 3161
    timestamp. Certificate selection, in order:

      -PfxPath      use a .pfx file (with optional -PfxPassword); use this for a real
                    certificate that users outside this machine will trust
      -Thumbprint   use a code signing certificate already present in Cert:\CurrentUser\My
                    or Cert:\LocalMachine\My
      (default)     reuse the current user's code signing certificate with the -Subject
                    subject (default CN=Freefall Local Build, Cert:\CurrentUser\My);
                    create a new self-signed code signing certificate if there is none.

    The script is idempotent: re-running reuses the same certificate and re-signs the
    files (an existing signature is replaced, not appended).

    Timestamps: /tr <TimestampUrl> /td sha256 is tried first, then the legacy /t form,
    and finally the files are signed without a timestamp if the server is unreachable
    (a warning is printed). Network checks and signtool runs are bounded by timeouts
    so a dead timestamp server cannot hang the script.

    Verification: Get-AuthenticodeSignature status and "signtool verify /pa /v" are
    printed for every file. A self-signed certificate is NOT trusted by Windows on
    other machines, so verify reports "root certificate is not trusted" (and
    Get-AuthenticodeSignature reports UnknownError) unless the certificate was
    imported into Cert:\CurrentUser\Root interactively; the script treats that as
    expected for the self-signed case and only fails on real signing/verify errors.

.PARAMETER Files
    Files to sign. Default: windows\dist\Freefall\Freefall.exe and
    windows\dist\Freefall-Windows-x64.msi; missing files are skipped with a warning.

.PARAMETER PfxPath
    PFX/P12 file containing a code signing certificate and its private key.

.PARAMETER PfxPassword
    Password of the PFX (plain text; use only in local build automation).

.PARAMETER Thumbprint
    SHA-1 thumbprint of an installed code signing certificate.

.PARAMETER Subject
    Subject of the self-signed certificate. Default: CN=Freefall Local Build.

.PARAMETER Signtool
    signtool.exe to use. Default: newest Windows Kits 10 x64 signtool.exe, then PATH.

.PARAMETER TimestampUrl
    Timestamp server URL. Default: http://timestamp.digicert.com.

.PARAMETER NoTimestamp
    Sign without a timestamp.

.PARAMETER NoVerify
    Skip the verification step.

.PARAMETER NoZipPackage
    Skip repackaging windows\dist\Freefall-Windows-x64.zip after signing. By default,
    when the zip exists it is rebuilt so that it contains the signed Freefall.exe.

.EXAMPLE
    pwsh -File windows\sign.ps1
.EXAMPLE
    pwsh -File windows\sign.ps1 -Files windows\dist\Freefall-Windows-x64.msi -PfxPath .\freefall.pfx -PfxPassword secret
.EXAMPLE
    pwsh -File windows\sign.ps1 -Thumbprint ABCDEF0123456789ABCDEF0123456789ABCDEF01
#>
[CmdletBinding()]
param(
    [string[]]$Files = @(),
    [string]$PfxPath = "",
    [string]$PfxPassword = "",
    [string]$Thumbprint = "",
    [string]$Subject = "CN=Freefall Local Build",
    [string]$Signtool = "",
    [string]$TimestampUrl = "http://timestamp.digicert.com",
    [switch]$NoTimestamp,
    [switch]$NoVerify,
    [switch]$NoZipPackage
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$windowsDir = $PSScriptRoot
$distDir = Join-Path $windowsDir "dist"

function Resolve-Signtool {
    param([string]$Hint)
    if ($Hint) {
        if (Test-Path -LiteralPath $Hint) { return (Resolve-Path -LiteralPath $Hint).Path }
        $cmd = Get-Command $Hint -ErrorAction SilentlyContinue
        if ($cmd) { return $cmd.Source }
        throw "signtool not found: $Hint"
    }
    $bases = @()
    if (${env:ProgramFiles(x86)}) { $bases += (Join-Path ${env:ProgramFiles(x86)} "Windows Kits\10\bin") }
    if ($env:ProgramFiles) { $bases += (Join-Path $env:ProgramFiles "Windows Kits\10\bin") }
    foreach ($base in $bases) {
        if (-not (Test-Path -LiteralPath $base)) { continue }
        $candidates = @(Get-ChildItem -LiteralPath $base -Directory -ErrorAction SilentlyContinue |
            Sort-Object Name -Descending |
            ForEach-Object { Join-Path $_.FullName "x64\signtool.exe" } |
            Where-Object { Test-Path -LiteralPath $_ })
        if ($candidates.Count -gt 0) { return $candidates[0] }
    }
    $cmd = Get-Command signtool.exe -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    throw "signtool.exe not found. Install the Windows SDK or pass -Signtool <path>."
}

function ConvertTo-ArgString {
    param([string[]]$Arguments)
    $parts = @()
    foreach ($arg in $Arguments) {
        if ($arg -match '[\s"]') {
            $parts += ('"' + ($arg -replace '"', '\"') + '"')
        } else {
            $parts += $arg
        }
    }
    return ($parts -join " ")
}

function Invoke-Signtool {
    param(
        [string]$Exe,
        [string[]]$Arguments,
        [int]$TimeoutSeconds = 120
    )
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $Exe
    $psi.Arguments = ConvertTo-ArgString -Arguments $Arguments
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $proc = [System.Diagnostics.Process]::Start($psi)
    $outTask = $proc.StandardOutput.ReadToEndAsync()
    $errTask = $proc.StandardError.ReadToEndAsync()
    $timedOut = -not $proc.WaitForExit($TimeoutSeconds * 1000)
    if ($timedOut) {
        try { $proc.Kill() } catch { }
    } else {
        $proc.WaitForExit()
    }
    $out = ""
    $err = ""
    try { $out = $outTask.GetAwaiter().GetResult() } catch { }
    try { $err = $errTask.GetAwaiter().GetResult() } catch { }
    $code = -1
    if (-not $timedOut) { $code = $proc.ExitCode }
    return [pscustomobject]@{
        TimedOut = $timedOut
        ExitCode = $code
        Output = (($out + "`n" + $err).Trim())
    }
}

function Test-TcpReachable {
    param([string]$Url, [int]$TimeoutMs = 4000)
    try {
        $uri = [Uri]$Url
        $port = $uri.Port
        if ($port -le 0) { $port = 80 }
        $client = New-Object System.Net.Sockets.TcpClient
        try {
            $iar = $client.BeginConnect($uri.Host, $port, $null, $null)
            $ok = $iar.AsyncWaitHandle.WaitOne($TimeoutMs, $false)
            if ($ok -and $client.Connected) {
                $client.EndConnect($iar)
                return $true
            }
            return $false
        } finally {
            $client.Close()
        }
    } catch {
        return $false
    }
}

# --- certificate ---------------------------------------------------------
$usePfx = $false
$useStore = $false
$storeMachine = $false
$selfSigned = $false
$signCert = $null

if ($PfxPath) {
    if (-not (Test-Path -LiteralPath $PfxPath)) { throw "PFX not found: $PfxPath" }
    $PfxPath = (Resolve-Path -LiteralPath $PfxPath).Path
    $usePfx = $true
    Write-Host "Certificate: PFX $PfxPath"
} elseif ($Thumbprint) {
    $tp = ($Thumbprint -replace '[^0-9A-Fa-f]', '').ToUpperInvariant()
    $found = @(Get-ChildItem -Path Cert:\CurrentUser\My -CodeSigningCert -ErrorAction SilentlyContinue |
        Where-Object { $_.Thumbprint -eq $tp } | Select-Object -First 1)
    if ($found.Count -gt 0) {
        $signCert = $found[0]
        $useStore = $true
    } else {
        $found = @(Get-ChildItem -Path Cert:\LocalMachine\My -CodeSigningCert -ErrorAction SilentlyContinue |
            Where-Object { $_.Thumbprint -eq $tp } | Select-Object -First 1)
        if ($found.Count -gt 0) {
            $signCert = $found[0]
            $useStore = $true
            $storeMachine = $true
        }
    }
    if (-not $signCert) { throw "No code signing certificate with thumbprint $tp in CurrentUser\My or LocalMachine\My." }
    if (-not $signCert.HasPrivateKey) { throw "Certificate $tp has no private key in this store." }
    Write-Host "Certificate: $($signCert.Subject) [$($signCert.Thumbprint)] ($(if ($storeMachine) { 'LocalMachine\My' } else { 'CurrentUser\My' }))"
} else {
    $certs = @(Get-ChildItem -Path Cert:\CurrentUser\My -CodeSigningCert -ErrorAction SilentlyContinue |
        Where-Object { $_.Subject -eq $Subject -and $_.HasPrivateKey -and $_.NotAfter -gt (Get-Date) } |
        Sort-Object NotAfter -Descending)
    if ($certs.Count -gt 0) {
        $signCert = $certs[0]
        Write-Host "Certificate: reusing $($signCert.Subject) [$($signCert.Thumbprint)], expires $($signCert.NotAfter.ToString('yyyy-MM-dd'))"
    } else {
        Write-Host "Certificate: creating self-signed code signing certificate '$Subject' in Cert:\CurrentUser\My ..."
        $signCert = New-SelfSignedCertificate -Type CodeSigningCert -Subject $Subject `
            -CertStoreLocation "Cert:\CurrentUser\My" -KeyUsage DigitalSignature `
            -KeyLength 2048 -HashAlgorithm SHA256 -KeyExportPolicy Exportable `
            -NotAfter (Get-Date).AddYears(3)
        Write-Host "Certificate: created $($signCert.Subject) [$($signCert.Thumbprint)], expires $($signCert.NotAfter.ToString('yyyy-MM-dd'))"
    }
    $useStore = $true
    $selfSigned = $true
}

$signtoolExe = Resolve-Signtool -Hint $Signtool
Write-Host "signtool   : $signtoolExe"

# --- targets -------------------------------------------------------------
if (-not $Files -or $Files.Count -eq 0) {
    $Files = @(
        (Join-Path $distDir "Freefall\Freefall.exe"),
        (Join-Path $distDir "Freefall-Windows-x64.msi")
    )
}
$targets = @()
foreach ($f in $Files) {
    if (Test-Path -LiteralPath $f -PathType Leaf) {
        $targets += (Resolve-Path -LiteralPath $f).Path
    } else {
        Write-Warning "Skipping missing file: $f"
    }
}
if ($targets.Count -eq 0) {
    throw "Nothing to sign. Build the exe and the MSI first (windows\build.ps1, windows\build_msi.ps1)."
}

# --- timestamp availability ----------------------------------------------
$timestampMode = "none"
if (-not $NoTimestamp) {
    if (Test-TcpReachable -Url $TimestampUrl) {
        $timestampMode = "rfc3161"
    } else {
        Write-Warning "Timestamp server $TimestampUrl is not reachable - signing without a timestamp."
    }
}

function Get-SignArguments {
    param([string]$File, [string]$Mode)
    $a = @("sign", "/fd", "sha256", "/v")
    if ($usePfx) {
        $a += @("/f", $PfxPath)
        if ($PfxPassword) { $a += @("/p", $PfxPassword) }
    } else {
        $a += @("/sha1", $signCert.Thumbprint)
        if ($storeMachine) { $a += "/sm" }
    }
    if ($Mode -eq "rfc3161") {
        $a += @("/tr", $TimestampUrl, "/td", "sha256")
    } elseif ($Mode -eq "legacy") {
        $a += @("/t", $TimestampUrl)
    }
    $a += $File
    return $a
}

# --- sign + verify -------------------------------------------------------
$failures = @()
foreach ($file in $targets) {
    Write-Host ""
    Write-Host "Signing: $file"
    $mode = $timestampMode
    $res = Invoke-Signtool -Exe $signtoolExe -Arguments (Get-SignArguments -File $file -Mode $mode) -TimeoutSeconds 150
    if ($res.ExitCode -ne 0 -and $mode -eq "rfc3161") {
        Write-Warning "RFC 3161 timestamp failed (exit $($res.ExitCode)); retrying with legacy /t timestamp."
        $mode = "legacy"
        $res = Invoke-Signtool -Exe $signtoolExe -Arguments (Get-SignArguments -File $file -Mode $mode) -TimeoutSeconds 150
    }
    if ($res.ExitCode -ne 0 -and $mode -ne "none") {
        Write-Warning "Timestamped signing failed (exit $($res.ExitCode)); signing without a timestamp."
        $mode = "none"
        $res = Invoke-Signtool -Exe $signtoolExe -Arguments (Get-SignArguments -File $file -Mode $mode) -TimeoutSeconds 150
    }
    foreach ($line in ($res.Output -split "`r?`n")) {
        if ($line -match 'Successfully signed|Number of files|Number of warnings|Number of errors|SignTool Error|Error:|Warning:') {
            Write-Host "  $line"
        }
    }
    if ($res.TimedOut) {
        $failures += "$file (signtool timed out)"
        Write-Host "  FAILED: signtool timed out"
        continue
    }
    if ($res.ExitCode -ne 0) {
        $failures += "$file (sign exit $($res.ExitCode))"
        Write-Host "  FAILED: signtool sign exit $($res.ExitCode)"
        if ($res.Output) { Write-Host $res.Output }
        continue
    }
    Write-Host "  timestamp: $mode"

    if ($NoVerify) { continue }
    $sig = Get-AuthenticodeSignature -LiteralPath $file
    $signer = "(none)"
    if ($sig.SignerCertificate) { $signer = $sig.SignerCertificate.Subject }
    Write-Host "  Get-AuthenticodeSignature: Status=$($sig.Status) Signer=$signer"
    if ($sig.StatusMessage) { Write-Host "  StatusMessage: $($sig.StatusMessage)" }
    if ($sig.TimeStamperCertificate) {
        Write-Host "  Timestamp: $($sig.TimeStamperCertificate.Subject)"
    } else {
        Write-Host "  Timestamp: (none)"
    }
    $ver = Invoke-Signtool -Exe $signtoolExe -Arguments @("verify", "/pa", "/v", $file) -TimeoutSeconds 120
    foreach ($line in ($ver.Output -split "`r?`n")) {
        if ($line -match 'Successfully Verified|Number of files|Number of warnings|Number of errors|SignTool Error|not trusted|not timestamped|Signing Certificate Chain|Issued to|SHA1 hash|File is timestamped') {
            Write-Host "  $line"
        }
    }
    $certIsSelfSigned = $false
    if ($sig.SignerCertificate) {
        $certIsSelfSigned = ($sig.SignerCertificate.Subject -eq $sig.SignerCertificate.Issuer)
    }
    if ($ver.ExitCode -eq 0) {
        Write-Host "  Verify: OK (signtool verify /pa exit 0)"
    } elseif ($certIsSelfSigned -and "$($sig.Status)" -eq "UnknownError") {
        Write-Host "  Verify: self-signed certificate is not trusted here (expected); the signature was applied (StatusMessage above is the untrusted-root chain, not a hash mismatch)."
    } else {
        Write-Host "  Verify: FAILED (signtool verify exit $($ver.ExitCode); Get-AuthenticodeSignature status $($sig.Status))"
        $failures += "$file (verify failed)"
    }
}

Write-Host ""
if ($failures.Count -gt 0) {
    throw ("Signing/verification failed: " + ($failures -join "; "))
}

if (-not $NoZipPackage) {
    $zipPath = Join-Path $distDir "Freefall-Windows-x64.zip"
    if (Test-Path -LiteralPath $zipPath -PathType Leaf) {
        & (Join-Path $windowsDir "package.ps1") -DistDir (Join-Path $distDir "Freefall") -OutputZip $zipPath
        Write-Host "Repackaged: $zipPath (signed Freefall.exe included)."
    }
}

if ($usePfx) {
    Write-Host "Done: signed $($targets.Count) file(s) with PFX $PfxPath."
} else {
    Write-Host "Done: signed $($targets.Count) file(s) with $($signCert.Subject) [$($signCert.Thumbprint)]."
}
if ($selfSigned) {
    Write-Host "Note: this is a self-signed certificate. Other machines will not trust these signatures until its"
    Write-Host "      public certificate is imported into their Trusted Root store, or you sign with a real certificate."
    Write-Host "      To remove the local test certificate:"
    Write-Host "        Get-ChildItem Cert:\CurrentUser\My, Cert:\CurrentUser\Root | Where-Object Subject -eq '$Subject' | Remove-Item"
}
exit 0
