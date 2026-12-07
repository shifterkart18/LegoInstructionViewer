$ErrorActionPreference = "Stop"
$ViewerRoot = Split-Path -Parent $MyInvocation.MyCommand.Path

$VenvPython = Join-Path $ViewerRoot ".venv\Scripts\python.exe"
$Python = if (Test-Path $VenvPython) { $VenvPython } else { "python" }
Push-Location (Join-Path $ViewerRoot "frontend")
try {
    npm run build
    if ($LASTEXITCODE -ne 0) {
        throw "Frontend build failed with exit code $LASTEXITCODE."
    }
}
finally {
    Pop-Location
}

Push-Location $ViewerRoot
try {
    & $Python -m PyInstaller --noconfirm --clean LegoInstructionsViewer.spec
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller failed with exit code $LASTEXITCODE."
    }
}
finally {
    Pop-Location
}

Write-Output "Portable build: $ViewerRoot\dist\LegoInstructionsViewer"
