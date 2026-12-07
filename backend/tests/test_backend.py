from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image

from lego_viewer.app import (
    RfcFileResponse,
    create_app,
    search_condition,
    search_order,
)
from lego_viewer.content import confined_path
from lego_viewer.database import SCHEMA_VERSION, Database
from lego_viewer.indexer import ArchiveIndexer
from lego_viewer.media_catalog import MediaCatalog
from lego_viewer.paths import AppPaths


def test_search_condition_requires_every_term_across_metadata() -> None:
    condition, parameters = search_condition(
        "black sea",
        set_number="s.set_number_norm",
        fields=["s.title", "parent.name", "t.name"],
    )
    assert condition is not None
    assert condition.count(" AND ") == 1
    assert parameters == [
        "%black%",
        "%black%",
        "%black%",
        "%black%",
        "%sea%",
        "%sea%",
        "%sea%",
        "%sea%",
    ]


def test_search_order_prioritizes_exact_number_and_name() -> None:
    order, parameters = search_order(
        "Black Seas",
        set_number="s.set_number_norm",
        title="s.title",
    )
    assert order.startswith("CASE")
    assert parameters[:3] == [
        "blackseas",
        "black seas",
        "black seas%",
    ]


def test_search_endpoints_execute_production_sql(tmp_path: Path) -> None:
    viewer_root = tmp_path / "_viewer"
    archive_root = tmp_path / "archive"
    static_dir = viewer_root / "frontend_dist"
    (static_dir / "assets").mkdir(parents=True)
    (static_dir / "index.html").write_text(
        "<div id='root'></div>",
        encoding="utf-8",
    )
    paths = AppPaths(
        viewer_root=viewer_root,
        archive_root=archive_root,
        data_dir=viewer_root / "data",
        cache_dir=viewer_root / "cache",
        backups_dir=viewer_root / "backups",
        static_dir=static_dir,
    )
    paths.ensure_writable_dirs()
    app = create_app(paths)
    timestamp = "2026-10-05T00:00:00+00:00"
    with app.state.database.transaction() as connection:
        root_id = ArchiveIndexer._upsert_theme(
            connection,
            None,
            "Aquazone",
            "Aquazone",
        )
        ArchiveIndexer._upsert_theme(
            connection,
            None,
            "Empty Theme",
            "Empty Theme",
        )
        child_id = ArchiveIndexer._upsert_theme(
            connection,
            root_id,
            "Aquanauts",
            r"Aquazone\Aquanauts",
        )
        ArchiveIndexer._upsert_set(
            connection,
            child_id,
            r"Aquazone\Aquanauts\6145 - Crystal Crawler",
            "6145",
            "\u00c9cole \u6771\u4eac - Crystal Crawler",
            timestamp,
        )
        unicode_set_id = ArchiveIndexer._upsert_set(
            connection,
            child_id,
            "Aquazone\\Aquanauts\\\u212a1 - Kelvin Explorer",
            "\u212a1",
            "Kelvin Explorer",
            timestamp,
        )
        assert connection.execute(
            "SELECT set_number_norm FROM sets WHERE id=?",
            (unicode_set_id,),
        ).fetchone()[0] == "k1"
    client = TestClient(app)
    themes = client.get("/api/themes", params={"query": "aquanauts"})
    assert themes.status_code == 200
    assert themes.json()[0]["name"] == "Aquazone"
    subthemes = client.get(
        f"/api/themes/{root_id}/subthemes",
        params={"query": "crystal aquazone"},
    )
    assert subthemes.status_code == 200
    assert subthemes.json()[0]["name"] == "Aquanauts"
    sets = client.get(
        "/api/sets",
        params={"query": "61-45 aquanauts"},
    )
    assert sets.status_code == 200
    assert sets.json()["total"] == 1
    assert sets.json()["items"][0]["set_number"] == "6145"
    unicode_title = client.get(
        "/api/sets",
        params={"query": "\u00c9COLE aquazone"},
    )
    assert unicode_title.status_code == 200
    assert unicode_title.json()["items"][0]["set_number"] == "6145"
    unicode_only_title = client.get(
        "/api/sets",
        params={"query": "\u6771\u4eac"},
    )
    assert unicode_only_title.status_code == 200
    assert unicode_only_title.json()["items"][0]["set_number"] == "6145"
    unicode_number = client.get(
        "/api/sets",
        params={"query": "\u212a1"},
    )
    assert unicode_number.status_code == 200
    assert unicode_number.json()["items"][0]["set_number"] == "\u212a1"
    punctuation_only = client.get(
        "/api/sets",
        params={"query": "-"},
    )
    assert punctuation_only.status_code == 200
    assert punctuation_only.json()["total"] == 0
    null_search = client.get(
        "/api/themes",
        params={"query": "none"},
    )
    assert null_search.status_code == 200
    assert null_search.json() == []
    with app.state.database.connect() as connection:
        folded_null = connection.execute(
            "SELECT CASEFOLD(NULL), CASEFOLD(NULL) LIKE '%none%'"
        ).fetchone()
    assert tuple(folded_null) == (None, None)


