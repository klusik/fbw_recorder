# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: .github/scripts/install-inno.ps1
# Module Type: Windows build provisioning
# Purpose: Install the pinned Inno Setup compiler on the ephemeral runner.
# Responsibilities: Verify the upstream installer digest and export ISCC.
# Author: Rudolf Klusal
# License: GPL-3.0-only

$ErrorActionPreference = 'Stop'
$uri = 'https://github.com/jrsoftware/issrc/releases/download/is-7_1_1/innosetup-7.1.1-x64.exe'
$sha256 = '8a5a6711c3766a6e5fb74f280ba0e3551e719ce94538d901fdbd1f8f9920b3f0'
$setup = Join-Path $env:RUNNER_TEMP 'inno-setup-7.1.1-x64.exe'
$destination = Join-Path $env:RUNNER_TEMP 'InnoSetup'
# Type: int. Units: seconds. Scope: compiler download. Consumers: Invoke-WebRequest.
# Rationale: separate a stalled download from a build failure.
$downloadTimeout = 90
Invoke-WebRequest -Uri $uri -OutFile $setup -TimeoutSec $downloadTimeout
if ((Get-FileHash -LiteralPath $setup).Hash.ToLowerInvariant() -ne $sha256) {
    throw 'The Inno Setup installer digest differs from the upstream release.'
}
$install = Start-Process -FilePath $setup -ArgumentList @(
    '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', "/DIR=$destination"
) -PassThru -Wait
if ($install.ExitCode -ne 0) { throw "Inno Setup returned $($install.ExitCode)." }
$compiler = Join-Path $destination 'ISCC.exe'
if (!(Test-Path -LiteralPath $compiler -PathType Leaf)) { throw 'ISCC is missing.' }
"ISCC=$compiler" | Out-File -LiteralPath $env:GITHUB_ENV -Append -Encoding UTF8
