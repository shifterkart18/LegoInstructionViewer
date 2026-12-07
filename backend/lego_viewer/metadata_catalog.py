from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any


class MetadataCatalog:
    def __init__(self, database_path: Path) -> None:
        self.database_path = database_path

    def available(self) -> bool:
        return self.database_path.is_file()

    def connect(self) -> sqlite3.Connection:
        if not self.available():
            raise FileNotFoundError("Rich metadata database is not available.")
        uri = f"file:{self.database_path.as_posix()}?mode=ro"
        connection = sqlite3.connect(
            uri,
            uri=True,
            timeout=15,
            check_same_thread=False,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
        connection.execute("PRAGMA busy_timeout=15000")
        return connection

    def status(self) -> dict[str, Any]:
        if not self.available():
            return {"available": False}
        with self.connect() as connection:
            metadata = {
                row["key"]: row["value"]
                for row in connection.execute(
                    "SELECT key, value FROM metadata"
                )
            }
            counts = connection.execute(
                """
                SELECT
                    (SELECT COUNT(*) FROM sets) AS sets,
                    (SELECT COUNT(*) FROM parts) AS parts,
                    (SELECT COUNT(*) FROM minifigs) AS minifigs,
                    (SELECT COUNT(*) FROM inventory_parts) AS inventory_parts
                """
            ).fetchone()
        return {
            "available": True,
            "database_size_bytes": self.database_path.stat().st_size,
            **metadata,
            **dict(counts),
        }

    def resolve_set_num(self, set_number: str) -> str | None:
        candidate = set_number.strip()
        if not candidate:
            return None
        with self.connect() as connection:
            exact = connection.execute(
                "SELECT set_num FROM sets WHERE set_num=?",
                (candidate,),
            ).fetchone()
            if exact:
                return str(exact["set_num"])
            row = connection.execute(
                """
                SELECT set_num
                FROM sets
                WHERE set_num LIKE ? ESCAPE '!'
                ORDER BY
                    CASE WHEN set_num=? THEN 0 ELSE 1 END,
                    year DESC,
                    set_num
                LIMIT 1
                """,
                (f"{self._escape_like(candidate)}-%", f"{candidate}-1"),
            ).fetchone()
            return str(row["set_num"]) if row else None

    def set_summary(self, set_number: str) -> dict[str, Any] | None:
        set_num = self.resolve_set_num(set_number)
        if not set_num:
            return None
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT s.set_num, s.name, s.year, s.num_parts, s.img_url,
                    s.theme_id, i.id AS inventory_id, i.version
                FROM sets s
                LEFT JOIN inventories i ON i.id=(
                    SELECT latest.id
                    FROM inventories latest
                    WHERE latest.set_num=s.set_num
                    ORDER BY latest.version DESC, latest.id DESC
                    LIMIT 1
                )
                WHERE s.set_num=?
                """,
                (set_num,),
            ).fetchone()
            if not row:
                return None
            result = dict(row)
            result["theme_path"] = self._theme_path(
                connection,
                int(row["theme_id"]),
            )
            inventory_id = row["inventory_id"]
            if inventory_id is None:
                result["inventory"] = None
                result["palette"] = []
                result["minifigures"] = []
                return result
            result["inventory"] = dict(
                connection.execute(
                    """
                    SELECT
                        COUNT(DISTINCT part_num || char(0) || color_id)
                            AS unique_parts,
                        COALESCE(SUM(quantity), 0) AS total_parts,
                        COUNT(DISTINCT color_id) AS color_count,
                        COALESCE(SUM(CASE WHEN is_spare=1
                            THEN quantity ELSE 0 END), 0) AS spare_parts
                    FROM inventory_parts
                    WHERE inventory_id=?
                    """,
                    (inventory_id,),
                ).fetchone()
            )
            result["palette"] = [
                dict(item)
                for item in connection.execute(
                    """
                    SELECT c.id, c.name, c.rgb, c.is_trans,
                        SUM(ip.quantity) AS quantity
                    FROM inventory_parts ip
                    JOIN colors c ON c.id=ip.color_id
                    WHERE ip.inventory_id=? AND ip.is_spare=0
                    GROUP BY c.id
                    ORDER BY quantity DESC, c.name
                    LIMIT 16
                    """,
                    (inventory_id,),
                )
            ]
            result["minifigures"] = self._minifigures(
                connection,
                int(inventory_id),
            )
            return result

    def inventory_parts(
        self,
        set_number: str,
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, Any] | None:
        set_num = self.resolve_set_num(set_number)
        if not set_num:
            return None
        with self.connect() as connection:
            inventory = self._latest_inventory(connection, set_num)
            if not inventory:
                return {"set_num": set_num, "items": [], "total": 0}
            inventory_id = int(inventory["id"])
            total = connection.execute(
                """
                SELECT COUNT(*) AS count
                FROM inventory_parts
                WHERE inventory_id=?
                """,
                (inventory_id,),
            ).fetchone()["count"]
            rows = connection.execute(
                """
                SELECT ip.part_num, p.name, pc.name AS category,
                    ip.color_id, c.name AS color_name, c.rgb,
                    c.is_trans, ip.quantity, ip.is_spare, ip.img_url
                FROM inventory_parts ip
                JOIN parts p ON p.part_num=ip.part_num
                JOIN part_categories pc ON pc.id=p.part_cat_id
                JOIN colors c ON c.id=ip.color_id
                WHERE ip.inventory_id=?
                ORDER BY ip.is_spare, pc.name, p.name, c.name
                LIMIT ? OFFSET ?
                """,
                (inventory_id, limit, offset),
            )
            return {
                "set_num": set_num,
                "inventory_id": inventory_id,
                "items": [dict(row) for row in rows],
                "total": int(total),
            }

    def rankings(
        self,
        ranking: str,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        order_by = {
            "largest": "num_parts DESC, year, set_num",
            "oldest": "year, set_num",
            "newest": "year DESC, set_num",
        }.get(ranking)
        if not order_by:
            raise ValueError("Unknown metadata ranking.")
        with self.connect() as connection:
            return [
                dict(row)
                for row in connection.execute(
                    f"""
                    SELECT set_num, name, year, num_parts, img_url
                    FROM sets
                    WHERE num_parts > 0
                    ORDER BY {order_by}
                    LIMIT ?
                    """,
                    (limit,),
                )
            ]

    def image_source(
        self,
        kind: str,
        identifier: str,
        color_id: int | None = None,
    ) -> str | None:
        with self.connect() as connection:
            if kind == "set":
                set_num = self.resolve_set_num(identifier)
                if not set_num:
                    return None
                row = connection.execute(
                    "SELECT img_url FROM sets WHERE set_num=?",
                    (set_num,),
                ).fetchone()
            elif kind == "minifig":
                row = connection.execute(
                    "SELECT img_url FROM minifigs WHERE fig_num=?",
                    (identifier,),
                ).fetchone()
            elif kind == "part" and color_id is not None:
                row = connection.execute(
                    """
                    SELECT img_url FROM inventory_parts
                    WHERE part_num=? AND color_id=? AND img_url IS NOT NULL
                    LIMIT 1
                    """,
                    (identifier, color_id),
                ).fetchone()
            else:
                return None
            return str(row["img_url"]) if row and row["img_url"] else None

    def image_availability(
        self,
        set_numbers: list[str],
    ) -> dict[str, bool]:
        result = {number: False for number in set_numbers}
        if not set_numbers or not self.available():
            return result
        with self.connect() as connection:
            for number in set_numbers:
                exact = connection.execute(
                    """
                    SELECT img_url FROM sets
                    WHERE set_num=?
                    """,
                    (number,),
                ).fetchone()
                row = exact or connection.execute(
                    """
                    SELECT img_url FROM sets
                    WHERE set_num LIKE ? ESCAPE '!'
                    ORDER BY
                        CASE WHEN set_num=? THEN 0 ELSE 1 END,
                        year DESC,
                        set_num
                    LIMIT 1
                    """,
                    (
                        f"{self._escape_like(number)}-%",
                        f"{number}-1",
                    ),
                ).fetchone()
                result[number] = bool(row and row["img_url"])
        return result

    @staticmethod
    def _escape_like(value: str) -> str:
        return value.replace("!", "!!").replace("%", "!%").replace("_", "!_")

    @staticmethod
    def _latest_inventory(
        connection: sqlite3.Connection,
        set_num: str,
    ) -> sqlite3.Row | None:
        return connection.execute(
            """
            SELECT id, version FROM inventories
            WHERE set_num=?
            ORDER BY version DESC, id DESC
            LIMIT 1
            """,
            (set_num,),
        ).fetchone()

    @staticmethod
    def _theme_path(
        connection: sqlite3.Connection,
        theme_id: int,
    ) -> list[dict[str, Any]]:
        path = []
        current_id: int | None = theme_id
        while current_id is not None:
            row = connection.execute(
                "SELECT id, name, parent_id FROM themes WHERE id=?",
                (current_id,),
            ).fetchone()
            if not row:
                break
            path.append({"id": row["id"], "name": row["name"]})
            current_id = row["parent_id"]
        path.reverse()
        return path

    @staticmethod
    def _minifigures(
        connection: sqlite3.Connection,
        inventory_id: int,
    ) -> list[dict[str, Any]]:
        return [
            dict(row)
            for row in connection.execute(
                """
                SELECT m.fig_num, m.name, m.num_parts, m.img_url,
                    im.quantity
                FROM inventory_minifigs im
                JOIN minifigs m ON m.fig_num=im.fig_num
                WHERE im.inventory_id=?
                ORDER BY m.name
                """,
                (inventory_id,),
            )
        ]