def test_database_schema_includes_duplicate_review_decisions(
    tmp_path: Path,
) -> None:
    database = Database(tmp_path / "viewer.sqlite3")
    with database.connect() as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == (
            SCHEMA_VERSION
        )
        assert connection.execute(
            """
            SELECT name FROM sqlite_master
            WHERE type='table' AND name='duplicate_review_decisions'
            """
        ).fetchone()


def test_set_detail_reports_last_read_booklet_and_bookmarks_rename(
    tmp_path: Path,
) -> None:
    viewer_root = tmp_path / "_viewer"
    static_dir = viewer_root / "frontend_dist"
    (static_dir / "assets").mkdir(parents=True)
    (static_dir / "index.html").write_text("<div id='root'></div>", encoding="utf-8")
    paths = AppPaths(
        viewer_root=viewer_root,
        archive_root=tmp_path / "archive",
        data_dir=viewer_root / "data",
        cache_dir=viewer_root / "cache",
        backups_dir=viewer_root / "backups",
        static_dir=static_dir,
    )
    paths.ensure_writable_dirs()
    app = create_app(paths)
    timestamp = "2026-12-07T00:00:00+00:00"
    with app.state.database.transaction() as connection:
        root_id = ArchiveIndexer._upsert_theme(connection, None, "Town", "Town")
        child_id = ArchiveIndexer._upsert_theme(
            connection, root_id, "_General", r"Town\_General"
        )
        set_id = ArchiveIndexer._upsert_set(
            connection,
            child_id,
            r"Town\_General\6399 - Airport Shuttle",
            "6399",
            "Airport Shuttle",
            timestamp,
        )
        booklet_ids = []
        for ordinal, name in enumerate(["book1.pdf", "book2.pdf"]):
            cursor = connection.execute(
                """
                INSERT INTO archive_files(
                    set_id, kind, rel_path, display_name, ordinal,
                    size_bytes, mtime_ns, revision, last_verified_at
                ) VALUES (?, 'booklet', ?, ?, ?, 10, 1, ?, ?)
                """,
                (
                    set_id,
                    rf"Town\_General\6399 - Airport Shuttle\{name}",
                    name,
                    ordinal,
                    f"rev-{ordinal}",
                    timestamp,
                ),
            )
            booklet_ids.append(cursor.lastrowid)
    client = TestClient(app)
    assert client.get(f"/api/sets/{set_id}").json()["last_booklet_id"] is None

    saved = client.put(
        f"/api/booklets/{booklet_ids[1]}/reading-state",
        json={"page_number": 3, "file_revision": "rev-1"},
    )
    assert saved.status_code == 204
    assert client.get(f"/api/sets/{set_id}").json()["last_booklet_id"] == (
        booklet_ids[1]
    )

    bookmark = client.post(
        f"/api/booklets/{booklet_ids[0]}/bookmarks",
        json={"page_number": 4, "label": "Page 4"},
    ).json()
    renamed = client.put(
        f"/api/bookmarks/{bookmark['id']}",
        json={"page_number": 4, "label": "Wing assembly"},
    )
    assert renamed.status_code == 200
    assert renamed.json()["label"] == "Wing assembly"
    assert client.put(
        "/api/bookmarks/999999",
        json={"page_number": 1, "label": "Missing"},
    ).status_code == 404


