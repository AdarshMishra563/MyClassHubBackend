# Runs the tests in their own database schema (mch_test), which is dropped afterwards.
Set-Location $PSScriptRoot
& .\.venv\Scripts\python.exe -m pytest -q @args
exit $LASTEXITCODE
