$ErrorActionPreference = "Stop"
$ViewerRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$env:PYTHONPATH = Join-Path $ViewerRoot "backend"
python -m lego_viewer
