from __future__ import annotations

import hashlib
import os
from pathlib import Path

from fastapi import HTTPException


def confined_path(archive_root: Path, relative_path: str) -> Path:
    root = archive_root.resolve(strict=True)
    candidate = (root / Path(relative_path)).resolve(strict=True)
    try:
        candidate.relative_to(root)
    except ValueError as error:
        raise HTTPException(status_code=403, detail="Content path escaped archive root.") from error
    if not candidate.is_file():
        raise HTTPException(status_code=404, detail="Content file is unavailable.")
    return candidate


def thumbnail_key(
    relative_path: str,
    size_bytes: int,
    mtime_ns: int,
    width: int,
    height: int,
) -> str:
    material = (
        f"v1\0{relative_path}\0{size_bytes}\0{mtime_ns}\0{width}\0{height}\0webp"
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def atomic_replace(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    os.replace(source, destination)
