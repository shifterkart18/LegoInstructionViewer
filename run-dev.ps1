$ErrorActionPreference = "Stop"
$ViewerRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$VenvPython = Join-Path $ViewerRoot ".venv\Scripts\python.exe"
$Python = if (Test-Path $VenvPython) { $VenvPython } else { "python" }
$env:PYTHONPATH = Join-Path $ViewerRoot "backend"
& $Python -m lego_viewer
