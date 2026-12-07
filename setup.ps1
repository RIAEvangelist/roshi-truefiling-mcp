$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Write-Host "Setting up Roshi's TrueFiling MCP..." -ForegroundColor Cyan
if (-not (Test-Path (Join-Path $Root ".venv"))) {
    python -m venv (Join-Path $Root ".venv")
}
$Py = Join-Path $Root ".venv\Scripts\python.exe"
& $Py -m pip install --upgrade pip
& $Py -m pip install -e $Root
Write-Host "Registering & self-healing https://roshi.truefiling.local/ with Roshi Server Manager..." -ForegroundColor Cyan
& $Py -m truefiling_mcp.cli heal-host --elevate
Write-Host "Roshi's TrueFiling MCP installed! Checking TrueFiling account setup..." -ForegroundColor Green
& $Py -m truefiling_mcp.cli ensure-setup
Write-Host "Ready! Run: .\truefiling-tool.ps1 doctor" -ForegroundColor Green
