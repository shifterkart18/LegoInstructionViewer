from __future__ import annotations

import csv
import gzip
import hashlib
import json
import logging
import os
import sqlite3
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any


LOGGER = logging.getLogger("lego_viewer.metadata_import")
SCHEMA_VERSION = 1
BATCH_SIZE = 5000


def text(value: str) -> str:
    return value.strip()


def optional_text(value: str) -> str | None:
    return value.strip() or None


def integer(value: str) -> int:
    return int(value)


def optional_integer(value: str) -> int | None:
    return int(value) if value.strip() else None


def boolean_integer(value: str) -> int:
    return int(value.strip().casefold() in {"1", "true", "t", "yes"})


TABLES: tuple[
    tuple[
        str,
        str,
        tuple[str, ...],
        tuple[Callable[[str], Any], ...],
    ],
    ...,
] = (
    (
        "themes.csv.gz",
        "themes",
        ("id", "name", "parent_id"),
        (integer, text, optional_integer),
    ),
    (
        "sets.csv.gz",
        "sets",
        ("set_num", "name", "year", "theme_id", "num_parts", "img_url"),
        (text, text, integer, integer, integer, optional_text),
    ),
    (
        "colors.csv.gz",
        "colors",
        ("id", "name", "rgb", "is_trans", "num_parts", "num_sets", "y1", "y2"),
        (
            integer,
            text,
            text,
            boolean_integer,
            integer,
            integer,
            optional_integer,
            optional_integer,
        ),
    ),
    (
        "part_categories.csv.gz",
        "part_categories",
        ("id", "name"),
        (integer, text),
    ),
    (
        "parts.csv.gz",
        "parts",
        ("part_num", "name", "part_cat_id", "part_material"),
        (text, text, integer, optional_text),
    ),
    (
        "elements.csv.gz",
        "elements",
        ("element_id", "part_num", "color_id", "design_id"),
        (text, text, integer, optional_text),
    ),
    (
        "inventories.csv.gz",
        "inventories",
        ("id", "version", "set_num"),
        (integer, integer, text),
    ),
    (
        "inventory_parts.csv.gz",
        "inventory_parts",
        ("inventory_id", "part_num", "color_id", "quantity", "is_spare", "img_url"),
        (integer, text, integer, integer, boolean_integer, optional_text),
    ),
    (
        "inventory_sets.csv.gz",
        "inventory_sets",
        ("inventory_id", "set_num", "quantity"),
        (integer, text, integer),
    ),
    (
        "minifigs.csv.gz",
        "minifigs",
        ("fig_num", "name", "num_parts", "img_url"),
        (text, text, integer, optional_text),
    ),
    (
        "inventory_minifigs.csv.gz",
        "inventory_minifigs",
        ("inventory_id", "fig_num", "quantity"),
        (integer, text, integer),
    ),
)


def catalog_fingerprint(catalog_dir: Path) -> str:
    sources_path = catalog_dir / "sources.json"
    records = json.loads(sources_path.read_text(encoding="utf-8"))
    digest = hashlib.sha256()
    for record in sorted(records, key=lambda row: str(row["file_name"])):
        digest.update(str(record["file_name"]).encode("utf-8"))
        digest.update(b"\0")
        digest.update(str(record["sha256"]).encode("ascii"))
        digest.update(b"\n")
    return digest.hexdigest()


def create_schema(connection: sqlite3.Connection) -> None:
    connection.executescript(
        """
        CREATE TABLE metadata (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE themes (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            parent_id INTEGER
        );
        CREATE TABLE sets (
            set_num TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            year INTEGER NOT NULL,
            theme_id INTEGER NOT NULL,
            num_parts INTEGER NOT NULL,
            img_url TEXT
        );
        CREATE INDEX sets_theme_year ON sets(theme_id, year);

        CREATE TABLE colors (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            rgb TEXT NOT NULL,
            is_trans INTEGER NOT NULL,
            num_parts INTEGER NOT NULL,
            num_sets INTEGER NOT NULL,
            y1 INTEGER,
            y2 INTEGER
        );
        CREATE TABLE part_categories (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL
        );
        CREATE TABLE parts (
            part_num TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            part_cat_id INTEGER NOT NULL,
            part_material TEXT
        );
        CREATE INDEX parts_category ON parts(part_cat_id);

        CREATE TABLE elements (
            element_id TEXT PRIMARY KEY,
            part_num TEXT NOT NULL,
            color_id INTEGER NOT NULL,
            design_id TEXT
        );
        CREATE INDEX elements_part_color ON elements(part_num, color_id);

        CREATE TABLE inventories (
            id INTEGER PRIMARY KEY,
            version INTEGER NOT NULL,
            set_num TEXT NOT NULL
        );
        CREATE INDEX inventories_set_version
            ON inventories(set_num, version DESC);

        CREATE TABLE inventory_parts (
            inventory_id INTEGER NOT NULL,
            part_num TEXT NOT NULL,
            color_id INTEGER NOT NULL,
            quantity INTEGER NOT NULL,
            is_spare INTEGER NOT NULL,
            img_url TEXT,
            PRIMARY KEY(inventory_id, part_num, color_id, is_spare)
        ) WITHOUT ROWID;
        CREATE INDEX inventory_parts_part
            ON inventory_parts(part_num, color_id);

        CREATE TABLE inventory_sets (
            inventory_id INTEGER NOT NULL,
            set_num TEXT NOT NULL,
            quantity INTEGER NOT NULL,
            PRIMARY KEY(inventory_id, set_num)
        ) WITHOUT ROWID;

        CREATE TABLE minifigs (
            fig_num TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            num_parts INTEGER NOT NULL,
            img_url TEXT
        );
        CREATE TABLE inventory_minifigs (
            inventory_id INTEGER NOT NULL,
            fig_num TEXT NOT NULL,
            quantity INTEGER NOT NULL,
            PRIMARY KEY(inventory_id, fig_num)
        ) WITHOUT ROWID;
        CREATE INDEX inventory_minifigs_fig
            ON inventory_minifigs(fig_num);
        """
    )
    connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")


