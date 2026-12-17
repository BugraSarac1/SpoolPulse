<#
.SYNOPSIS
  Builds the SpoolPulse Windows installer: dist\SpoolPulse-Setup.exe

.DESCRIPTION
  1. logo.png                 -> build\windows\SpoolPulse.ico          (windows\make_icon.py, Pillow)
  2. windows\spoolpulse.spec  -> dist\SpoolPulse\SpoolPulse.exe        (PyInstaller, one-folder, no console)
  3. windows\installer.iss    -> dist\SpoolPulse-Setup.exe             (Inno Setup 6)

  Needs Python 3.9+ with requirements.txt and windows\requirements-build.txt installed
  (or pass -InstallDeps), and Inno Setup 6 (https://jrsoftware.org/isdl.php, or: winget install JRSoftware.InnoSetup).

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File windows\build-installer.ps1 -InstallDeps

.EXAMPLE
  .\windows\build-installer.ps1 -Version 1.2.0 -Python .venv\Scripts\python.exe
#>
[CmdletBinding()]
param(
    # Version shown in the installer and in Apps & Features. Default: the version in app\main.py.
    [string]$Version = "",
    # Python executable to build with.
    [string]$Python = "python",
    # pip install requirements.txt + windows\requirements-build.txt first.
    [switch]$InstallDeps,
    # Stop after PyInstaller (dist\SpoolPulse\SpoolPulse.exe), without Inno Setup.
    [switch]$SkipInstaller
)

$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $Root

function Invoke-Checked {
    param([string]$File, [string[]]$Arguments)
    Write-Host "> $File $($Arguments -join ' ')" -ForegroundColor Cyan
    & $File @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$File failed (exit code $LASTEXITCODE)" }
}

function Find-Iscc {
    $cmd = Get-Command "iscc.exe" -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $bases = @(${env:ProgramFiles(x86)}, $env:ProgramFiles)
    if ($env:LOCALAPPDATA) { $bases += (Join-Path $env:LOCALAPPDATA "Programs") }
    foreach ($base in $bases) {
        if (-not $base) { continue }
        $candidate = Join-Path $base "Inno Setup 6\ISCC.exe"
        if (Test-Path $candidate) { return $candidate }
    }
    throw "Inno Setup 6 (ISCC.exe) was not found. Install it from https://jrsoftware.org/isdl.php or run: winget install JRSoftware.InnoSetup"
}

# ---------------------------------------------------------------- version
if (-not $Version) {
    $match = Select-String -Path (Join-Path $Root "app\main.py") -Pattern 'version="([^"]+)"' | Select-Object -First 1
    if ($match) { $Version = $match.Matches[0].Groups[1].Value } else { $Version = "0.0.0" }
}
$Version = $Version.Trim().TrimStart("v", "V")
$numeric = [regex]::Match($Version, '^\d+(\.\d+){0,3}').Value
if (-not $numeric) { $numeric = "0" }
$parts = @($numeric.Split("."))
while ($parts.Count -lt 4) { $parts += "0" }
$NumericVersion = $parts -join "."
Write-Host "SpoolPulse $Version (file version $NumericVersion)" -ForegroundColor Green

# ---------------------------------------------------------------- dependencies
if ($InstallDeps) {
    Invoke-Checked $Python @("-m", "pip", "install", "--upgrade", "pip")
    Invoke-Checked $Python @("-m", "pip", "install", "-r", "requirements.txt", "-r", "windows\requirements-build.txt")
}

# ---------------------------------------------------------------- 1. icon
Invoke-Checked $Python @("windows\make_icon.py", "logo.png", "build\windows\SpoolPulse.ico")

# ---------------------------------------------------------------- 2. PyInstaller
$env:SPOOLPULSE_VERSION = $NumericVersion
if (Test-Path "dist\SpoolPulse") { Remove-Item -Recurse -Force "dist\SpoolPulse" }
Invoke-Checked $Python @("-m", "PyInstaller", "--noconfirm", "--clean", "--distpath", "dist",
    "--workpath", "build\pyinstaller", "windows\spoolpulse.spec")
if (-not (Test-Path "dist\SpoolPulse\SpoolPulse.exe")) { throw "PyInstaller did not produce dist\SpoolPulse\SpoolPulse.exe" }
Write-Host "Built dist\SpoolPulse\SpoolPulse.exe" -ForegroundColor Green
if ($SkipInstaller) { return }

# ---------------------------------------------------------------- 3. Inno Setup
$iscc = Find-Iscc
Invoke-Checked $iscc @("/Qp", "/DAppVersion=$Version", "/DAppVersionNumeric=$NumericVersion", "windows\installer.iss")
$setup = Join-Path $Root "dist\SpoolPulse-Setup.exe"
if (-not (Test-Path $setup)) { throw "Inno Setup did not produce $setup" }
$sizeMb = [math]::Round((Get-Item $setup).Length / 1MB, 1)
Write-Host "Done: $setup ($sizeMb MB)" -ForegroundColor Green
