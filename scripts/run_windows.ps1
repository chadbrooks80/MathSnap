# Start MathSnap on Windows. Open the printed URL yourself; MathSnap never opens a browser.
#   scripts\run_windows.ps1          production   http://127.0.0.1:54827
#   scripts\run_windows.ps1 -Dev     development  http://localhost:3000
# Any extra arguments go to main.py, e.g.  scripts\run_windows.ps1 -Dev --verbose
param([switch]$Dev, [Parameter(ValueFromRemainingArguments = $true)] $Rest)
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)
$python = '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) {
    Write-Host 'No .venv yet. Run scripts\setup_windows.ps1 first.'
    exit 1
}
$mainArgs = @('main.py')
if ($Dev) { $mainArgs += '--dev' }
if ($Rest) { $mainArgs += $Rest }
& $python @mainArgs
exit $LASTEXITCODE
