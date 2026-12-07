from __future__ import annotations

import hashlib
import math
import os
import shutil
import sqlite3
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from PIL import Image, ImageFilter, ImageStat


class MediaCatalog:
    def __init__(self, database_path: Path, media_root: Path) -> None:
        self.database_path = database_path
        self.media_root = media_root
        self._initialize()

    def _initialize(self) -> None:
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self.media_root.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.database_path, timeout=30) as connection:
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA busy_timeout=30000")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS blobs (
                    sha256 TEXT PRIMARY KEY,
                    rel_path TEXT NOT NULL UNIQUE,
                    size_bytes INTEGER NOT NULL,
                    width INTEGER NOT NULL,
                    height INTEGER NOT NULL,
                    frames INTEGER NOT NULL,
                    mime_type TEXT NOT NULL,
                    transform_recipe TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS assets (
                    id INTEGER PRIMARY KEY,
                    set_number TEXT NOT NULL,
                    blob_sha256 TEXT NOT NULL REFERENCES blobs(sha256),
                    role TEXT NOT NULL,
                    label TEXT NOT NULL,
                    source_kind TEXT NOT NULL,
                    source_locator TEXT NOT NULL,
                    source_sha256 TEXT,
                    priority INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(set_number, source_locator)
                );
                CREATE INDEX IF NOT EXISTS assets_set_priority
                    ON assets(set_number, priority DESC, id);
                CREATE INDEX IF NOT EXISTS assets_blob
                    ON assets(blob_sha256);
                CREATE TABLE IF NOT EXISTS unresolved_images (
                    set_number TEXT PRIMARY KEY,
                    reason TEXT NOT NULL,
                    checked_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS document_blobs (
                    sha256 TEXT PRIMARY KEY,
                    rel_path TEXT NOT NULL UNIQUE,
                    size_bytes INTEGER NOT NULL,
                    mime_type TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS source_documents (
                    id INTEGER PRIMARY KEY,
                    set_number TEXT NOT NULL,
                    blob_sha256 TEXT NOT NULL
                        REFERENCES document_blobs(sha256),
                    label TEXT NOT NULL,
                    source_locator TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(set_number, source_locator)
                );
                """
            )
            if connection.execute("PRAGMA user_version").fetchone()[0] == 0:
                connection.execute("PRAGMA user_version=1")

    def available(self) -> bool:
        return self.database_path.is_file()

    def connect(self) -> sqlite3.Connection:
        uri = f"file:{self.database_path.as_posix()}?mode=ro"
        connection = sqlite3.connect(uri, uri=True, timeout=15)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA query_only=ON")
        return connection

    def representative_availability(
        self,
        set_numbers: list[str],
    ) -> dict[str, bool]:
        result = {number: False for number in set_numbers}
        if not set_numbers or not self.available():
            return result
        for number in set_numbers:
            result[number] = self.representative_path(number) is not None
        return result

    def summary(self) -> dict[str, int]:
        if not self.available():
            return {"images": 0, "sets_with_images": 0}
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT COUNT(*) AS images,
                    COUNT(DISTINCT set_number) AS sets_with_images
                FROM assets
                """
            ).fetchone()
        return {
            "images": int(row["images"]),
            "sets_with_images": int(row["sets_with_images"]),
        }

    def assets(self, set_number: str) -> list[dict[str, Any]]:
        if not self.available():
            return []
        with self.connect() as connection:
            return [
                dict(row)
                for row in connection.execute(
                    """
                    SELECT a.id, a.role, a.label, a.source_kind,
                        b.width, b.height, b.frames, b.size_bytes
                    FROM assets a
                    JOIN blobs b ON b.sha256=a.blob_sha256
                    WHERE a.set_number=? AND a.priority >= 40
                    ORDER BY a.priority DESC, a.id
                    LIMIT 15
                    """,
                    (set_number,),
                )
            ]

    def asset_path(self, asset_id: int) -> Path | None:
        if not self.available():
            return None
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT b.rel_path
                FROM assets a JOIN blobs b ON b.sha256=a.blob_sha256
                WHERE a.id=?
                """,
                (asset_id,),
            ).fetchone()
        if not row:
            return None
        path = (self.media_root / str(row["rel_path"])).resolve()
        root = self.media_root.resolve()
        if root not in path.parents or not path.is_file():
            return None
        return path

    def blob_path(self, sha256: str) -> Path | None:
        if (
            not self.available()
            or len(sha256) != 64
            or any(character not in "0123456789abcdef" for character in sha256)
        ):
            return None
        with self.connect() as connection:
            row = connection.execute(
                "SELECT rel_path FROM blobs WHERE sha256=?",
                (sha256,),
            ).fetchone()
        if not row:
            return None
        path = (self.media_root / str(row["rel_path"])).resolve()
        root = self.media_root.resolve()
        if root not in path.parents or not path.is_file():
            return None
        return path

    def blob_associations(self, sha256: str) -> list[dict[str, Any]]:
        if not self.available():
            return []
        with self.connect() as connection:
            return [
                dict(row)
                for row in connection.execute(
                    """
                    SELECT DISTINCT set_number, role, label, source_kind
                    FROM assets
                    WHERE blob_sha256=?
                    ORDER BY set_number, role, label
                    """,
                    (sha256,),
                )
            ]

    def representative_path(self, set_number: str) -> Path | None:
        if not self.available():
            return None
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT b.rel_path
                FROM assets a JOIN blobs b ON b.sha256=a.blob_sha256
                WHERE a.set_number=? AND a.priority >= 40
                ORDER BY a.priority DESC, a.id
                """,
                (set_number,),
            ).fetchall()
        root = self.media_root.resolve()
        for row in rows:
            path = (self.media_root / str(row["rel_path"])).resolve()
            if root in path.parents and path.is_file():
                return path
        return None

    def ingest_cached_image(
        self,
        set_number: str,
        source_url: str,
        cached_path: Path,
        *,
        source_kind: str,
        role: str,
        priority: int,
    ) -> Path:
        source_digest = hashlib.sha256(cached_path.read_bytes()).hexdigest()
        incoming = image_fingerprint(
            cached_path,
            source_digest,
            priority,
        )
        duplicate = self._preferred_ingestion_duplicate(
            set_number,
            incoming,
        )
        digest = duplicate["sha256"] if duplicate else source_digest
        destination = (
            self.media_root / "blobs" / digest[:2] / f"{digest}.webp"
        )
        if duplicate:
            destination = self.media_root / str(duplicate["rel_path"])
            if not destination.is_file():
                raise FileNotFoundError(destination)
        else:
            destination.parent.mkdir(parents=True, exist_ok=True)
        if not duplicate and not destination.is_file():
            descriptor, temporary_name = tempfile.mkstemp(
                prefix=f"{digest}.",
                suffix=".tmp",
                dir=destination.parent,
            )
            os.close(descriptor)
            temporary = Path(temporary_name)
            try:
                shutil.copyfile(cached_path, temporary)
                if hashlib.sha256(temporary.read_bytes()).hexdigest() != digest:
                    raise RuntimeError("Managed media copy hash mismatch.")
                os.replace(temporary, destination)
            except Exception:
                temporary.unlink(missing_ok=True)
                raise
        with Image.open(destination) as image:
            image.load()
            width = image.width
            height = image.height
            frames = getattr(image, "n_frames", 1)
        now = datetime.now(UTC).isoformat()
        with sqlite3.connect(self.database_path, timeout=30) as connection:
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("PRAGMA busy_timeout=30000")
            connection.execute(
                """
                INSERT OR IGNORE INTO blobs(
                    sha256, rel_path, size_bytes, width, height, frames,
                    mime_type, transform_recipe, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'image/webp',
                    'remote-cache-webp-v1', ?)
                """,
                (
                    digest,
                    str(destination.relative_to(self.media_root)),
                    destination.stat().st_size,
                    width,
                    height,
                    frames,
                    now,
                ),
            )
            connection.execute(
                """
                INSERT INTO assets(
                    set_number, blob_sha256, role, label, source_kind,
                    source_locator, source_sha256, priority, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(set_number, source_locator) DO UPDATE SET
                    blob_sha256=excluded.blob_sha256,
                    role=excluded.role,
                    priority=excluded.priority
                """,
                (
                    set_number,
                    digest,
                    role,
                    cached_path.name,
                    source_kind,
                    source_url,
                    source_digest,
                    priority,
                    now,
                ),
            )
        return destination

    def _preferred_ingestion_duplicate(
        self,
        set_number: str,
        incoming: dict[str, Any],
    ) -> dict[str, Any] | None:
        if not self.database_path.is_file():
            return None
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT b.sha256, b.rel_path, MAX(a.priority) AS priority
                FROM assets a
                JOIN blobs b ON b.sha256=a.blob_sha256
                WHERE a.set_number=?
                GROUP BY b.sha256, b.rel_path
                ORDER BY b.sha256
                """,
                (set_number,),
            ).fetchall()
        candidates = []
        for row in rows:
            path = self.media_root / str(row["rel_path"])
            if not path.is_file():
                continue
            try:
                candidate = image_fingerprint(
                    path,
                    str(row["sha256"]),
                    int(row["priority"]),
                )
            except (OSError, ValueError):
                continue
            candidate["rel_path"] = str(row["rel_path"])
            if strict_ingestion_duplicate(incoming, candidate):
                candidates.append(candidate)
        if not candidates:
            return None
        preferred = max([incoming, *candidates], key=image_quality_key)
        if preferred["sha256"] == incoming["sha256"]:
            return None
        return max(candidates, key=image_quality_key)


def image_fingerprint(
    path: Path,
    sha256: str,
    priority: int,
) -> dict[str, Any]:
    with Image.open(path) as source:
        source.seek(0)
        rgba = source.convert("RGBA")
        rgba.load()
    width, height = rgba.size
    decoded = hashlib.sha256()
    decoded.update(f"RGBA:{width}x{height}:".encode("ascii"))
    decoded.update(rgba.tobytes())
    alpha = rgba.getchannel("A")
    histogram = alpha.histogram()
    transparent = sum(histogram[:255])
    partial = sum(histogram[1:255])
    pixel_count = max(1, sum(histogram))
    if transparent == 0:
        alpha_integrity = 1.0
    else:
        edge_mean = (
            ImageStat.Stat(alpha.filter(ImageFilter.FIND_EDGES)).mean[0]
            / 255.0
        )
        alpha_integrity = min(
            1.0,
            0.65
            + min((partial / pixel_count) * 4.0, 0.2)
            + edge_mean * 0.15,
        )
    gray = rgba.convert("L").resize((64, 64), Image.Resampling.LANCZOS)
    detail = ImageStat.Stat(gray.filter(ImageFilter.FIND_EDGES)).mean[0] / 255.0
    return {
        "sha256": sha256,
        "decoded_sha256": decoded.hexdigest(),
        "width": width,
        "height": height,
        "horizontal_dhash": image_dhash(rgba, True),
        "vertical_dhash": image_dhash(rgba, False),
        "color_signature": image_signature(
            rgba.convert("RGB"),
            "RGB",
            4,
        ),
        "alpha_signature": image_signature(alpha, "L", 8),
        "alpha_integrity": round(alpha_integrity, 6),
        "effective_detail": round(detail, 6),
        "priority": priority,
        "file_size": path.stat().st_size,
    }


def image_dhash(image: Image.Image, horizontal: bool) -> str:
    size = (9, 8) if horizontal else (8, 9)
    pixels = list(
        image.convert("L").resize(size, Image.Resampling.LANCZOS).getdata()
    )
    bits = 0
    count = 0
    width, height = size
    if horizontal:
        for y in range(height):
            for x in range(width - 1):
                bits = (bits << 1) | (
                    pixels[y * width + x]
                    > pixels[y * width + x + 1]
                )
                count += 1
    else:
        for y in range(height - 1):
            for x in range(width):
                bits = (bits << 1) | (
                    pixels[y * width + x]
                    > pixels[(y + 1) * width + x]
                )
                count += 1
    return f"{bits:0{math.ceil(count / 4)}x}"


def image_signature(
    image: Image.Image,
    mode: str,
    size: int,
) -> bytes:
    resized = image.convert(mode).resize(
        (size, size),
        Image.Resampling.LANCZOS,
    )
    values = []
    for pixel in resized.getdata():
        if isinstance(pixel, int):
            values.append(pixel)
        else:
            values.extend(pixel)
    return bytes(values)


def signature_distance(left: bytes, right: bytes) -> float:
    return sum(
        abs(first - second)
        for first, second in zip(left, right)
    ) / max(1, len(left))


def strict_ingestion_duplicate(
    left: dict[str, Any],
    right: dict[str, Any],
) -> bool:
    if left["decoded_sha256"] == right["decoded_sha256"]:
        return True
    left_aspect = left["width"] / max(1, left["height"])
    right_aspect = right["width"] / max(1, right["height"])
    aspect_delta = (
        abs(left_aspect - right_aspect) / max(left_aspect, right_aspect)
    )
    return (
        (
            int(left["horizontal_dhash"], 16)
            ^ int(right["horizontal_dhash"], 16)
        ).bit_count()
        <= 2
        and (
            int(left["vertical_dhash"], 16)
            ^ int(right["vertical_dhash"], 16)
        ).bit_count()
        <= 2
        and signature_distance(
            left["color_signature"],
            right["color_signature"],
        )
        <= 4.0
        and left["alpha_signature"] == right["alpha_signature"]
        and aspect_delta <= 0.005
    )


def image_quality_key(row: dict[str, Any]) -> tuple[Any, ...]:
    return (
        row["alpha_integrity"],
        row["width"] * row["height"],
        row["effective_detail"],
        row["priority"],
        row["file_size"],
        tuple(-ord(character) for character in row["sha256"]),
    )
