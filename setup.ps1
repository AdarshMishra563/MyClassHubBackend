# Creates .venv and installs everything.
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
if (-not (Test-Path '.venv')) {
    $base = 'C:\Python312\python.exe'
    if (-not (Test-Path $base)) { $base = 'python' }
    & $base -m venv .venv
}
& .\.venv\Scripts\python.exe -m pip install -q --disable-pip-version-check -r requirements-dev.txt
if (-not (Test-Path '.env')) { Write-Host 'Now copy .env.example to .env and fill it in.' }
Write-Host 'Ready. Start with .\run.ps1'
