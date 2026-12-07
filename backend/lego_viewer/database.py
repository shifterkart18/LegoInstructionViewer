from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterator

from .search import normalized_search_value


SCHEMA_VERSION = 5


class Database:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._write_lock = threading.RLock()
        self.migrate()

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=15, check_same_thread=False)
        connection.row_factory = sqlite3.Row
        connection.create_function(
            "CASEFOLD",
            1,
            lambda value: None if value is None else str(value).casefold(),
            deterministic=True,
        )
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=15000")
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA synchronous=NORMAL")
        return connection

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._write_lock:
            connection = self.connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                yield connection
                connection.commit()
            except Exception:
                connection.rollback()
                raise
            finally:
                connection.close()

    def migrate(self) -> None:
        with self.transaction() as connection:
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise RuntimeError(
                    f"Database version {version} is newer than supported version "
                    f"{SCHEMA_VERSION}."
                )
            if version == 0:
                connection.executescript(
                    """
                    CREATE TABLE themes (
                        id INTEGER PRIMARY KEY,
                        parent_id INTEGER REFERENCES themes(id),
                        name TEXT NOT NULL,
                        rel_path TEXT NOT NULL UNIQUE,
                        sort_name TEXT NOT NULL,
                        missing_since TEXT
                    );
                    CREATE INDEX themes_parent_name
                        ON themes(parent_id, sort_name);

                    CREATE TABLE sets (
                        id INTEGER PRIMARY KEY,
                        theme_id INTEGER NOT NULL REFERENCES themes(id),
                        rel_dir TEXT NOT NULL UNIQUE,
                        set_number TEXT NOT NULL,
                        set_number_norm TEXT NOT NULL,
                        title TEXT NOT NULL,
                        discovered_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        missing_since TEXT
                    );
                    CREATE INDEX sets_number ON sets(set_number_norm);
                    CREATE INDEX sets_theme_title ON sets(theme_id, title);

                    CREATE TABLE IF NOT EXISTS catalog_corrections (
                        set_id INTEGER PRIMARY KEY REFERENCES sets(id),
                        run_id TEXT NOT NULL,
                        entity_key TEXT NOT NULL,
                        corrected_title TEXT,
                        corrected_theme TEXT,
                        corrected_subtheme TEXT,
                        applied_at TEXT NOT NULL
                    );

                    CREATE VIRTUAL TABLE sets_fts USING fts5(
                        set_number,
                        title,
                        content='sets',
                        content_rowid='id',
                        prefix='2 3 4 5 6'
                    );
                    CREATE TRIGGER sets_ai AFTER INSERT ON sets BEGIN
                        INSERT INTO sets_fts(rowid, set_number, title)
                        VALUES (new.id, new.set_number, new.title);
                    END;
                    CREATE TRIGGER sets_ad AFTER DELETE ON sets BEGIN
                        INSERT INTO sets_fts(sets_fts, rowid, set_number, title)
                        VALUES ('delete', old.id, old.set_number, old.title);
                    END;
                    CREATE TRIGGER sets_au AFTER UPDATE ON sets BEGIN
                        INSERT INTO sets_fts(sets_fts, rowid, set_number, title)
                        VALUES ('delete', old.id, old.set_number, old.title);
                        INSERT INTO sets_fts(rowid, set_number, title)
                        VALUES (new.id, new.set_number, new.title);
                    END;

                    CREATE TABLE archive_files (
                        id INTEGER PRIMARY KEY,
                        set_id INTEGER NOT NULL REFERENCES sets(id),
                        kind TEXT NOT NULL CHECK(kind IN ('booklet', 'image', 'other')),
                        rel_path TEXT NOT NULL UNIQUE,
                        display_name TEXT NOT NULL,
                        ordinal INTEGER NOT NULL DEFAULT 0,
                        size_bytes INTEGER NOT NULL,
                        mtime_ns INTEGER NOT NULL,
                        revision TEXT NOT NULL,
                        last_verified_at TEXT NOT NULL,
                        missing_since TEXT
                    );
                    CREATE INDEX files_set_kind
                        ON archive_files(set_id, kind, ordinal);

                    CREATE TABLE scan_state (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL
                    );

                    CREATE TABLE favorites (
                        set_id INTEGER PRIMARY KEY REFERENCES sets(id),
                        created_at TEXT NOT NULL
                    );

                    CREATE TABLE recent_sets (
                        set_id INTEGER PRIMARY KEY REFERENCES sets(id),
                        last_opened_at TEXT NOT NULL,
                        open_count INTEGER NOT NULL DEFAULT 1
                    );
                    CREATE INDEX recent_last_opened
                        ON recent_sets(last_opened_at DESC);

                    CREATE TABLE reading_state (
                        booklet_file_id INTEGER PRIMARY KEY
                            REFERENCES archive_files(id),
                        page_number INTEGER NOT NULL,
                        scale_value TEXT NOT NULL,
                        scroll_left REAL NOT NULL,
                        scroll_top REAL NOT NULL,
                        rotation INTEGER NOT NULL,
                        file_revision TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );

                    CREATE TABLE bookmarks (
                        id INTEGER PRIMARY KEY,
                        booklet_file_id INTEGER NOT NULL
                            REFERENCES archive_files(id),
                        page_number INTEGER NOT NULL,
                        label TEXT NOT NULL,
                        created_at TEXT NOT NULL
                    );
                    CREATE INDEX bookmarks_booklet_page
                        ON bookmarks(booklet_file_id, page_number);

                    CREATE TABLE page_notes (
                        id INTEGER PRIMARY KEY,
                        booklet_file_id INTEGER NOT NULL
                            REFERENCES archive_files(id),
                        page_number INTEGER NOT NULL,
                        body TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                    CREATE INDEX notes_booklet_page
                        ON page_notes(booklet_file_id, page_number);

                    CREATE TABLE pdf_metadata (
                        booklet_file_id INTEGER PRIMARY KEY
                            REFERENCES archive_files(id),
                        file_revision TEXT NOT NULL,
                        page_count INTEGER,
                        scanned_at TEXT NOT NULL,
                        error TEXT
                    );
                    CREATE INDEX pdf_metadata_pages
                        ON pdf_metadata(page_count DESC);

                    CREATE TABLE duplicate_review_decisions (
                        group_id TEXT PRIMARY KEY,
                        group_fingerprint TEXT NOT NULL,
                        decision TEXT NOT NULL CHECK(
                            decision IN (
                                'keep', 'not_duplicates', 'needs_review'
                            )
                        ),
                        selected_sha256 TEXT,
                        updated_at TEXT NOT NULL,
                        CHECK(
                            (decision='keep' AND selected_sha256 IS NOT NULL)
                            OR
                            (decision!='keep' AND selected_sha256 IS NULL)
                        )
                    );
                    """
                )
                connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            elif version < 2:
                connection.executescript(
                    """
                    CREATE TABLE pdf_metadata (
                        booklet_file_id INTEGER PRIMARY KEY
                            REFERENCES archive_files(id),
                        file_revision TEXT NOT NULL,
                        page_count INTEGER,
                        scanned_at TEXT NOT NULL,
                        error TEXT
                    );
                    CREATE INDEX pdf_metadata_pages
                        ON pdf_metadata(page_count DESC);
                    """
                )
                version = 2
            if version < 3:
                connection.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS catalog_corrections (
                        set_id INTEGER PRIMARY KEY REFERENCES sets(id),
                        run_id TEXT NOT NULL,
                        entity_key TEXT NOT NULL,
                        corrected_title TEXT,
                        corrected_theme TEXT,
                        corrected_subtheme TEXT,
                        applied_at TEXT NOT NULL
                    );
                    """
                )
                version = 3
            if version < 4:
                connection.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS duplicate_review_decisions (
                        group_id TEXT PRIMARY KEY,
                        group_fingerprint TEXT NOT NULL,
                        decision TEXT NOT NULL CHECK(
                            decision IN (
                                'keep', 'not_duplicates', 'needs_review'
                            )
                        ),
                        selected_sha256 TEXT,
                        updated_at TEXT NOT NULL,
                        CHECK(
                            (decision='keep' AND selected_sha256 IS NOT NULL)
                            OR
                            (decision!='keep' AND selected_sha256 IS NULL)
                        )
                    );
                    """
                )
                version = 4
            if version < 5:
                rows = connection.execute(
                    "SELECT id, set_number FROM sets"
                ).fetchall()
                connection.executemany(
                    "UPDATE sets SET set_number_norm=? WHERE id=?",
                    [
                        (
                            normalized_search_value(str(row["set_number"])),
                            int(row["id"]),
                        )
                        for row in rows
                    ],
                )
            connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    def query_all(
        self, sql: str, parameters: tuple[Any, ...] = ()
    ) -> list[dict[str, Any]]:
        with self.connect() as connection:
            return [dict(row) for row in connection.execute(sql, parameters)]

    def query_one(
        self, sql: str, parameters: tuple[Any, ...] = ()
    ) -> dict[str, Any] | None:
        with self.connect() as connection:
            row = connection.execute(sql, parameters).fetchone()
            return dict(row) if row else None

    def backup(self, destination: Path) -> None:
        destination.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as source:
            target = sqlite3.connect(destination)
            try:
                source.backup(target)
                result = target.execute("PRAGMA quick_check").fetchone()[0]
                if result != "ok":
                    raise RuntimeError(f"Backup validation failed: {result}")
            finally:
                target.close()

    def get_state(self, key: str, default: Any = None) -> Any:
        row = self.query_one("SELECT value FROM scan_state WHERE key=?", (key,))
        return json.loads(row["value"]) if row else default

    def set_state(self, key: str, value: Any) -> None:
        with self.transaction() as connection:
            connection.execute(
                """
                INSERT INTO scan_state(key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value
                """,
                (key, json.dumps(value)),
            )


def utc_now() -> str:
    return datetime.now(UTC).isoformat()