def rows_from_gzip(
    path: Path,
    columns: tuple[str, ...],
    converters: tuple[Callable[[str], Any], ...],
) -> Iterable[tuple[Any, ...]]:
    with gzip.open(
        path,
        "rt",
        encoding="utf-8-sig",
        newline="",
    ) as handle:
        reader = csv.DictReader(handle)
        missing = [column for column in columns if column not in (reader.fieldnames or [])]
        if missing:
            raise ValueError(
                f"{path.name} is missing columns: {', '.join(missing)}"
            )
        for row in reader:
            yield tuple(
                converter(str(row[column]))
                for column, converter in zip(columns, converters, strict=True)
            )


def import_table(
    connection: sqlite3.Connection,
    catalog_dir: Path,
    file_name: str,
    table: str,
    columns: tuple[str, ...],
    converters: tuple[Callable[[str], Any], ...],
) -> int:
    path = catalog_dir / file_name
    if not path.is_file():
        raise FileNotFoundError(f"Metadata catalog file is missing: {path}")
    placeholders = ",".join("?" for _ in columns)
    sql = (
        f"INSERT INTO {table}({','.join(columns)}) "
        f"VALUES ({placeholders})"
    )
    count = 0
    batch = []
    for row in rows_from_gzip(path, columns, converters):
        batch.append(row)
        if len(batch) >= BATCH_SIZE:
            connection.executemany(sql, batch)
            count += len(batch)
            batch.clear()
    if batch:
        connection.executemany(sql, batch)
        count += len(batch)
    return count


class MetadataCatalogImporter:
    def __init__(self, catalog_dir: Path, database_path: Path) -> None:
        self.catalog_dir = catalog_dir
        self.database_path = database_path

    def import_catalog(self) -> dict[str, Any]:
        fingerprint = catalog_fingerprint(self.catalog_dir)
        if (
            self.database_path.is_file()
            and self._existing_fingerprint() == fingerprint
        ):
            return {
                "action": "unchanged",
                "fingerprint": fingerprint,
                "database_path": str(self.database_path),
            }

        temporary = self.database_path.with_suffix(".sqlite3.importing")
        temporary.unlink(missing_ok=True)
        connection = sqlite3.connect(temporary)
        counts = {}
        try:
            connection.execute("PRAGMA journal_mode=OFF")
            connection.execute("PRAGMA synchronous=OFF")
            connection.execute("PRAGMA temp_store=MEMORY")
            create_schema(connection)
            for file_name, table, columns, converters in TABLES:
                counts[table] = import_table(
                    connection,
                    self.catalog_dir,
                    file_name,
                    table,
                    columns,
                    converters,
                )
                LOGGER.info(
                    "metadata table imported table=%s rows=%d",
                    table,
                    counts[table],
                )
            connection.execute(
                "INSERT INTO metadata(key, value) VALUES (?, ?)",
                ("catalog_fingerprint", fingerprint),
            )
            connection.execute(
                "INSERT INTO metadata(key, value) VALUES (?, datetime('now'))",
                ("imported_at",),
            )
            connection.execute("ANALYZE")
            connection.commit()
            check = connection.execute("PRAGMA quick_check").fetchone()[0]
            if check != "ok":
                raise RuntimeError(f"Metadata database validation failed: {check}")
        except Exception:
            connection.close()
            temporary.unlink(missing_ok=True)
            raise
        else:
            connection.close()

        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        os.replace(temporary, self.database_path)
        return {
            "action": "imported",
            "fingerprint": fingerprint,
            "database_path": str(self.database_path),
            "database_size_bytes": self.database_path.stat().st_size,
            "row_counts": counts,
        }

    def _existing_fingerprint(self) -> str | None:
        try:
            uri = self.database_path.resolve().as_uri() + "?mode=ro"
            with sqlite3.connect(uri, uri=True) as connection:
                row = connection.execute(
                    "SELECT value FROM metadata WHERE key='catalog_fingerprint'"
                ).fetchone()
                return str(row[0]) if row else None
        except sqlite3.Error:
            return None
