from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules


viewer_root = Path(SPECPATH)
backend_root = viewer_root / "backend"
frontend_dist = viewer_root / "frontend_dist"

hidden_imports = (
    collect_submodules("uvicorn")
    + collect_submodules("PIL")
    + collect_submodules("pypdf")
    + collect_submodules("webview")
)

analysis = Analysis(
    [str(viewer_root / "viewer_main.py")],
    pathex=[str(backend_root)],
    binaries=[],
    datas=[(str(frontend_dist), "frontend_dist")],
    hiddenimports=hidden_imports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=1,
)

pyz = PYZ(analysis.pure)

exe = EXE(
    pyz,
    analysis.scripts,
    [],
    exclude_binaries=True,
    name="LegoInstructionsViewer",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
)

collect = COLLECT(
    exe,
    analysis.binaries,
    analysis.datas,
    strip=False,
    upx=False,
    name="LegoInstructionsViewer",
)
