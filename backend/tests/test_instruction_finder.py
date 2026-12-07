from __future__ import annotations

import urllib.error
import urllib.request
from pathlib import Path

from lego_viewer.instruction_finder import (
    InstructionFinder,
    _RestrictedRedirectHandler,
)
from lego_viewer.instruction_sources import (
    ProviderManifest,
    ScopedHttpClient,
    enrich_source,
)


def _client(finder: InstructionFinder) -> ScopedHttpClient:
    return ScopedHttpClient(
        frozenset({"archive.org"}),
        finder._read,
        finder._json,
    )


def _disable_automatic_providers(finder: InstructionFinder) -> None:
    for provider in finder.registry.providers[:3]:
        provider.discover_set_number = lambda _set_number: []


def test_known_official_instruction_is_ranked_first(
    tmp_path: Path,
) -> None:
    finder = InstructionFinder(
        tmp_path,
        tmp_path / "instruction-discovery.json",
    )

    _disable_automatic_providers(finder)
    result = finder.find(
        ["6195"],
        [
            (
                "https://www.lego.com/cdn/product-assets/"
                "product.bi.core.pdf/6195.pdf"
            )
        ],
    )
    assert result["status"] == "found"
    assert result["sources"][0]["file_name"] == "6195.pdf"
    assert result["sources"][0]["provider_id"] == "cached_evidence"
    assert result["manual_actions"]


def test_archive_discovery_returns_only_original_pdfs(
    tmp_path: Path,
) -> None:
    finder = InstructionFinder(
        tmp_path,
        tmp_path / "instruction-discovery.json",
    )
    finder._json = lambda _url, **_kwargs: {
        "metadata": {"identifier": "lego-building-instructions-6195"},
        "files": [
            {
                "name": "instructions/6195.pdf",
                "source": "original",
                "size": "1234",
            },
            {
                "name": "6195_thumb.jpg",
                "source": "derivative",
                "size": "100",
            },
        ],
    }
    sources = finder._discover_archive("6195", _client(finder))
    assert len(sources) == 1
    assert sources[0]["file_name"] == "6195.pdf"
    assert sources[0]["declared_size"] == 1234
    assert sources[0]["url"].endswith(
        "/instructions/6195.pdf"
    )


def test_fresh_result_cache_avoids_repeating_discovery(
    tmp_path: Path,
) -> None:
    finder = InstructionFinder(
        tmp_path,
        tmp_path / "instruction-discovery.json",
    )
    _disable_automatic_providers(finder)
    first = finder.find(["6195"])

    def unexpected(_set_number):
        raise AssertionError("Fresh cache should prevent another search.")

    finder.registry.providers[0].discover_set_number = unexpected
    second = finder.find(["6195"])
    assert first["status"] == "not_found"
    assert second["status"] == "not_found"
    assert second["cached"] is True


def test_scoped_client_rejects_unapproved_host() -> None:
    client = ScopedHttpClient(
        frozenset({"archive.org"}),
        lambda _url, **_kwargs: b"",
        lambda _url, **_kwargs: {},
    )
    try:
        client.json("https://example.com/metadata")
    except ValueError as error:
        assert "unapproved request host" in str(error)
    else:
        raise AssertionError("Unapproved provider request was accepted.")


def test_redirect_handler_rejects_unapproved_host() -> None:
    handler = _RestrictedRedirectHandler(frozenset({"archive.org"}))
    request = urllib.request.Request("https://archive.org/metadata/6195")
    try:
        handler.redirect_request(
            request,
            None,
            302,
            "Found",
            {},
            "https://example.com/private",
        )
    except ValueError as error:
        assert "unapproved host" in str(error)
    else:
        raise AssertionError("Unapproved redirect was accepted.")


def test_archive_search_rejects_unrelated_item(
    tmp_path: Path,
) -> None:
    finder = InstructionFinder(
        tmp_path,
        tmp_path / "instruction-discovery.json",
    )
    responses = iter(
        [
            {},
            {
                "response": {
                    "docs": [{"identifier": "unrelated-lego-item"}]
                }
            },
            {
                "metadata": {
                    "identifier": "unrelated-lego-item",
                    "title": "LEGO set 61950",
                },
                "files": [
                    {
                        "name": "61950.pdf",
                        "source": "original",
                    }
                ],
            },
        ]
    )
    finder._json = lambda _url, **_kwargs: next(responses)
    assert finder._discover_archive("6195", _client(finder)) == []


