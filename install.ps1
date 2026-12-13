param(
    [switch]$Dev,
    [string]$VenvDir = ""
)

$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
if ([string]::IsNullOrWhiteSpace($VenvDir)) {
    $VenvDir = Join-Path $ScriptDir "venv"
}

$InstallTarget = if ($Dev) { ".[dev]" } else { "." }

Write-Host "=== DAIS Windows Installer ==="

$PythonCmd = $null
if (Get-Command py -ErrorAction SilentlyContinue) {
    $PythonCmd = @("py", "-3")
} elseif (Get-Command python -ErrorAction SilentlyContinue) {
    $PythonCmd = @("python")
} else {
    throw "Python 3.10+ is required. Install Python from https://www.python.org/downloads/."
}

$VersionCheck = @"
import sys
if sys.version_info < (3, 10):
    raise SystemExit(f"Python 3.10+ is required (found {sys.version.split()[0]}).")
"@

if ($PythonCmd.Length -eq 2) {
    & $PythonCmd[0] $PythonCmd[1] -c $VersionCheck
} else {
    & $PythonCmd[0] -c $VersionCheck
}
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

if (-not (Test-Path $VenvDir)) {
    Write-Host "Creating virtual environment at $VenvDir..."
    if ($PythonCmd.Length -eq 2) {
        & $PythonCmd[0] $PythonCmd[1] -m venv $VenvDir
    } else {
        & $PythonCmd[0] -m venv $VenvDir
    }
    if ($LASTEXITCODE -ne 0) {
        exit $LASTEXITCODE
    }
}

$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
$VenvPip = Join-Path $VenvDir "Scripts\pip.exe"

Write-Host "Installing DAIS Python dependencies..."
& $VenvPython -m pip install --upgrade pip
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

& $VenvPip install -e $InstallTarget
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$ConfigPath = & $VenvPython -c "import dais_config; print(dais_config.ensure_config_file())"
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host ""
Write-Host "=== Installation Complete ==="
Write-Host "Config file:   $ConfigPath"
Write-Host "Activate venv: `"$VenvDir\Scripts\Activate.ps1`""
Write-Host "Run CLI:       dais"
Write-Host "Run GUI:       dais-gui"
