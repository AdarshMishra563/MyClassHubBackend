# Starts the API. -Lan also lets phones on the same Wi-Fi reach it.
param([switch]$Lan, [int]$Port = 8000)
Set-Location $PSScriptRoot
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) { & "$PSScriptRoot\setup.ps1" }
$address = '127.0.0.1'
if ($Lan) { $address = '0.0.0.0' }
Write-Host "API:   http://127.0.0.1:$Port/v1   Docs: http://127.0.0.1:$Port/docs"
if ($Lan) {
    Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.IPAddress -notmatch '^(127|169\.254)\.' } |
        ForEach-Object { Write-Host "Phone: http://$($_.IPAddress):$Port/v1" }
}
Write-Host 'Admin: ADMIN_USERNAME / ADMIN_PASSWORD in .env (or ADMIN_LOGIN.txt when no password is set)'
& $python -m uvicorn app.main:app --host $address --port $Port --no-server-header
