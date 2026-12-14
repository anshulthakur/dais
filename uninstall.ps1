param(
    [string]$VenvDir = "",
    [switch]$KeepConfig
)

$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$VenvCandidates = if ([string]::IsNullOrWhiteSpace($VenvDir)) {
    @(
        (Join-Path $ScriptDir "venv"),
        (Join-Path $ScriptDir "dais_env")
    )
} else {
    @($VenvDir)
}

Write-Host "=== DAIS Windows Uninstaller ==="

# 1. Stop running DAIS processes so virtual environment files are not locked
Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
    $_.CommandLine -and (
        $_.CommandLine -match [regex]::Escape($ScriptDir) -or
        $_.Name -match "^dais(-gui|-cli)?\.exe$"
    ) -and $_.ProcessId -ne $PID
} | ForEach-Object {
    Write-Host "Stopping running DAIS process (PID $($_.ProcessId))..."
    Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
}

# 2. Remove Windows autostart registry entry
$RunKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"
if (Test-Path $RunKey) {
    $existing = Get-ItemProperty -Path $RunKey -Name "DAIS" -ErrorAction SilentlyContinue
    if ($null -ne $existing) {
        Remove-ItemProperty -Path $RunKey -Name "DAIS" -Force
        Write-Host "Removed autostart registry entry."
    }
}

# 3. Uninstall package and remove virtual environment(s)
foreach ($Candidate in $VenvCandidates) {
    if (Test-Path $Candidate) {
        $VenvPip = Join-Path $Candidate "Scripts\pip.exe"
        if (Test-Path $VenvPip) {
            Write-Host "Uninstalling dais package from $Candidate..."
            & $VenvPip uninstall -y dais 2>$null | Out-Null
        }
        Write-Host "Removing virtual environment at $Candidate..."
        Remove-Item -Path $Candidate -Recurse -Force
    }
}

# 4. Clean up build/cache artifacts in repository
foreach ($Artifact in @("dais.egg-info", "build", "dist", "__pycache__", ".pytest_cache")) {
    $Target = Join-Path $ScriptDir $Artifact
    if (Test-Path $Target) {
        Remove-Item -Path $Target -Recurse -Force
        Write-Host "Removed $Target"
    }
}
Get-ChildItem -Path $ScriptDir -Directory -Filter "__pycache__" -Recurse -ErrorAction SilentlyContinue | ForEach-Object {
    Remove-Item -Path $_.FullName -Recurse -Force
}

# 5. Remove per-user config and logs unless -KeepConfig is specified
if (-not $KeepConfig) {
    $AppDataBase = if ($env:APPDATA) { $env:APPDATA } else { Join-Path $HOME "AppData\Roaming" }
    $ConfigDir = Join-Path $AppDataBase "dais"
    if (Test-Path $ConfigDir) {
        Remove-Item -Path $ConfigDir -Recurse -Force
        Write-Host "Removed config and logs at $ConfigDir"
    }
    if ($env:DAIS_CONFIG -and (Test-Path $env:DAIS_CONFIG)) {
        Remove-Item -Path $env:DAIS_CONFIG -Force
        Write-Host "Removed custom config at $env:DAIS_CONFIG"
    }
} else {
    Write-Host "Keeping configuration files (-KeepConfig specified)."
}

Write-Host ""
Write-Host "=== Uninstall Complete ==="
