from __future__ import annotations

import json
from pathlib import Path

import pytest
from PIL import Image

from lego_viewer.database import Database
from lego_viewer.duplicate_review import DuplicateReviewCatalog
from lego_viewer.media_catalog import MediaCatalog


def add_managed_image(
    catalog: MediaCatalog,
    source: Path,
    set_number: str,
    color: tuple[int, int, int],
) -> tuple[str, dict[str, object]]:
    Image.new("RGB", (40, 30), color).save(source, format="WEBP")
    destination = catalog.ingest_cached_image(
        set_number,
        f"https://example.test/{source.name}",
        source,
        source_kind="test",
        role="gallery",
        priority=50,
    )
    sha256 = destination.stem
    return sha256, {
        "sha256": sha256,
        "width": 40,
        "height": 30,
        "file_size": destination.stat().st_size,
        "recommended_canonical": False,
        "source_kinds": "test",
        "source_priority": 50,
        "rel_path": str(destination.relative_to(catalog.media_root)),
    }


def write_report(
    path: Path,
    members: list[dict[str, object]],
    output_version: int = 1,
    automatic: bool = False,
    automatic_ratio: int = 2,
) -> None:
    for member in members:
        member["recommended_canonical"] = False
    members[-1]["recommended_canonical"] = True
    group = {
        "record_type": "group",
        "group_id": "group-1",
        "canonical_sha256": members[-1]["sha256"],
        "members": members,
        "evidence": [],
        "recommendation_basis": ["pixel_count"],
    }
    if automatic:
        group["evidence"] = [{"association_scope": "same_set"}]
        group["automatic_decision"] = {
            "decision": "keep",
            "selected_sha256": members[-1]["sha256"],
            "reason": "resolution_dominated",
            "low_resolution_pixel_limit": 25_000,
            "minimum_pixel_ratio": automatic_ratio,
        }
    records = [
        {
            "record_type": "manifest",
            "output_version": output_version,
            "group_count": 1,
            "accepted_pair_count": 1,
        },
        group,
    ]
    path.write_text(
        "\n".join(json.dumps(record) for record in records) + "\n",
        encoding="utf-8",
    )


@pytest.mark.parametrize("output_version", [1, 2])
def test_duplicate_review_accepts_supported_report_versions(
    tmp_path: Path,
    output_version: int,
) -> None:
    database = Database(tmp_path / "viewer.sqlite3")
    media = MediaCatalog(tmp_path / "media.sqlite3", tmp_path / "media")
    _, first = add_managed_image(
        media,
        tmp_path / "first.webp",
        "100-1",
        (255, 0, 0),
    )
    _, second = add_managed_image(
        media,
        tmp_path / "second.webp",
        "200-1",
        (250, 0, 0),
    )
    report = tmp_path / "near_duplicate_review.jsonl"
    write_report(report, [first, second], output_version)

    assert DuplicateReviewCatalog(report, database, media).status()[
        "available"
    ] is True


def test_duplicate_review_records_reversible_keep_decision(
    tmp_path: Path,
) -> None:
    database = Database(tmp_path / "viewer.sqlite3")
    media = MediaCatalog(tmp_path / "media.sqlite3", tmp_path / "media")
    first_hash, first = add_managed_image(
        media,
        tmp_path / "first.webp",
        "100-1",
        (255, 0, 0),
    )
    second_hash, second = add_managed_image(
        media,
        tmp_path / "second.webp",
        "200-1",
        (250, 0, 0),
    )
    report = tmp_path / "near_duplicate_review.jsonl"
    write_report(report, [first, second])
    review = DuplicateReviewCatalog(report, database, media)

    assert review.status()["unreviewed"] == 1
    group = review.group("group-1")
    assert group is not None
    assert group["members"][0]["associations"][0]["set_number"] == "100-1"

    saved = review.save_decision("group-1", "keep", first_hash)
    assert saved["decision"] == "keep"
    assert saved["selected_sha256"] == first_hash
    assert review.status()["reviewed"] == 1
    assert review.groups("keep")["total"] == 1

    review.clear_decision("group-1")
    assert review.status()["unreviewed"] == 1

    with pytest.raises(ValueError):
        review.save_decision("group-1", "keep", "0" * 64)
    with pytest.raises(ValueError):
        review.save_decision("group-1", "not_duplicates", second_hash)


def test_automatic_resolution_decision_is_reviewed_and_reversible(
    tmp_path: Path,
) -> None:
    database = Database(tmp_path / "viewer.sqlite3")
    media = MediaCatalog(tmp_path / "media.sqlite3", tmp_path / "media")
    _, first = add_managed_image(
        media,
        tmp_path / "first.webp",
        "100-1",
        (255, 0, 0),
    )
    _, second = add_managed_image(
        media,
        tmp_path / "second.webp",
        "100-1",
        (250, 0, 0),
    )
    first["width"] = 100
    first["height"] = 100
    second["width"] = 300
    second["height"] = 300
    report = tmp_path / "near_duplicate_review.jsonl"
    write_report(report, [first, second], output_version=2, automatic=True)
    review = DuplicateReviewCatalog(report, database, media)

    assert review.status()["reviewed"] == 1
    assert review.status()["unreviewed"] == 0
    assert review.status()["automatic"] == 1
    group = review.group("group-1")
    assert group is not None
    assert group["decision"] == "keep"
    assert group["decision_source"] == "automatic"

    review.save_decision("group-1", "not_duplicates", None)
    assert review.status()["automatic"] == 0
    assert review.group("group-1")["decision_source"] == "human"

    review.clear_decision("group-1")
    assert review.status()["automatic"] == 1
    assert review.group("group-1")["decision_source"] == "automatic"


