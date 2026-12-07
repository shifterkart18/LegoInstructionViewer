from __future__ import annotations

import os
import re
import threading
import logging
from dataclasses import dataclass
from pathlib import Path

from .database import Database, utc_now
from .search import normalized_search_value


SET_FOLDER = re.compile(r"^(?P<number>[^ ]+)\s+-\s+(?P<title>.+)$")
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
LOGGER = logging.getLogger("lego_viewer.indexer")


@dataclass
class ScanProgress:
    running: bool = False
    mode: str = "idle"
    themes: int = 0
    sets: int = 0
    files: int = 0
    error: str | None = None


class ArchiveIndexer:
    def __init__(self, database: Database, archive_root: Path) -> None:
        self.database = database
        self.archive_root = archive_root.resolve()
        self.progress = ScanProgress()
        self._lock = threading.Lock()

    def start(self, full: bool = False) -> bool:
        with self._lock:
            if self.progress.running:
                LOGGER.info("index request ignored because a scan is already running")
                return False
            self.progress = ScanProgress(running=True, mode="full" if full else "incremental")
            thread = threading.Thread(
                target=self._scan_guarded,
                args=(full,),
                name="archive-indexer",
                daemon=True,
            )
            thread.start()
            LOGGER.info("index scan started mode=%s", self.progress.mode)
            return True

    def _scan_guarded(self, full: bool) -> None:
        try:
            self.scan(full=full)
        except Exception as error:
            self.progress.error = str(error)
            LOGGER.exception("index scan failed mode=%s", self.progress.mode)
        finally:
            self.progress.running = False
            LOGGER.info(
                "index scan finished mode=%s themes=%d sets=%d files=%d error=%s",
                self.progress.mode,
                self.progress.themes,
                self.progress.sets,
                self.progress.files,
                bool(self.progress.error),
            )

    def scan(self, full: bool = False) -> None:
        started_at = utc_now()
        seen_themes: set[str] = set()
        seen_sets: set[str] = set()
        seen_files: set[str] = set()

        with self.database.transaction() as connection:
            for theme_entry in os.scandir(self.archive_root):
                if not theme_entry.is_dir(follow_symlinks=False):
                    continue
                if theme_entry.name.startswith(("_", ".")):
                    continue

                theme_rel = theme_entry.name
                seen_themes.add(theme_rel)
                theme_id = self._upsert_theme(
                    connection, None, theme_entry.name, theme_rel
                )
                self.progress.themes += 1

                for subtheme_entry in os.scandir(theme_entry.path):
                    if not subtheme_entry.is_dir(follow_symlinks=False):
                        continue
                    subtheme_rel = f"{theme_rel}\\{subtheme_entry.name}"
                    seen_themes.add(subtheme_rel)
                    subtheme_id = self._upsert_theme(
                        connection,
                        theme_id,
                        subtheme_entry.name,
                        subtheme_rel,
                    )
                    self.progress.themes += 1

                    for set_entry in os.scandir(subtheme_entry.path):
                        if not set_entry.is_dir(follow_symlinks=False):
                            continue
                        match = SET_FOLDER.match(set_entry.name)
                        if not match:
                            continue
                        set_rel = f"{subtheme_rel}\\{set_entry.name}"
                        seen_sets.add(set_rel)
                        set_id = self._upsert_set(
                            connection,
                            subtheme_id,
                            set_rel,
                            match.group("number"),
                            match.group("title"),
                            started_at,
                        )
                        self.progress.sets += 1

                        ordinal = 0
                        for file_entry in os.scandir(set_entry.path):
                            if not file_entry.is_file(follow_symlinks=False):
                                continue
                            stat = file_entry.stat(follow_symlinks=False)
                            suffix = Path(file_entry.name).suffix.lower()
                            if suffix == ".pdf":
                                kind = "booklet"
                            elif suffix in IMAGE_SUFFIXES:
                                kind = "image"
                            else:
                                kind = "other"
                            file_rel = f"{set_rel}\\{file_entry.name}"
                            seen_files.add(file_rel)
                            revision = f"{stat.st_size:x}-{stat.st_mtime_ns:x}"
                            connection.execute(
                                """
                                INSERT INTO archive_files(
                                    set_id, kind, rel_path, display_name, ordinal,
                                    size_bytes, mtime_ns, revision,
                                    last_verified_at, missing_since
                                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
                                ON CONFLICT(rel_path) DO UPDATE SET
                                    set_id=excluded.set_id,
                                    kind=excluded.kind,
                                    display_name=excluded.display_name,
                                    ordinal=excluded.ordinal,
                                    size_bytes=excluded.size_bytes,
                                    mtime_ns=excluded.mtime_ns,
                                    revision=excluded.revision,
                                    last_verified_at=excluded.last_verified_at,
                                    missing_since=NULL
                                """,
                                (
                                    set_id,
                                    kind,
                                    file_rel,
                                    file_entry.name,
                                    ordinal,
                                    stat.st_size,
                                    stat.st_mtime_ns,
                                    revision,
                                    started_at,
                                ),
                            )
                            ordinal += 1
                            self.progress.files += 1

            self._mark_missing(connection, "themes", "rel_path", seen_themes, started_at)
            self._mark_missing(connection, "sets", "rel_dir", seen_sets, started_at)
            self._mark_missing(
                connection, "archive_files", "rel_path", seen_files, started_at
            )
            connection.execute(
                """
                INSERT INTO scan_state(key, value) VALUES ('last_scan_at', ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value
                """,
                (f'"{started_at}"',),
            )

    @staticmethod
    def _upsert_theme(
        connection, parent_id: int | None, name: str, rel_path: str
    ) -> int:
        connection.execute(
            """
            INSERT INTO themes(parent_id, name, rel_path, sort_name, missing_since)
            VALUES (?, ?, ?, ?, NULL)
            ON CONFLICT(rel_path) DO UPDATE SET
                parent_id=excluded.parent_id,
                name=excluded.name,
                sort_name=excluded.sort_name,
                missing_since=NULL
            """,
            (parent_id, name, rel_path, name.casefold()),
        )
        row = connection.execute(
            "SELECT id FROM themes WHERE rel_path=?", (rel_path,)
        ).fetchone()
        return row[0]

    @staticmethod
    def _upsert_set(
        connection,
        theme_id: int,
        rel_dir: str,
        set_number: str,
        title: str,
        timestamp: str,
    ) -> int:
        normalized = normalized_search_value(set_number)
        connection.execute(
            """
            INSERT INTO sets(
                theme_id, rel_dir, set_number, set_number_norm, title,
                discovered_at, updated_at, missing_since
            ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL)
            ON CONFLICT(rel_dir) DO UPDATE SET
                theme_id=CASE
                    WHEN EXISTS(
                        SELECT 1
                        FROM catalog_corrections
                        WHERE set_id=sets.id
                            AND corrected_theme IS NOT NULL
                    )
                    THEN sets.theme_id
                    ELSE excluded.theme_id
                END,
                set_number=excluded.set_number,
                set_number_norm=excluded.set_number_norm,
                title=COALESCE(
                    (
                        SELECT corrected_title
                        FROM catalog_corrections
                        WHERE set_id=sets.id
                    ),
                    excluded.title
                ),
                updated_at=excluded.updated_at,
                missing_since=NULL
            """,
            (
                theme_id,
                rel_dir,
                set_number,
                normalized,
                title,
                timestamp,
                timestamp,
            ),
        )
        row = connection.execute(
            "SELECT id FROM sets WHERE rel_dir=?", (rel_dir,)
        ).fetchone()
        set_id = int(row[0])
        correction = connection.execute(
            "SELECT 1 FROM catalog_corrections WHERE set_id=?",
            (set_id,),
        ).fetchone()
        if correction is None:
            candidates = connection.execute(
                """
                SELECT cc.set_id, s.theme_id, cc.corrected_title
                FROM catalog_corrections cc
                JOIN sets s ON s.id=cc.set_id
                WHERE s.set_number_norm=?
                    AND s.id!=?
                    AND cc.corrected_theme IS NOT NULL
                """,
                (normalized, set_id),
            ).fetchall()
            if len(candidates) == 1:
                previous_set_id = int(candidates[0][0])
                connection.execute(
                    """
                    UPDATE sets
                    SET theme_id=?,
                        title=COALESCE(?, title)
                    WHERE id=?
                    """,
                    (
                        int(candidates[0][1]),
                        candidates[0][2],
                        set_id,
                    ),
                )
                connection.execute(
                    "UPDATE catalog_corrections SET set_id=? WHERE set_id=?",
                    (set_id, previous_set_id),
                )
        return set_id

    @staticmethod
    def _mark_missing(
        connection,
        table: str,
        column: str,
        seen: set[str],
        timestamp: str,
    ) -> None:
        connection.execute("DROP TABLE IF EXISTS temp.scan_seen")
        connection.execute("CREATE TEMP TABLE scan_seen(value TEXT PRIMARY KEY)")
        connection.executemany(
            "INSERT INTO scan_seen(value) VALUES (?)",
            ((value,) for value in seen),
        )
        connection.execute(
            f"""
            UPDATE {table}
            SET missing_since=COALESCE(missing_since, ?)
            WHERE {column} NOT IN (SELECT value FROM scan_seen)
            """,
            (timestamp,),
        )
        connection.execute("DROP TABLE temp.scan_seen")