def test_last_viewed_set_survives_database_reopen(tmp_path: Path) -> None:
    path = tmp_path / "viewer.sqlite3"
    Database(path).set_state(
        "last_viewed_set",
        {"set_number": "21000", "view_mode": "all"},
    )
    assert Database(path).get_state("last_viewed_set") == {
        "set_number": "21000",
        "view_mode": "all",
    }


def test_missing_set_instruction_discovery_uses_catalog_identity(
    tmp_path: Path,
) -> None:
    viewer_root = tmp_path / "_viewer"
    archive_root = tmp_path / "archive"
    static_dir = viewer_root / "frontend_dist"
    (static_dir / "assets").mkdir(parents=True)
    (static_dir / "index.html").write_text(
        "<div id='root'></div>",
        encoding="utf-8",
    )
    reports = archive_root / "_organization" / "reports"
    reports.mkdir(parents=True)
    (reports / "completeness_report.json").write_text(
        json.dumps(
            {
                "report_version": 1,
                "totals": {},
                "sets": [
                    {
                        "set_number": "6195",
                        "equivalent_set_numbers": ["6195-1"],
                        "set_name": "Neptune Discovery Lab",
                        "theme": "Aquazone",
                        "subtheme": "Aquanauts",
                        "eligibility": "expected",
                        "eligibility_reason": "conventional_set",
                        "local_status": "missing",
                        "status_reason": "not_present_locally",
                        "official_check_status": "not_checked",
                        "year": 1995,
                        "num_parts": 508,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    paths = AppPaths(
        viewer_root=viewer_root,
        archive_root=archive_root,
        data_dir=viewer_root / "data",
        cache_dir=viewer_root / "cache",
        backups_dir=viewer_root / "backups",
        static_dir=static_dir,
    )
    paths.ensure_writable_dirs()
    app = create_app(paths)
    requested = {}

    class Finder:
        def find(
            self,
            set_numbers,
            known_urls,
            *,
            set_name="",
            year=None,
            refresh=False,
        ):
            requested.update(
                {
                    "set_numbers": set_numbers,
                    "known_urls": known_urls,
                    "set_name": set_name,
                    "year": year,
                    "refresh": refresh,
                }
            )
            return {
                "set_number": "6195",
                "status": "found",
                "sources": [],
                "manual_actions": [],
                "checked_sources": [],
                "checked_at": "2026-10-08T00:00:00+00:00",
                "issues": [],
                "errors": [],
                "cached": False,
            }

    app.state.instruction_finder = Finder()
    client = TestClient(app)
    response = client.post(
        "/api/completeness/sets/-1/discover-instructions"
    )
    assert response.status_code == 200
    assert requested == {
        "set_numbers": ["6195", "6195-1"],
        "known_urls": [],
        "set_name": "Neptune Discovery Lab",
        "year": 1995,
        "refresh": False,
    }


def test_confined_path_accepts_archive_file(tmp_path: Path) -> None:
    file_path = tmp_path / "Theme" / "book.pdf"
    file_path.parent.mkdir()
    file_path.write_bytes(b"%PDF-1.7")
    assert confined_path(tmp_path, r"Theme\book.pdf") == file_path.resolve()


def test_confined_path_rejects_escape(tmp_path: Path) -> None:
    outside = tmp_path.parent / "outside.pdf"
    outside.write_bytes(b"%PDF-1.7")
    try:
        with pytest.raises(HTTPException) as error:
            confined_path(tmp_path, r"..\outside.pdf")
        assert error.value.status_code == 403
    finally:
        outside.unlink(missing_ok=True)


def test_rfc_file_response_uses_standard_unsatisfied_range(
    tmp_path: Path,
) -> None:
    file_path = tmp_path / "book.pdf"
    file_path.write_bytes(b"%PDF-1.7")
    messages = []

    async def receive():
        return {"type": "http.disconnect"}

    async def send(message):
        messages.append(message)

    response = RfcFileResponse(file_path, media_type="application/pdf")
    asyncio.run(
        response(
            {
                "type": "http",
                "method": "GET",
                "headers": [(b"range", b"bytes=99-100")],
                "extensions": {},
            },
            receive,
            send,
        )
    )

    start = next(
        message
        for message in messages
        if message["type"] == "http.response.start"
    )
    assert start["status"] == 416
    assert (b"content-range", b"bytes */8") in start["headers"]


def test_catalog_correction_survives_archive_reindex(tmp_path: Path) -> None:
    database = Database(tmp_path / "viewer.sqlite3")
    timestamp = "2026-10-04T00:00:00+00:00"
    with database.transaction() as connection:
        theme_id = ArchiveIndexer._upsert_theme(
            connection,
            None,
            "Space",
            "Space",
        )
        subtheme_id = ArchiveIndexer._upsert_theme(
            connection,
            theme_id,
            "Blacktron",
            r"Space\Blacktron",
        )
        corrected_theme_id = ArchiveIndexer._upsert_theme(
            connection,
            None,
            "Space Systems",
            "Space Systems",
        )
        corrected_subtheme_id = ArchiveIndexer._upsert_theme(
            connection,
            corrected_theme_id,
            "Blacktron I",
            r"Space Systems\Blacktron I",
        )
        set_id = ArchiveIndexer._upsert_set(
            connection,
            subtheme_id,
            r"Space\Blacktron\1234 - Alpha_Beta",
            "1234",
            "Alpha_Beta",
            timestamp,
        )
        connection.execute(
            """
            INSERT INTO catalog_corrections(
                set_id, run_id, entity_key, corrected_title,
                corrected_theme, corrected_subtheme, applied_at
            ) VALUES (?, 'accuracy-test', '1234-1', 'Alpha & Beta',
                'Space Systems', 'Blacktron I', ?)
            """,
            (set_id, timestamp),
        )
        connection.execute(
            "UPDATE sets SET title='Alpha & Beta' WHERE id=?",
            (set_id,),
        )
        connection.execute(
            "UPDATE sets SET theme_id=? WHERE id=?",
            (corrected_subtheme_id, set_id),
        )
        ArchiveIndexer._upsert_set(
            connection,
            subtheme_id,
            r"Space\Blacktron\1234 - Alpha_Beta",
            "1234",
            "Alpha_Beta",
            timestamp,
        )
    row = database.query_one(
        "SELECT title, theme_id FROM sets WHERE id=?",
        (set_id,),
    )
    assert row == {
        "title": "Alpha & Beta",
        "theme_id": corrected_subtheme_id,
    }


def test_catalog_correction_follows_renamed_set_folder(
    tmp_path: Path,
) -> None:
    database = Database(tmp_path / "viewer.sqlite3")
    timestamp = "2026-10-04T00:00:00+00:00"
    with database.transaction() as connection:
        source_root = ArchiveIndexer._upsert_theme(
            connection,
            None,
            "Official Catalog",
            "Official Catalog",
        )
        source_theme = ArchiveIndexer._upsert_theme(
            connection,
            source_root,
            "_Unmapped",
            r"Official Catalog\_Unmapped",
        )
        target_root = ArchiveIndexer._upsert_theme(
            connection,
            None,
            "Bionicle",
            "Bionicle",
        )
        target_theme = ArchiveIndexer._upsert_theme(
            connection,
            target_root,
            "_General",
            r"Bionicle\_General",
        )
        original_id = ArchiveIndexer._upsert_set(
            connection,
            source_theme,
            r"Official Catalog\_Unmapped\65409 - 65409",
            "65409",
            "65409",
            timestamp,
        )
        connection.execute(
            """
            INSERT INTO catalog_corrections(
                set_id, run_id, entity_key, corrected_title,
                corrected_theme, corrected_subtheme, applied_at
            ) VALUES (?, 'official-test', '65409', 'Test Set',
                'Bionicle', '_General', ?)
            """,
            (original_id, timestamp),
        )
        connection.execute(
            "UPDATE sets SET theme_id=?, title='Test Set' WHERE id=?",
            (target_theme, original_id),
        )
        renamed_id = ArchiveIndexer._upsert_set(
            connection,
            source_theme,
            r"Official Catalog\_Unmapped\65409 - Renamed",
            "65409",
            "Renamed",
            timestamp,
        )
    row = database.query_one(
        """
        SELECT s.theme_id, s.title, cc.set_id AS correction_set_id
        FROM sets s
        LEFT JOIN catalog_corrections cc ON cc.set_id=s.id
        WHERE s.id=?
        """,
        (renamed_id,),
    )
    assert row == {
        "theme_id": target_theme,
        "title": "Test Set",
        "correction_set_id": renamed_id,
    }


def test_media_catalog_ingests_and_serves_cached_image(
    tmp_path: Path,
) -> None:
    cached = tmp_path / "cached.webp"
    Image.new("RGB", (20, 12), (0, 120, 255)).save(cached, format="WEBP")
    catalog = MediaCatalog(
        tmp_path / "data" / "media.sqlite3",
        tmp_path / "media",
    )
    managed = catalog.ingest_cached_image(
        "100-1",
        "https://cdn.rebrickable.com/example.webp",
        cached,
        source_kind="rebrickable",
        role="product",
        priority=90,
    )
    assert managed.is_file()
    assets = catalog.assets("100-1")
    assert len(assets) == 1
    assert catalog.summary() == {
        "images": 1,
        "sets_with_images": 1,
    }
    assert catalog.asset_path(assets[0]["id"]) == managed.resolve()
    assert catalog.representative_path("100-1") == managed.resolve()


def test_media_catalog_skips_missing_top_representative(
    tmp_path: Path,
) -> None:
    catalog = MediaCatalog(
        tmp_path / "data" / "media.sqlite3",
        tmp_path / "media",
    )
    lower = tmp_path / "lower.webp"
    Image.new("RGB", (10, 10), (0, 255, 0)).save(lower, format="WEBP")
    lower_path = catalog.ingest_cached_image(
        "200-1",
        "https://example.test/lower.webp",
        lower,
        source_kind="test",
        role="gallery",
        priority=50,
    )
    higher = tmp_path / "higher.webp"
    Image.new("RGB", (10, 10), (255, 0, 0)).save(higher, format="WEBP")
    higher_path = catalog.ingest_cached_image(
        "200-1",
        "https://example.test/higher.webp",
        higher,
        source_kind="test",
        role="product",
        priority=100,
    )
    higher_path.unlink()
    assert catalog.representative_path("200-1") == lower_path.resolve()
    assert catalog.representative_availability(["200-1"]) == {
        "200-1": True
    }


def test_media_catalog_reuses_better_same_set_near_duplicate(
    tmp_path: Path,
) -> None:
    catalog = MediaCatalog(
        tmp_path / "data" / "media.sqlite3",
        tmp_path / "media",
    )
    large = tmp_path / "large.webp"
    Image.new("RGB", (200, 120), (220, 20, 40)).save(
        large,
        format="WEBP",
    )
    large_path = catalog.ingest_cached_image(
        "300-1",
        "https://example.test/large.webp",
        large,
        source_kind="test",
        role="product",
        priority=90,
    )
    small = tmp_path / "small.webp"
    Image.new("RGB", (100, 60), (220, 20, 40)).save(
        small,
        format="WEBP",
    )
    reused = catalog.ingest_cached_image(
        "300-1",
        "https://example.test/small.webp",
        small,
        source_kind="second-source",
        role="gallery",
        priority=40,
    )
    assert reused == large_path
    with sqlite3.connect(catalog.database_path) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM blobs"
        ).fetchone()[0] == 1
        rows = connection.execute(
            """
            SELECT source_locator, source_sha256, blob_sha256
            FROM assets ORDER BY source_locator
            """
        ).fetchall()
    assert len(rows) == 2
    assert {row[2] for row in rows} == {large_path.stem}
    assert rows[0][1] != rows[1][1]


def test_media_catalog_keeps_unrelated_same_set_image(
    tmp_path: Path,
) -> None:
    catalog = MediaCatalog(
        tmp_path / "data" / "media.sqlite3",
        tmp_path / "media",
    )
    first = tmp_path / "first.webp"
    Image.new("RGB", (100, 60), (220, 20, 40)).save(
        first,
        format="WEBP",
    )
    catalog.ingest_cached_image(
        "400-1",
        "https://example.test/first.webp",
        first,
        source_kind="test",
        role="product",
        priority=90,
    )
    second = tmp_path / "second.webp"
    Image.new("RGB", (100, 60), (20, 40, 220)).save(
        second,
        format="WEBP",
    )
    catalog.ingest_cached_image(
        "400-1",
        "https://example.test/second.webp",
        second,
        source_kind="test",
        role="gallery",
        priority=40,
    )
    with sqlite3.connect(catalog.database_path) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM blobs"
        ).fetchone()[0] == 2
