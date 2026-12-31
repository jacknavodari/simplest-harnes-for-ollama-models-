# OHP global installer for Windows.
#   irm https://raw.githubusercontent.com/jacknavodari/simplest-harnes-for-ollama-models-/main/install.ps1 | iex
# Installs to %LOCALAPPDATA%\Programs\OHP and adds it to your user PATH,
# so you can run `ohp` (CLI) or `ohp --web` from any folder.
# Re-running it updates OHP to the latest main. Uninstall: delete the
# folder and remove it from PATH.
$ErrorActionPreference = "Stop"
$InstallDir = Join-Path $env:LOCALAPPDATA "Programs\OHP"
$ZipUrl = "https://codeload.github.com/jacknavodari/simplest-harnes-for-ollama-models-/zip/refs/heads/main"

if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    Write-Host "[ERROR] Python not found in PATH. Install from https://www.python.org/downloads/ (tick 'Add Python to PATH'), then re-run." -ForegroundColor Red
    return
}
if (-not (Get-Command ollama -ErrorAction SilentlyContinue)) {
    Write-Host "[!] Ollama not found - install from https://ollama.com/download/windows" -ForegroundColor Yellow
}

$Tmp = Join-Path $env:TEMP ("ohp-install-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $Tmp | Out-Null
try {
    # If run from an extracted OHP folder, install those files (offline);
    # otherwise download the latest main from GitHub.
    $LocalAgent = Join-Path (Get-Location) "agent.py"
    if ((Test-Path $LocalAgent) -and $PSScriptRoot) {
        Write-Host "Installing OHP from local folder..."
        $Source = Get-Location
    } else {
        Write-Host "Downloading OHP from GitHub..."
        $Zip = Join-Path $Tmp "ohp.zip"
        Invoke-WebRequest -Uri $ZipUrl -OutFile $Zip
        Expand-Archive -Path $Zip -DestinationPath $Tmp -Force
        $Source = Get-ChildItem -Path $Tmp -Directory | Select-Object -First 1 -ExpandProperty FullName
    }
    New-Item -ItemType Directory -Path $InstallDir -Force | Out-Null
    Copy-Item -Path (Join-Path $Source "*") -Destination $InstallDir -Recurse -Force `
        -Exclude @("session.json", "memory.json", "agent.log.jsonl", "__pycache__")
} finally {
    Remove-Item -Path $Tmp -Recurse -Force -ErrorAction SilentlyContinue
}

# Global launcher: keeps your current folder as the working folder.
@"
@echo off
python "%~dp0agent.py" %*
"@ | Set-Content -Path (Join-Path $InstallDir "ohp.cmd") -Encoding ASCII

# Add install dir to the user PATH (once).
$UserPath = [Environment]::GetEnvironmentVariable("Path", "User")
if (($UserPath -split ";") -notcontains $InstallDir) {
    [Environment]::SetEnvironmentVariable("Path", ($UserPath.TrimEnd(";") + ";" + $InstallDir), "User")
    Write-Host "Added $InstallDir to your PATH."
}
$env:Path = $env:Path + ";" + $InstallDir

Write-Host ""
Write-Host "OHP installed. Open a NEW terminal in any folder and run:" -ForegroundColor Green
Write-Host "  ohp          (CLI)"
Write-Host "  ohp --web    (web UI, opens your browser)"
Write-Host "  ohp-gui.bat  (native GUI window, no console)"
Write-Host "Each folder keeps its own conversation in .ohp\ - add an AGENT.md to a folder for project instructions."