def test_archive_search_filters_unrelated_original_pdfs(
    tmp_path: Path,
) -> None:
    finder = InstructionFinder(
        tmp_path,
        tmp_path / "instruction-discovery.json",
    )
    responses = iter(
        [
            {},
            {
                "response": {
                    "docs": [{"identifier": "lego-scan-bundle"}]
                }
            },
            {
                "metadata": {
                    "identifier": "lego-scan-bundle",
                    "title": "LEGO set 6195 scans",
                },
                "files": [
                    {"name": "6195.pdf", "source": "original"},
                    {"name": "9999.pdf", "source": "original"},
                ],
            },
        ]
    )
    finder._json = lambda _url, **_kwargs: next(responses)
    sources = finder._discover_archive("6195", _client(finder))
    assert [item["file_name"] for item in sources] == ["6195.pdf"]


def test_archive_search_rejects_sole_unrelated_pdf(
    tmp_path: Path,
) -> None:
    finder = InstructionFinder(
        tmp_path,
        tmp_path / "instruction-discovery.json",
    )
    responses = iter(
        [
            {},
            {
                "response": {
                    "docs": [{"identifier": "lego-scan-bundle"}]
                }
            },
            {
                "metadata": {
                    "identifier": "lego-scan-bundle",
                    "title": "LEGO scan bundle",
                },
                "files": [
                    {"name": "covers/6195.jpg", "source": "original"},
                    {"name": "9999.pdf", "source": "original"},
                ],
            },
        ]
    )
    finder._json = lambda _url, **_kwargs: next(responses)
    assert finder._discover_archive("6195", _client(finder)) == []


def test_cache_identity_includes_known_urls(tmp_path: Path) -> None:
    finder = InstructionFinder(
        tmp_path,
        tmp_path / "instruction-discovery.json",
    )
    _disable_automatic_providers(finder)
    first = finder.find(["6195"])
    second = finder.find(
        ["6195"],
        [
            (
                "https://www.lego.com/cdn/product-assets/"
                "product.bi.core.pdf/6195.pdf"
            )
        ],
    )
    assert first["status"] == "not_found"
    assert second["status"] == "found"
    assert second["cached"] is False


def test_partial_result_cache_retains_fractional_duration(
    tmp_path: Path,
) -> None:
    finder = InstructionFinder(
        tmp_path,
        tmp_path / "instruction-discovery.json",
    )
    _disable_automatic_providers(finder)

    def unavailable(_set_number):
        raise urllib.error.URLError("temporary outage")

    finder.registry.providers[0].discover_set_number = unavailable
    first = finder.find(["6195"])

    def unexpected(_set_number):
        raise AssertionError("Partial result cache should still be fresh.")

    finder.registry.providers[0].discover_set_number = unexpected
    second = finder.find(["6195"])
    assert first["status"] == "partial"
    assert second["cached"] is True


def test_alias_failure_preserves_successful_provider_result(
    tmp_path: Path,
) -> None:
    finder = InstructionFinder(
        tmp_path,
        tmp_path / "instruction-discovery.json",
    )
    finder.registry.providers[1].discover_set_number = lambda _value: []
    finder.registry.providers[2].discover_set_number = lambda _value: []

    def discover(set_number: str, _client: ScopedHttpClient):
        if set_number == "6195":
            return [
                finder._official_source(
                    (
                        "https://www.lego.com/cdn/product-assets/"
                        "product.bi.core.pdf/6195.pdf"
                    ),
                    "test",
                )
            ]
        raise urllib.error.URLError("alias unavailable")

    finder._discover_brickpdf = discover
    result = finder.find(["6195", "6195-1"])
    assert result["status"] == "partial"
    assert len(result["sources"]) == 1
    assert result["sources"][0]["matched_set_number"] == "6195"


def test_http_candidate_is_blocked() -> None:
    manifest = ProviderManifest(
        provider_id="test",
        display_name="Test",
        source_kind="fan_scan",
        automation="confirmation_required",
        allowed_hosts=frozenset({"example.com"}),
        request_hosts=frozenset(),
        cache_hours=1,
    )
    source = enrich_source(
        {
            "url": "http://example.com/6195.pdf",
            "file_name": "6195.pdf",
        },
        manifest,
        "6195",
    )
    assert source["download_eligibility"] == "blocked"
