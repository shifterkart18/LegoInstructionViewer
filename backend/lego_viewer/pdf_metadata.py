from __future__ import annotations

import logging
import threading
from dataclasses import asdict, dataclass
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from pypdf import PdfReader

from .content import confined_path
from .database import Database, utc_now


LOGGER = logging.getLogger("lego_viewer.pdf_metadata")


@dataclass
class PdfScanStatus:
    running: bool = False
    completed: int = 0
    total: int = 0
    current_file: str | None = None
    last_completed_at: str | None = None
    error: str | None = None


class PdfMetadataManager:
    def __init__(self, database: Database, archive_root: Path) -> None:
        self.database = database
        self.archive_root = archive_root
        self.status = PdfScanStatus()
        self._lock = threading.Lock()

    def status_dict(self) -> dict[str, Any]:
        with self._lock:
            return asdict(self.status)

    def set_statistics(
        self,
        set_id: int,
        refresh: bool = False,
    ) -> dict[str, Any]:
        files = self.database.query_all(
            """
            SELECT af.id, af.rel_path, af.display_name, af.revision,
                pm.page_count, pm.file_revision, pm.scanned_at, pm.error
            FROM archive_files af
            LEFT JOIN pdf_metadata pm ON pm.booklet_file_id=af.id
            WHERE af.set_id=? AND af.kind='booklet'
                AND af.missing_since IS NULL
            ORDER BY af.ordinal, af.display_name
            """,
            (set_id,),
        )
        if not files:
            set_exists = self.database.query_one(
                "SELECT id FROM sets WHERE id=? AND missing_since IS NULL",
                (set_id,),
            )
            if not set_exists:
                raise KeyError(set_id)
        for item in files:
            if (
                refresh
                or item["scanned_at"] is None
                or item["file_revision"] != item["revision"]
            ):
                self._scan_record(item)
        booklets = self.database.query_all(
            """
            SELECT af.id AS booklet_id, af.display_name, af.revision,
                pm.page_count, pm.scanned_at, pm.error
            FROM archive_files af
            LEFT JOIN pdf_metadata pm ON pm.booklet_file_id=af.id
            WHERE af.set_id=? AND af.kind='booklet'
                AND af.missing_since IS NULL
            ORDER BY af.ordinal, af.display_name
            """,
            (set_id,),
        )
        page_counts = [
            int(row["page_count"])
            for row in booklets
            if row["page_count"] is not None
        ]
        return {
            "booklet_count": len(booklets),
            "total_pages": sum(page_counts),
            "average_pages": (
                round(sum(page_counts) / len(page_counts), 1)
                if page_counts
                else None
            ),
            "errors": sum(1 for row in booklets if row["error"]),
            "booklets": booklets,
        }

    def start_full_scan(self) -> bool:
        with self._lock:
            if self.status.running:
                return False
            total = self.database.query_one(
                """
                SELECT COUNT(*) AS count
                FROM archive_files
                WHERE kind='booklet' AND missing_since IS NULL
                """
            )
            self.status = PdfScanStatus(
                running=True,
                total=int(total["count"]) if total else 0,
            )
        thread = threading.Thread(
            target=self._run_full_scan,
            name="pdf-metadata-scanner",
            daemon=True,
        )
        thread.start()
        return True

    def page_rankings(self, limit: int = 50) -> list[dict[str, Any]]:
        return self.database.query_all(
            """
            SELECT s.id, s.set_number, s.title,
                COUNT(pm.booklet_file_id) AS scanned_booklets,
                SUM(pm.page_count) AS total_pages
            FROM sets s
            JOIN archive_files af ON af.set_id=s.id
                AND af.kind='booklet' AND af.missing_since IS NULL
            JOIN pdf_metadata pm ON pm.booklet_file_id=af.id
                AND pm.file_revision=af.revision
                AND pm.page_count IS NOT NULL
            WHERE s.missing_since IS NULL
            GROUP BY s.id
            ORDER BY total_pages DESC, scanned_booklets DESC, s.set_number
            LIMIT ?
            """,
            (limit,),
        )

    def _run_full_scan(self) -> None:
        try:
            rows = self.database.query_all(
                """
                SELECT af.id, af.rel_path, af.display_name, af.revision,
                    pm.file_revision, pm.scanned_at
                FROM archive_files af
                LEFT JOIN pdf_metadata pm ON pm.booklet_file_id=af.id
                WHERE af.kind='booklet' AND af.missing_since IS NULL
                ORDER BY af.id
                """
            )
            pending = [
                row
                for row in rows
                if row["scanned_at"] is None
                or row["file_revision"] != row["revision"]
            ]
            completed = len(rows) - len(pending)
            with self._lock:
                self.status.completed = completed
            with ThreadPoolExecutor(
                max_workers=12,
                thread_name_prefix="pdf-page-counter",
            ) as executor:
                futures = {
                    executor.submit(self._scan_record, row): row
                    for row in pending
                }
                for future in as_completed(futures):
                    row = futures[future]
                    with self._lock:
                        self.status.current_file = str(row["display_name"])
                    future.result()
                    completed += 1
                    with self._lock:
                        self.status.completed = completed
            with self._lock:
                self.status.last_completed_at = utc_now()
        except Exception as error:
            with self._lock:
                self.status.error = str(error)
            LOGGER.exception("PDF metadata scan failed")
        finally:
            with self._lock:
                self.status.running = False
                self.status.current_file = None

    def _scan_record(self, row: dict[str, Any]) -> None:
        page_count = None
        error_message = None
        try:
            path = confined_path(self.archive_root, str(row["rel_path"]))
            reader = PdfReader(path, strict=False)
            page_count = len(reader.pages)
            LOGGER.info(
                "PDF metadata scanned file_id=%s pages=%d",
                row["id"],
                page_count,
            )
        except Exception as error:
            error_message = str(error)[:1000]
            LOGGER.warning(
                "PDF metadata scan failed file_id=%s error=%s",
                row["id"],
                error_message,
            )
        with self.database.transaction() as connection:
            connection.execute(
                """
                INSERT INTO pdf_metadata(
                    booklet_file_id, file_revision, page_count,
                    scanned_at, error
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(booklet_file_id) DO UPDATE SET
                    file_revision=excluded.file_revision,
                    page_count=excluded.page_count,
                    scanned_at=excluded.scanned_at,
                    error=excluded.error
                """,
                (
                    row["id"],
                    row["revision"],
                    page_count,
                    utc_now(),
                    error_message,
                ),
            )
