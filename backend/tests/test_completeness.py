from __future__ import annotations

import json
from pathlib import Path

from lego_viewer.completeness import CompletenessCatalog


def write_report(path: Path) -> None:
    path.write_text(
        json.dumps(
            {
                "report_version": 1,
                "created_at": "2026-10-03T00:00:00+00:00",
                "totals": {
                    "expected_sets": 7,
                    "available_sets": 1,
                    "missing_sets": 6,
                },
                "sets": [
                    {
                        "set_number": "6145",
                        "set_name": "Crystal Crawler",
                        "theme": "Aquazone",
                        "subtheme": "Aquanauts",
                        "year": 1996,
                        "num_parts": 96,
                        "eligibility": "expected",
                        "local_status": "available",
                        "status_reason": "valid_local_pdf",
                        "official_check_status": "not_checked",
                        "equivalent_set_numbers": ["1728"],
                    },
                    {
                        "set_number": "6195",
                        "set_name": "Neptune Discovery Lab",
                        "theme": "Aquazone",
                        "subtheme": "Aquanauts",
                        "year": 1995,
                        "num_parts": 509,
                        "eligibility": "expected",
                        "local_status": "missing",
                        "status_reason": "not_present_locally",
                        "official_check_status": "not_checked",
                        "equivalent_set_numbers": [],
                    },
                    {
                        "set_number": "497",
                        "set_name": "Galaxy Explorer",
                        "theme": "Space",
                        "subtheme": "Classic Space",
                        "year": 1979,
                        "num_parts": 342,
                        "eligibility": "review_only",
                        "eligibility_reason": "special_identifier",
                        "local_status": "not_applicable",
                        "status_reason": "review_only",
                        "official_check_status": "not_checked",
                        "equivalent_set_numbers": [],
                    },
                    {
                        "set_number": "45835",
                        "set_name": (
                            "\u00c9cole \u6771\u4eac - Future Edition"
                        ),
                        "theme": "Official Catalog",
                        "subtheme": "_Unmapped",
                        "year": 2026,
                        "num_parts": None,
                        "eligibility": "expected",
                        "local_status": "download_available",
                        "status_reason": (
                            "official_catalog_instructions_available"
                        ),
                        "official_check_status": "download_available",
                        "equivalent_set_numbers": [],
                        "record_source": "lego_official_catalog",
                        "official_themes": [],
                        "official_instruction_count": 2,
                        "official_instruction_urls": [
                            "https://example.test/one.pdf",
                            "https://example.test/two.pdf",
                        ],
                    },
                    {
                        "set_number": "1299",
                        "set_name": "1299",
                        "theme": "Official Catalog",
                        "subtheme": "Creator",
                        "year": 2000,
                        "num_parts": 0,
                        "eligibility": "review_only",
                        "eligibility_reason": (
                            "insufficient_evidence_to_distinguish_set_from_product"
                        ),
                        "local_status": "not_applicable",
                        "status_reason": (
                            "insufficient_evidence_to_distinguish_set_from_product"
                        ),
                        "official_check_status": "no_pdf",
                        "equivalent_set_numbers": [],
                        "record_source": "lego_official_catalog",
                        "official_themes": ["Creator"],
                        "official_instruction_count": 0,
                        "official_instruction_urls": [],
                        "official_classification": "needs_review",
                        "official_classification_confidence": "low",
                        "official_classification_evidence": [
                            "official_themes:1",
                        ],
                    },
                ],
            }
        ),
        encoding="utf-8",
    )


def test_catalog_exposes_missing_and_review_stubs(tmp_path: Path) -> None:
    report = tmp_path / "completeness_report.json"
    write_report(report)
    catalog = CompletenessCatalog(report)

    assert catalog.status()["missing_sets"] == 6
    assert catalog.status()["catalog_review_sets"] == 2
    themes = catalog.themes()
    assert [row["name"] for row in themes] == [
        "Aquazone",
        "Official Catalog",
        "Space",
    ]
    theme_ids = {row["name"]: row["id"] for row in themes}
    subthemes = catalog.subthemes(theme_ids["Aquazone"])
    assert len(subthemes) == 1
    assert subthemes[0]["name"] == "Aquanauts"
    filtered_themes = catalog.themes(query="Neptune")
    assert filtered_themes == [
        {
            **next(row for row in themes if row["name"] == "Aquazone"),
            "set_count": 1,
        }
    ]
    assert catalog.subthemes(
        theme_ids["Aquazone"],
        query="Neptune",
    )[0]["set_count"] == 1
    result = catalog.sets(
        theme_id=theme_ids["Aquazone"],
        subtheme_id=subthemes[0]["id"],
        query="Neptune",
    )
    assert result["total"] == 1
    assert result["items"][0]["set_number"] == "6195"
    assert result["items"][0]["id"] < 0
    category_search = catalog.sets(query="classic space")
    assert category_search["total"] == 1
    assert category_search["items"][0]["set_number"] == "497"
    theme_search = catalog.sets(query="aquanauts")
    assert [row["set_number"] for row in theme_search["items"]] == ["6195"]
    cross_field_search = catalog.sets(query="neptune aquanauts")
    assert cross_field_search["total"] == 1
    assert cross_field_search["items"][0]["set_number"] == "6195"
    punctuated_number = catalog.sets(query="61-95")
    assert punctuated_number["total"] == 1
    assert punctuated_number["items"][0]["set_number"] == "6195"
    assert catalog.sets(query="-")["total"] == 0
    unicode_title = catalog.sets(query="\u00c9COLE")
    assert unicode_title["total"] == 1
    assert unicode_title["items"][0]["set_number"] == "45835"
    unicode_only_title = catalog.sets(query="\u6771\u4eac")
    assert unicode_only_title["total"] == 1
    assert unicode_only_title["items"][0]["set_number"] == "45835"
    original_theme_name = themes[0]["name"]
    themes[0]["name"] = "Mutated by caller"
    assert catalog.themes()[0]["name"] == original_theme_name
    original_subtheme_name = subthemes[0]["name"]
    subthemes[0]["name"] = "Mutated by caller"
    assert (
        catalog.subthemes(theme_ids["Aquazone"])[0]["name"]
        == original_subtheme_name
    )
    original_title = catalog.set_detail(result["items"][0]["id"])["title"]
    result["items"][0]["title"] = "Mutated by caller"
    assert catalog.set_detail(result["items"][0]["id"])["title"] == original_title
    review = catalog.sets(theme_id=theme_ids["Space"])
    assert review["total"] == 1
    assert review["items"][0]["set_number"] == "497"
    assert review["items"][0]["availability"] == "catalog_review"
    assert (
        review["items"][0]["availability_reason"]
        == "special_identifier"
    )
    official = catalog.sets(query="45835")
    assert official["total"] == 1
    assert official["items"][0]["record_source"] == "lego_official_catalog"
    assert official["items"][0]["official_instruction_count"] == 2
    official_review = catalog.sets(query="1299")
    assert official_review["total"] == 1
    assert official_review["items"][0]["availability"] == "catalog_review"
    assert (
        official_review["items"][0]["official_classification"]
        == "needs_review"
    )
