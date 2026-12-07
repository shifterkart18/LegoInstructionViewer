from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from .metadata_catalog import MetadataCatalog


USER_AGENT = "LEGO-Instruction-Viewer/2.1 image discovery"
IMAGE_SUFFIXES = {".gif", ".jpeg", ".jpg", ".png", ".webp"}


class MetadataGallery:
    def __init__(
        self,
        catalog: MetadataCatalog,
        source_cache_dir: Path,
        limit: int = 15,
    ) -> None:
        self.catalog = catalog
        self.source_cache_dir = source_cache_dir
        self.limit = limit
        self.source_cache_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._last_request = 0.0

    def sources(self, set_number: str) -> list[dict[str, Any]]:
        set_num = self.catalog.resolve_set_num(set_number)
        sources = []
        if set_num:
            url = self.catalog.image_source("set", set_num)
            if url:
                sources.append(
                    {
                        "source": "rebrickable",
                        "url": url,
                        "label": "Rebrickable catalog image",
                    }
                )
        metadata = self._internet_archive_metadata(set_number)
        identifier = str(
            metadata.get("metadata", {}).get(
                "identifier",
                f"lego-building-instructions-{set_number}",
            )
        )
        archive_images = []
        for row in metadata.get("files", []):
            name = str(row.get("name", ""))
            if (
                row.get("source") != "original"
                or Path(name).suffix.casefold() not in IMAGE_SUFFIXES
            ):
                continue
            archive_images.append(
                {
                    "source": "internet_archive",
                    "url": (
                        f"https://archive.org/download/{identifier}/"
                        f"{urllib.parse.quote(name)}"
                    ),
                    "label": name,
                }
            )
        archive_images.sort(
            key=lambda item: (
                0 if "_prod" in str(item["label"]).casefold() else 1,
                str(item["label"]).casefold(),
            )
        )
        seen = {str(item["url"]) for item in sources}
        for item in archive_images:
            if str(item["url"]) in seen:
                continue
            sources.append(item)
            seen.add(str(item["url"]))
            if len(sources) >= self.limit:
                break
        return [
            {
                "index": index,
                "source": item["source"],
                "label": item["label"],
            }
            for index, item in enumerate(sources[: self.limit])
        ]

    def source_url(self, set_number: str, index: int) -> str:
        set_num = self.catalog.resolve_set_num(set_number)
        urls = []
        if set_num:
            url = self.catalog.image_source("set", set_num)
            if url:
                urls.append(url)
        metadata = self._internet_archive_metadata(set_number)
        identifier = str(
            metadata.get("metadata", {}).get(
                "identifier",
                f"lego-building-instructions-{set_number}",
            )
        )
        archive_urls = []
        for row in metadata.get("files", []):
            name = str(row.get("name", ""))
            if (
                row.get("source") == "original"
                and Path(name).suffix.casefold() in IMAGE_SUFFIXES
            ):
                archive_urls.append(
                    (
                        name,
                        f"https://archive.org/download/{identifier}/"
                        f"{urllib.parse.quote(name)}",
                    )
                )
        archive_urls.sort(
            key=lambda item: (
                0 if "_prod" in item[0].casefold() else 1,
                item[0].casefold(),
            )
        )
        for _, url in archive_urls:
            if url not in urls:
                urls.append(url)
            if len(urls) >= self.limit:
                break
        if index < 0 or index >= len(urls):
            raise IndexError(index)
        return urls[index]

    def _internet_archive_metadata(self, set_number: str) -> dict[str, Any]:
        identifier = f"lego-building-instructions-{set_number}"
        path = self.source_cache_dir / f"{identifier}.json"
        if path.is_file():
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                path.unlink(missing_ok=True)
        with self._lock:
            if path.is_file():
                return json.loads(path.read_text(encoding="utf-8"))
            elapsed = time.monotonic() - self._last_request
            if elapsed < 1:
                time.sleep(1 - elapsed)
            request = urllib.request.Request(
                f"https://archive.org/metadata/{identifier}",
                headers={"User-Agent": USER_AGENT},
            )
            try:
                with urllib.request.urlopen(request, timeout=30) as response:
                    payload = json.load(response)
            except Exception:
                payload = {}
            self._last_request = time.monotonic()
            descriptor, temporary_name = tempfile.mkstemp(
                prefix=f"{identifier}.",
                suffix=".tmp",
                dir=self.source_cache_dir,
            )
            os.close(descriptor)
            temporary = Path(temporary_name)
            try:
                temporary.write_text(
                    json.dumps(payload, ensure_ascii=True),
                    encoding="utf-8",
                )
                temporary.replace(path)
            except Exception:
                temporary.unlink(missing_ok=True)
                raise
            return payload
