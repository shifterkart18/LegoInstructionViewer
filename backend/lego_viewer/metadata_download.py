from __future__ import annotations

import csv
import gzip
import hashlib
import json
import logging
import shutil
import threading
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable


LOGGER = logging.getLogger("lego_viewer.metadata_download")
DOWNLOAD_BASE = "https://cdn.rebrickable.com/media/downloads"
CATALOG_FILES = (
    "themes.csv.gz",
    "sets.csv.gz",
    "colors.csv.gz",
    "part_categories.csv.gz",
    "parts.csv.gz",
    "elements.csv.gz",
    "inventories.csv.gz",
    "inventory_parts.csv.gz",
    "inventory_sets.csv.gz",
    "minifigs.csv.gz",
    "inventory_minifigs.csv.gz",
)
USER_AGENT = "LEGO-Instruction-Viewer/2.0 metadata updater"


@dataclass
class MetadataDownloadStatus:
    running: bool = False
    current_file: str | None = None
    completed_files: int = 0
    total_files: int = len(CATALOG_FILES)
    downloaded_bytes: int = 0
    last_checked_at: str | None = None
    last_completed_at: str | None = None
    error: str | None = None


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate_catalog_file(path: Path) -> list[str]:
    with gzip.open(
        path,
        "rt",
        encoding="utf-8-sig",
        newline="",
    ) as handle:
        header = next(csv.reader(handle), None)
    if not header or any(not field.strip() for field in header):
        raise ValueError(f"Catalog file has an invalid CSV header: {path.name}")
    return header


class MetadataDownloadManager:
    def __init__(
        self,
        catalog_dir: Path,
        catalog_files: tuple[str, ...] = CATALOG_FILES,
        import_callback: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self.catalog_dir = catalog_dir
        self.catalog_files = catalog_files
        self.sources_path = catalog_dir / "sources.json"
        self.import_callback = import_callback
        self.status = MetadataDownloadStatus(
            total_files=len(catalog_files)
        )
        self._lock = threading.Lock()

    def status_dict(self) -> dict[str, Any]:
        with self._lock:
            result = asdict(self.status)
        result["catalog_dir"] = str(self.catalog_dir)
        result["files"] = self._source_records()
        return result

    def start(self) -> bool:
        with self._lock:
            if self.status.running:
                return False
            self.status = MetadataDownloadStatus(
                running=True,
                total_files=len(self.catalog_files),
                last_checked_at=self.status.last_checked_at,
                last_completed_at=self.status.last_completed_at,
            )
        thread = threading.Thread(
            target=self._run_guarded,
            name="metadata-downloader",
            daemon=True,
        )
        thread.start()
        return True

    def update(self) -> dict[str, Any]:
        self.catalog_dir.mkdir(parents=True, exist_ok=True)
        records = {
            str(record["file_name"]): record
            for record in self._source_records()
        }
        checked_at = utc_now()
        today = datetime.now(UTC).date()
        actions = []

        for index, file_name in enumerate(self.catalog_files, start=1):
            with self._lock:
                self.status.current_file = file_name
                self.status.completed_files = index - 1
            destination = self.catalog_dir / file_name
            previous = records.get(file_name, {})
            previous_checked = str(previous.get("checked_at") or "")
            if (
                destination.is_file()
                and previous_checked
                and datetime.fromisoformat(previous_checked).date() == today
            ):
                action = {
                    **previous,
                    "file_name": file_name,
                    "action": "cached_today",
                }
                actions.append(action)
                continue

            action = self._download_one(
                file_name,
                destination,
                previous,
                checked_at,
            )
            records[file_name] = action
            actions.append(action)
            self._write_sources(records)
            if index < len(self.catalog_files):
                time.sleep(1)

        completed_at = utc_now()
        import_result = (
            self.import_callback() if self.import_callback else None
        )
        attribution = self.catalog_dir / "ATTRIBUTION.txt"
        attribution.write_text(
            "Catalog data source: Rebrickable, "
            "https://rebrickable.com/downloads/\n",
            encoding="ascii",
        )
        with self._lock:
            self.status.current_file = None
            self.status.completed_files = len(self.catalog_files)
            self.status.last_checked_at = checked_at
            self.status.last_completed_at = completed_at
        return {
            "checked_at": checked_at,
            "completed_at": completed_at,
            "files": actions,
            "import": import_result,
        }

    def _run_guarded(self) -> None:
        try:
            result = self.update()
            LOGGER.info(
                "metadata download completed files=%d downloaded_bytes=%d",
                len(result["files"]),
                self.status.downloaded_bytes,
            )
        except Exception as error:
            with self._lock:
                self.status.error = str(error)
            LOGGER.exception("metadata download failed")
        finally:
            with self._lock:
                self.status.running = False
                self.status.current_file = None

    def _download_one(
        self,
        file_name: str,
        destination: Path,
        previous: dict[str, Any],
        checked_at: str,
    ) -> dict[str, Any]:
        url = f"{DOWNLOAD_BASE}/{file_name}"
        headers = {"User-Agent": USER_AGENT}
        if previous.get("etag"):
            headers["If-None-Match"] = str(previous["etag"])
        if previous.get("last_modified"):
            headers["If-Modified-Since"] = str(previous["last_modified"])
        request = urllib.request.Request(url, headers=headers)
        temporary = destination.with_suffix(destination.suffix + ".part")
        temporary.unlink(missing_ok=True)
        try:
            with urllib.request.urlopen(request, timeout=180) as response:
                with temporary.open("wb") as handle:
                    shutil.copyfileobj(response, handle, length=1024 * 1024)
                validate_catalog_file(temporary)
                temporary.replace(destination)
                size = destination.stat().st_size
                with self._lock:
                    self.status.downloaded_bytes += size
                return {
                    "file_name": file_name,
                    "source_url": url,
                    "checked_at": checked_at,
                    "downloaded_at": checked_at,
                    "etag": response.headers.get("ETag"),
                    "last_modified": response.headers.get("Last-Modified"),
                    "size_bytes": size,
                    "sha256": sha256_file(destination),
                    "csv_fields": validate_catalog_file(destination),
                    "action": "downloaded",
                }
        except urllib.error.HTTPError as error:
            temporary.unlink(missing_ok=True)
            if error.code == 304 and destination.is_file():
                return {
                    **previous,
                    "file_name": file_name,
                    "source_url": url,
                    "checked_at": checked_at,
                    "action": "not_modified",
                }
            if error.code in {403, 429}:
                raise RuntimeError(
                    f"Rebrickable returned HTTP {error.code} for "
                    f"{file_name}; the updater stopped without retrying."
                ) from error
            raise RuntimeError(
                f"Catalog download failed for {file_name}: HTTP {error.code}"
            ) from error
        except Exception:
            temporary.unlink(missing_ok=True)
            raise

    def _source_records(self) -> list[dict[str, Any]]:
        if not self.sources_path.is_file():
            return []
        try:
            payload = json.loads(
                self.sources_path.read_text(encoding="utf-8")
            )
        except (OSError, json.JSONDecodeError):
            LOGGER.exception(
                "metadata sources file could not be read file=%s",
                self.sources_path,
            )
            return []
        return payload if isinstance(payload, list) else []

    def _write_sources(
        self,
        records: dict[str, dict[str, Any]],
    ) -> None:
        temporary = self.sources_path.with_suffix(".json.tmp")
        temporary.write_text(
            json.dumps(
                [records[name] for name in sorted(records)],
                indent=2,
                ensure_ascii=True,
            ),
            encoding="utf-8",
        )
        temporary.replace(self.sources_path)
