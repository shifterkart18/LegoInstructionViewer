from __future__ import annotations

import gzip
import json
from datetime import UTC, datetime
from pathlib import Path

from lego_viewer.metadata_download import (
    MetadataDownloadManager,
    validate_catalog_file,
)


def test_validate_catalog_file_reads_header(tmp_path: Path) -> None:
    path = tmp_path / "sets.csv.gz"
    with gzip.open(path, "wt", encoding="utf-8", newline="") as handle:
        handle.write("set_num,name\n1-1,Example\n")
    assert validate_catalog_file(path) == ["set_num", "name"]


def test_update_reuses_file_checked_today(tmp_path: Path) -> None:
    catalog = tmp_path / "catalog"
    catalog.mkdir()
    path = catalog / "sets.csv.gz"
    with gzip.open(path, "wt", encoding="utf-8", newline="") as handle:
        handle.write("set_num,name\n1-1,Example\n")
    checked_at = datetime.now(UTC).isoformat()
    (catalog / "sources.json").write_text(
        json.dumps(
            [
                {
                    "file_name": "sets.csv.gz",
                    "checked_at": checked_at,
                    "sha256": "existing",
                }
            ]
        ),
        encoding="utf-8",
    )

    manager = MetadataDownloadManager(
        catalog,
        catalog_files=("sets.csv.gz",),
    )
    result = manager.update()
    assert result["files"][0]["action"] == "cached_today"
