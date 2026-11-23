# One-time setup on Windows: Python 3.12 venv + dependencies. Safe to re-run.
#   powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)

function Find-Uv {
    $cmd = Get-Command uv -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    foreach ($p in @("$env:USERPROFILE\.local\bin\uv.exe", "$env:USERPROFILE\.cargo\bin\uv.exe")) {
        if (Test-Path $p) { return $p }
    }
    # pip --user installs into %APPDATA%\Python\PythonXY\Scripts
    $found = Get-ChildItem "$env:APPDATA\Python\*\Scripts\uv.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($found) { return $found.FullName }
    return $null
}

$uv = Find-Uv
if (-not $uv) {
    $py = Get-Command py -ErrorAction SilentlyContinue
    if (-not $py) { $py = Get-Command python -ErrorAction SilentlyContinue }
    if (-not $py) {
        Write-Host "No Python found. Install Python from https://www.python.org/downloads/ (any 3.x), then re-run this script."
        exit 1
    }
    Write-Host "Installing uv (Python installer) into your user account..."
    & $py.Source -m pip install --user --quiet uv
    $uv = Find-Uv
    if (-not $uv) { Write-Host "uv was installed but could not be found."; exit 1 }
}
Write-Host "Using uv: $uv"

& $uv python install 3.12
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
if (-not (Test-Path .venv\Scripts\python.exe)) {
    & $uv venv --python 3.12 .venv
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}
& $uv pip install --python .venv\Scripts\python.exe -r requirements.txt
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host ""
Write-Host "Checking the region-selection overlay (tkinter)..."
& .venv\Scripts\python.exe -c "import tkinter, PIL.ImageTk; print('tkinter', tkinter.TkVersion, 'OK')"

Write-Host ""
Write-Host "Checking Claude Code CLI..."
$claude = & .venv\Scripts\python.exe -c "from app.claudeClient import resolve_executable; print(resolve_executable('claude') or '')"
if ($claude) {
    Write-Host "Found: $claude"
    & $claude --version
    & $claude auth status | Select-String '"loggedIn"'
} else {
    Write-Host "Claude Code CLI not found. Install it from https://code.claude.com and run 'claude' once to sign in."
}
Write-Host ""
Write-Host "Setup done. Start MathSnap with:  scripts\run_windows.ps1   (add -Dev for development mode)"