def test_automatic_resolution_decision_rejects_invalid_report(
    tmp_path: Path,
) -> None:
    database = Database(tmp_path / "viewer.sqlite3")
    media = MediaCatalog(tmp_path / "media.sqlite3", tmp_path / "media")
    _, first = add_managed_image(
        media,
        tmp_path / "first.webp",
        "100-1",
        (255, 0, 0),
    )
    _, second = add_managed_image(
        media,
        tmp_path / "second.webp",
        "100-1",
        (250, 0, 0),
    )
    report = tmp_path / "near_duplicate_review.jsonl"
    write_report(report, [first, second], output_version=2, automatic=True)

    status = DuplicateReviewCatalog(report, database, media).status()

    assert status["available"] is False
    assert "automatic decision is malformed" in status["error"]


def test_human_override_survives_automatic_report_refresh(
    tmp_path: Path,
) -> None:
    database = Database(tmp_path / "viewer.sqlite3")
    media = MediaCatalog(tmp_path / "media.sqlite3", tmp_path / "media")
    _, first = add_managed_image(
        media,
        tmp_path / "first.webp",
        "100-1",
        (255, 0, 0),
    )
    _, second = add_managed_image(
        media,
        tmp_path / "second.webp",
        "100-1",
        (250, 0, 0),
    )
    first["width"] = 100
    first["height"] = 100
    second["width"] = 300
    second["height"] = 300
    report = tmp_path / "near_duplicate_review.jsonl"
    write_report(report, [first, second], output_version=2, automatic=True)
    review = DuplicateReviewCatalog(report, database, media)
    review.save_decision("group-1", "not_duplicates", None)

    write_report(
        report,
        [first, second],
        output_version=2,
        automatic=True,
        automatic_ratio=3,
    )

    assert review.status()["not_duplicates"] == 1
    assert review.status()["automatic"] == 0
    assert review.group("group-1")["decision_source"] == "human"
    review.clear_decision("group-1")
    assert review.group("group-1")["selected_sha256"] == second["sha256"]


def test_duplicate_review_marks_changed_group_decision_stale(
    tmp_path: Path,
) -> None:
    database = Database(tmp_path / "viewer.sqlite3")
    media = MediaCatalog(tmp_path / "media.sqlite3", tmp_path / "media")
    first_hash, first = add_managed_image(
        media,
        tmp_path / "first.webp",
        "100-1",
        (255, 0, 0),
    )
    _, second = add_managed_image(
        media,
        tmp_path / "second.webp",
        "200-1",
        (250, 0, 0),
    )
    report = tmp_path / "near_duplicate_review.jsonl"
    write_report(report, [first, second])
    review = DuplicateReviewCatalog(report, database, media)
    review.save_decision("group-1", "keep", first_hash)

    _, third = add_managed_image(
        media,
        tmp_path / "third.webp",
        "300-1",
        (245, 0, 0),
    )
    write_report(report, [first, second, third])

    group = review.group("group-1")
    assert group is not None
    assert group["decision"] is None
    assert group["stale_decision"] is True
    assert review.status()["stale"] == 1


def test_duplicate_review_counts_orphaned_decision_as_stale(
    tmp_path: Path,
) -> None:
    database = Database(tmp_path / "viewer.sqlite3")
    media = MediaCatalog(tmp_path / "media.sqlite3", tmp_path / "media")
    first_hash, first = add_managed_image(
        media,
        tmp_path / "first.webp",
        "100-1",
        (255, 0, 0),
    )
    _, second = add_managed_image(
        media,
        tmp_path / "second.webp",
        "200-1",
        (250, 0, 0),
    )
    report = tmp_path / "near_duplicate_review.jsonl"
    write_report(report, [first, second])
    review = DuplicateReviewCatalog(report, database, media)
    review.save_decision("group-1", "keep", first_hash)

    records = [
        {
            "record_type": "manifest",
            "output_version": 2,
            "group_count": 1,
            "accepted_pair_count": 1,
        },
        {
            "record_type": "group",
            "group_id": "group-2",
            "canonical_sha256": second["sha256"],
            "members": [first, second],
            "evidence": [],
            "recommendation_basis": ["pixel_count"],
        },
    ]
    report.write_text(
        "\n".join(json.dumps(record) for record in records) + "\n",
        encoding="utf-8",
    )

    assert review.status()["stale"] == 1
    assert review.status()["unreviewed"] == 1
