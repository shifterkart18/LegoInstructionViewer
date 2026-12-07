from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class AppPaths:
    viewer_root: Path
    archive_root: Path
    data_dir: Path
    cache_dir: Path
    backups_dir: Path
    static_dir: Path

    @property
    def media_dir(self) -> Path:
        return self.viewer_root / "media"

    @classmethod
    def discover(cls) -> "AppPaths":
        if getattr(sys, "frozen", False):
            executable_dir = Path(sys.executable).resolve().parent
            viewer_root = next(
                (
                    candidate
                    for candidate in (executable_dir, *executable_dir.parents)
                    if candidate.name.casefold() == "_viewer"
                ),
                executable_dir,
            )
            bundle_root = Path(getattr(sys, "_MEIPASS", viewer_root)).resolve()
        else:
            viewer_root = Path(__file__).resolve().parents[2]
            bundle_root = viewer_root

        paths = cls(
            viewer_root=viewer_root,
            archive_root=viewer_root.parent,
            data_dir=viewer_root / "data",
            cache_dir=viewer_root / "cache",
            backups_dir=viewer_root / "backups",
            static_dir=bundle_root / "frontend_dist",
        )
        paths.ensure_writable_dirs()
        return paths

    def ensure_writable_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        (self.cache_dir / "thumbnails").mkdir(parents=True, exist_ok=True)
        (self.cache_dir / "metadata-images").mkdir(parents=True, exist_ok=True)
        self.media_dir.mkdir(parents=True, exist_ok=True)
        self.backups_dir.mkdir(parents=True, exist_ok=True)
