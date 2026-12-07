from __future__ import annotations

import csv
import gzip
import hashlib
import json
import sqlite3
from pathlib import Path

from lego_viewer.metadata_import import MetadataCatalogImporter


FILES = {
    "themes.csv.gz": (["id", "name", "parent_id"], [["1", "Space", ""]]),
    "sets.csv.gz": (
        ["set_num", "name", "year", "theme_id", "num_parts", "img_url"],
        [["1234-1", "Test Set", "2000", "1", "3", "https://example/set.jpg"]],
    ),
    "colors.csv.gz": (
        ["id", "name", "rgb", "is_trans", "num_parts", "num_sets", "y1", "y2"],
        [["5", "Red", "FF0000", "f", "10", "2", "1950", "2026"]],
    ),
    "part_categories.csv.gz": (["id", "name"], [["2", "Bricks"]]),
    "parts.csv.gz": (
        ["part_num", "name", "part_cat_id", "part_material"],
        [["3001", "Brick 2 x 4", "2", "Plastic"]],
    ),
    "elements.csv.gz": (
        ["element_id", "part_num", "color_id", "design_id"],
        [["300121", "3001", "5", "3001"]],
    ),
    "inventories.csv.gz": (
        ["id", "version", "set_num"],
        [["10", "1", "1234-1"]],
    ),
    "inventory_parts.csv.gz": (
        ["inventory_id", "part_num", "color_id", "quantity", "is_spare", "img_url"],
        [["10", "3001", "5", "3", "f", "https://example/part.jpg"]],
    ),
    "inventory_sets.csv.gz": (
        ["inventory_id", "set_num", "quantity"],
        [],
    ),
    "minifigs.csv.gz": (
        ["fig_num", "name", "num_parts", "img_url"],
        [["fig-1", "Test Figure", "4", "https://example/fig.jpg"]],
    ),
    "inventory_minifigs.csv.gz": (
        ["inventory_id", "fig_num", "quantity"],
        [["10", "fig-1", "1"]],
    ),
}


def write_catalog(root: Path) -> None:
    sources = []
    for file_name, (header, rows) in FILES.items():
        path = root / file_name
        with gzip.open(path, "wt", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(header)
            writer.writerows(rows)
        sources.append(
            {
                "file_name": file_name,
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            }
        )
    (root / "sources.json").write_text(
        json.dumps(sources),
        encoding="utf-8",
    )


def test_imports_metadata_database_atomically(tmp_path: Path) -> None:
    catalog = tmp_path / "catalog"
    catalog.mkdir()
    write_catalog(catalog)
    database = tmp_path / "metadata.sqlite3"
    importer = MetadataCatalogImporter(catalog, database)

    result = importer.import_catalog()
    assert result["action"] == "imported"
    assert result["row_counts"]["inventory_parts"] == 1
    with sqlite3.connect(database) as connection:
        row = connection.execute(
            """
            SELECT s.name, p.name, c.name, ip.quantity
            FROM inventories i
            JOIN sets s ON s.set_num=i.set_num
            JOIN inventory_parts ip ON ip.inventory_id=i.id
            JOIN parts p ON p.part_num=ip.part_num
            JOIN colors c ON c.id=ip.color_id
            """
        ).fetchone()
    assert row == ("Test Set", "Brick 2 x 4", "Red", 3)
    assert importer.import_catalog()["action"] == "unchanged"
