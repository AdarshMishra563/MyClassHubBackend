# Adds an admin directly in the database: .\add_admin.ps1 someone@example.com [-MustChange]
param([Parameter(Mandatory = $true)][string]$Email, [switch]$MustChange)
Set-Location $PSScriptRoot
$extra = @()
if ($MustChange) { $extra += '--must-change' }
& .\.venv\Scripts\python.exe -m app.add_admin $Email @extra
exit $LASTEXITCODE
