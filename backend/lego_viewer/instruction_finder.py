from __future__ import annotations

import html
import json
import os
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .instruction_sources import (
    CallableProvider,
    ManualSearchProvider,
    ProviderManifest,
    ProviderRegistry,
    ScopedHttpClient,
    SourceQuery,
    enrich_source,
    quoted_search,
)


BRICKPDF_URL = "https://brickpdf.com"
IA_SEARCH_URL = "https://archive.org/advancedsearch.php"
IA_METADATA_URL = "https://archive.org/metadata/{identifier}"
LEGO_CATALOG_SEARCH_URL = (
    "https://services.slingshot.lego.com/api/v4/"
    "lego_historic_product_read/_search"
)
# The x-api-key LEGO's public building-instructions page sends. It is read
# from the environment so no key is stored in source; LEGO discovery is
# skipped when it is not set.
LEGO_CATALOG_API_KEY_ENV = "LEGO_CATALOG_API_KEY"
SET_NUMBER_PATTERN = re.compile(r"^[A-Za-z0-9-]{1,32}$")
DISCOVERY_CACHE_VERSION = 3


def _validate_request_url(
    url: str,
    allowed_hosts: frozenset[str],
) -> None:
    parsed = urllib.parse.urlparse(url)
    if (
        parsed.scheme != "https"
        or parsed.hostname is None
        or parsed.hostname.casefold() not in allowed_hosts
    ):
        raise ValueError(
            "Instruction provider redirect used an unapproved host."
        )


class _RestrictedRedirectHandler(urllib.request.HTTPRedirectHandler):
    def __init__(self, allowed_hosts: frozenset[str] | None):
        super().__init__()
        self.allowed_hosts = allowed_hosts

    def redirect_request(
        self,
        request,
        file_pointer,
        code,
        message,
        headers,
        new_url,
    ):
        if self.allowed_hosts is not None:
            _validate_request_url(
                urllib.parse.urljoin(request.full_url, new_url),
                self.allowed_hosts,
            )
        return super().redirect_request(
            request,
            file_pointer,
            code,
            message,
            headers,
            new_url,
        )


class InstructionFinder:
    def __init__(self, archive_root: Path, cache_path: Path):
        self.archive_root = archive_root
        self.cache_path = cache_path
        self._lock = threading.RLock()
        self.registry = ProviderRegistry(
            [
                CallableProvider(
                    ProviderManifest(
                        provider_id="brickpdf",
                        display_name="BrickPDF public index",
                        source_kind="indexed_official",
                        automation="confirmation_required",
                        allowed_hosts=frozenset({"www.lego.com"}),
                        request_hosts=frozenset(
                            {"brickpdf.com", "www.brickpdf.com"}
                        ),
                        cache_hours=24,
                    ),
                    lambda set_number, client: self._discover_brickpdf(
                        set_number,
                        client,
                    ),
                    self._read,
                    self._json,
                ),
                CallableProvider(
                    ProviderManifest(
                        provider_id="lego_historic",
                        display_name="LEGO public historic catalog",
                        source_kind="official",
                        automation="confirmation_required",
                        allowed_hosts=frozenset({"www.lego.com"}),
                        request_hosts=frozenset(
                            {"services.slingshot.lego.com"}
                        ),
                        cache_hours=24,
                    ),
                    lambda set_number, client: self._discover_lego(
                        set_number,
                        client,
                    ),
                    self._read,
                    self._json,
                ),
                CallableProvider(
                    ProviderManifest(
                        provider_id="internet_archive",
                        display_name="Internet Archive",
                        source_kind="archival_scan",
                        automation="confirmation_required",
                        allowed_hosts=frozenset({"archive.org"}),
                        request_hosts=frozenset({"archive.org"}),
                        cache_hours=24,
                    ),
                    lambda set_number, client: self._discover_archive(
                        set_number,
                        client,
                    ),
                    self._read,
                    self._json,
                ),
                ManualSearchProvider(
                    ProviderManifest(
                        provider_id="brickset",
                        display_name="Search Brickset instructions",
                        source_kind="indexed_official",
                        automation="manual_only",
                        allowed_hosts=frozenset({"brickset.com"}),
                        request_hosts=frozenset(),
                        cache_hours=24,
                    ),
                    lambda query: (
                        "https://brickset.com/sets/"
                        f"{urllib.parse.quote(query.primary_number)}-1"
                    ),
                    (
                        "Brickset indexes official LEGO instruction links. "
                        "Confirm that any PDF resolves to LEGO.com."
                    ),
                ),
                ManualSearchProvider(
                    ProviderManifest(
                        provider_id="rebrickable",
                        display_name="Search Rebrickable instructions",
                        source_kind="indexed_official",
                        automation="manual_only",
                        allowed_hosts=frozenset({"rebrickable.com"}),
                        request_hosts=frozenset(),
                        cache_hours=24,
                    ),
                    lambda query: (
                        "https://rebrickable.com/sets/"
                        f"{urllib.parse.quote(query.primary_number)}-1/"
                    ),
                    (
                        "Rebrickable may index official or contributed "
                        "instructions. Review the destination before use."
                    ),
                ),
                ManualSearchProvider(
                    ProviderManifest(
                        provider_id="peeron",
                        display_name="Open Peeron scan library",
                        source_kind="fan_scan",
                        automation="manual_only",
                        allowed_hosts=frozenset({"www.peeron.com"}),
                        request_hosts=frozenset(),
                        cache_hours=24,
                    ),
                    lambda query: (
                        "http://www.peeron.com/scans/"
                        f"{urllib.parse.quote(query.primary_number)}-1/"
                    ),
                    (
                        "Peeron requires a user account for unrestricted "
                        "scan access and must not be crawled automatically. "
                        "Its scan endpoint is HTTP-only, so no clickable link "
                        "is provided and credentials should not be submitted."
                    ),
                    actionable=False,
                ),
                ManualSearchProvider(
                    ProviderManifest(
                        provider_id="brickshelf",
                        display_name="Browse Brickshelf scans",
                        source_kind="fan_scan",
                        automation="manual_only",
                        allowed_hosts=frozenset({"brickshelf.com"}),
                        request_hosts=frozenset(),
                        cache_hours=24,
                    ),
                    lambda _query: "https://brickshelf.com/scans/",
                    "Browse the community scan library manually.",
                ),
                ManualSearchProvider(
                    ProviderManifest(
                        provider_id="worldbricks",
                        display_name="Search Worldbricks",
                        source_kind="fan_scan",
                        automation="manual_only",
                        allowed_hosts=frozenset({"www.worldbricks.com"}),
                        request_hosts=frozenset(),
                        cache_hours=24,
                    ),
                    lambda _query: "https://www.worldbricks.com/en/",
                    (
                        "Worldbricks is an unofficial archive. Confirm the "
                        "set identity and file provenance manually."
                    ),
                ),
                ManualSearchProvider(
                    ProviderManifest(
                        provider_id="brickinstructions",
                        display_name="Search BrickInstructions",
                        source_kind="fan_scan",
                        automation="manual_only",
                        allowed_hosts=frozenset(
                            {"lego.brickinstructions.com"}
                        ),
                        request_hosts=frozenset(),
                        cache_hours=24,
                    ),
                    lambda _query: (
                        "https://lego.brickinstructions.com/search.php"
                    ),
                    (
                        "Use the site's set-number search. Automated search "
                        "is not used because it requires a scripted POST."
                    ),
                ),
                ManualSearchProvider(
                    ProviderManifest(
                        provider_id="lego_customer_service",
                        display_name="Search LEGO Customer Service",
                        source_kind="manual_search",
                        automation="manual_only",
                        allowed_hosts=frozenset({"www.lego.com"}),
                        request_hosts=frozenset(),
                        cache_hours=24,
                    ),
                    lambda query: (
                        "https://www.lego.com/en-us/service/"
                        "building-instructions/"
                        f"{quoted_search(query.primary_number)}"
                    ),
                    (
                        "Use LEGO's official search or contact support for "
                        "instructions that are not publicly indexed."
                    ),
                ),
            ]
        )

    def find(
        self,
        set_numbers: list[str],
        known_urls: list[str] | None = None,
        *,
        set_name: str = "",
        year: int | None = None,
        refresh: bool = False,
    ) -> dict[str, Any]:
        candidates = [
            value
            for value in dict.fromkeys(set_numbers)
            if SET_NUMBER_PATTERN.fullmatch(value)
        ]
        if not candidates:
            raise ValueError("No valid catalog set number was supplied.")
        primary = candidates[0]
        query = SourceQuery(tuple(candidates), set_name, year)
        normalized_known_urls = sorted(
            {
                value
                for value in known_urls or []
                if self._valid_lego_pdf(value)
            }
        )
        cached = self._read_cache().get(primary)
        if (
            cached
            and not refresh
            and self._cache_matches(
                cached,
                query,
                normalized_known_urls,
            )
            and self._is_fresh(
                str(cached.get("checked_at") or ""),
                float(cached.get("cache_hours") or 6),
            )
        ):
            return {**cached, "cached": True}

        sources = self._known_sources(candidates, normalized_known_urls)
        known_manifest = ProviderManifest(
            provider_id="cached_evidence",
            display_name="Cached catalog evidence",
            source_kind="official",
            automation="confirmation_required",
            allowed_hosts=frozenset({"www.lego.com"}),
            request_hosts=frozenset(),
            cache_hours=24,
        )
        sources = [
            enrich_source(source, known_manifest, primary)
            for source in sources
        ]
        checked = ["cached catalog evidence"]
        issues = []
        automated = [
            provider
            for provider in self.registry.providers
            if provider.manifest.automation != "manual_only"
        ]
        manual = [
            provider
            for provider in self.registry.providers
            if provider.manifest.automation == "manual_only"
        ]
        provider_order = {
            provider.manifest.provider_id: index
            for index, provider in enumerate(automated)
        }
        outcomes = []
        with ThreadPoolExecutor(
            max_workers=max(
                1,
                min(
                    8,
                    sum(
                        len(query.set_numbers)
                        for _item in automated
                    ),
                ),
            ),
            thread_name_prefix="instruction-source",
        ) as executor:
            futures = {
                executor.submit(
                    provider.discover_set_number,
                    set_number,
                ): (provider, alias_index, set_number)
                for provider in automated
                for alias_index, set_number in enumerate(query.set_numbers)
            }
            for future in as_completed(futures):
                provider, alias_index, set_number = futures[future]
                try:
                    outcomes.append(
                        (
                            provider_order[
                                provider.manifest.provider_id
                            ],
                            alias_index,
                            provider,
                            future.result(),
                            None,
                            set_number,
                        )
                    )
                except (
                    TimeoutError,
                    urllib.error.HTTPError,
                    urllib.error.URLError,
                    ValueError,
                ) as error:
                    outcomes.append(
                        (
                            provider_order[
                                provider.manifest.provider_id
                            ],
                            alias_index,
                            provider,
                            [],
                            error,
                            set_number,
                        )
                    )
        for (
            _provider_index,
            _alias_index,
            provider,
            provider_sources,
            error,
            set_number,
        ) in sorted(outcomes, key=lambda item: (item[0], item[1])):
            if provider.manifest.display_name not in checked:
                checked.append(provider.manifest.display_name)
            sources.extend(provider_sources)
            if error is not None:
                issues.append(
                    {
                        "provider_id": provider.manifest.provider_id,
                        "provider_name": provider.manifest.display_name,
                        "matched_set_number": set_number,
                        "code": self._issue_code(error),
                        "message": str(error),
                        "retryable": self._retryable(error),
                    }
                )
        manual_actions = [
            action
            for provider in manual
            for action in provider.discover(query)
        ]
        direct_sources = self._deduplicate(sources)
        status = (
            "partial"
            if issues
            else ("found" if direct_sources else "not_found")
        )
        cache_hours = 15 / 60 if issues else (24 if direct_sources else 6)

        result = {
            "set_number": primary,
            "status": status,
            "sources": direct_sources,
            "manual_actions": manual_actions,
            "checked_sources": list(dict.fromkeys(checked)),
            "checked_at": datetime.now(UTC).isoformat(),
            "issues": issues,
            "errors": [
                f"{issue['provider_name']}: {issue['message']}"
                for issue in issues
            ],
            "cached": False,
            "cache_version": DISCOVERY_CACHE_VERSION,
            "cache_hours": cache_hours,
            "policy_version": self.registry.policy_version,
            "query": {
                "set_numbers": list(query.set_numbers),
                "set_name": query.set_name,
                "year": query.year,
                "known_urls": normalized_known_urls,
            },
        }
        with self._lock:
            cache = self._read_cache_unlocked()
            cache[primary] = result
            self._write_cache_unlocked(cache)
        return result

    def _known_sources(
        self,
        set_numbers: list[str],
        known_urls: list[str],
    ) -> list[dict[str, Any]]:
        sources = [
            self._official_source(url, "canonical completeness catalog")
            for url in known_urls
            if self._valid_lego_pdf(url)
        ]
        reports = self.archive_root / "_organization" / "reports"
        for name in (
            "missing_set_source_triage.jsonl",
            "missing_instruction_probe.jsonl",
        ):
            path = reports / name
            if not path.is_file():
                continue
            for line in path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                row = json.loads(line)
                if str(row.get("set_number")) not in set_numbers:
                    continue
                for item in row.get("official_files", []):
                    url = str(item.get("url") or "")
                    if self._valid_lego_pdf(url):
                        sources.append(
                            self._official_source(
                                url,
                                str(
                                    item.get("discovery_source")
                                    or name
                                ),
                                declared_size=int(
                                    item.get("declared_size") or 0
                                ),
                            )
                        )
        return sources

    def _discover_brickpdf(
        self,
        set_number: str,
        client: ScopedHttpClient,
    ) -> list[dict[str, Any]]:
        query = urllib.parse.urlencode({"q": set_number})
        search = client.json(f"{BRICKPDF_URL}/api/search?{query}")
        matches = [
            row
            for row in search.get("results", [])
            if str(row.get("set_num", "")).split("-", 1)[0]
            == set_number
        ]
        if not matches:
            return []
        result = matches[0]
        page = urllib.parse.urljoin(
            BRICKPDF_URL,
            str(result["url"]),
        ).rstrip("/") + "/download"
        text = client.read(page).decode("utf-8", errors="replace")
        match = re.search(
            r'"contentUrl"\s*:\s*"([^"]+\.pdf)"',
            text,
            flags=re.IGNORECASE,
        )
        if match is None:
            return []
        url = html.unescape(match.group(1)).replace("\\/", "/")
        if not self._valid_lego_pdf(url):
            return []
        return [
            self._official_source(
                url,
                "brickpdf_public_index",
            )
        ]

    def _discover_lego(
        self,
        set_number: str,
        client: ScopedHttpClient,
    ) -> list[dict[str, Any]]:
        api_key = os.environ.get(LEGO_CATALOG_API_KEY_ENV, "").strip()
        if not api_key:
            return []
        payload = {
            "_source": ["product_versions"],
            "from": 0,
            "size": 1,
            "query": {
                "bool": {
                    "must": [{"term": {"product_number": set_number}}],
                    "should": [],
                    "filter": [],
                }
            },
        }
        response = client.json(
            LEGO_CATALOG_SEARCH_URL,
            method="POST",
            headers={"x-api-key": api_key},
            payload=payload,
        )
        hits = response.get("hits", {}).get("hits", [])
        if not hits:
            return []
        sources = []
        for version in hits[0].get("_source", {}).get(
            "product_versions",
            [],
        ):
            for instruction in version.get("building_instructions", []):
                if instruction.get("type") != "product.bi.core":
                    continue
                file_data = instruction.get("file", {})
                url = str(file_data.get("url") or "")
                if self._valid_lego_pdf(url):
                    sources.append(
                        self._official_source(
                            url,
                            "lego_public_catalog",
                            declared_size=int(file_data.get("size") or 0),
                        )
                    )
        return sources

    def _discover_archive(
        self,
        set_number: str,
        client: ScopedHttpClient,
    ) -> list[dict[str, Any]]:
        identifier = f"lego-building-instructions-{set_number}"
        identifiers = [identifier]
        try:
            metadata = client.json(
                IA_METADATA_URL.format(
                    identifier=urllib.parse.quote(identifier, safe="")
                )
            )
        except urllib.error.HTTPError as error:
            if error.code == 404:
                metadata = {}
            else:
                raise
        if not metadata.get("metadata"):
            identifiers = self._search_archive(set_number, client)
        else:
            identifiers = [identifier]
        sources = []
        for candidate_identifier in identifiers[:10]:
            if candidate_identifier == identifier and metadata:
                candidate_metadata = metadata
            else:
                candidate_metadata = client.json(
                    IA_METADATA_URL.format(
                        identifier=urllib.parse.quote(
                            candidate_identifier,
                            safe="",
                        )
                    )
                )
            if not self._archive_item_matches(
                candidate_metadata,
                set_number,
            ):
                continue
            pdf_rows = [
                row
                for row in candidate_metadata.get("files", [])
                if row.get("source") == "original"
                and str(row.get("name") or "").casefold().endswith(".pdf")
            ]
            exact_item = candidate_identifier == identifier
            for row in pdf_rows:
                name = str(row.get("name") or "")
                if (
                    not exact_item
                    and not self._archive_file_matches(row, set_number)
                ):
                    continue
                sources.append(
                    {
                        "source": "internet_archive",
                        "label": "Internet Archive instruction PDF",
                        "file_name": Path(name).name,
                        "url": (
                            "https://archive.org/download/"
                            f"{urllib.parse.quote(candidate_identifier, safe='')}/"
                            f"{urllib.parse.quote(name, safe='/')}"
                        ),
                        "declared_size": int(row.get("size") or 0),
                        "discovery_source": (
                            "internet_archive_exact_item"
                            if candidate_identifier == identifier
                            else "internet_archive_metadata_search"
                        ),
                        "evidence_url": (
                            "https://archive.org/details/"
                            + urllib.parse.quote(
                                candidate_identifier,
                                safe="",
                            )
                        ),
                    }
                )
        return sources

    def _search_archive(
        self,
        set_number: str,
        client: ScopedHttpClient,
    ) -> list[str]:
        query = (
            f'identifier:"lego-building-instructions-{set_number}" OR '
            f'(identifier:*{set_number}* AND '
            "(title:lego OR identifier:worldbricks*))"
        )
        parameters = urllib.parse.urlencode(
            {
                "q": query,
                "fl[]": ["identifier", "title"],
                "rows": "10",
                "page": "1",
                "output": "json",
            },
            doseq=True,
        )
        payload = client.json(f"{IA_SEARCH_URL}?{parameters}")
        return [
            str(row["identifier"])
            for row in payload.get("response", {}).get("docs", [])
            if row.get("identifier")
        ]

    @staticmethod
    def _archive_item_matches(
        metadata: dict[str, Any],
        set_number: str,
    ) -> bool:
        item = metadata.get("metadata") or {}
        searchable = " ".join(
            [
                str(item.get("identifier") or ""),
                str(item.get("title") or ""),
                *[
                    str(row.get("name") or "")
                    for row in metadata.get("files", [])
                ],
            ]
        )
        return re.search(
            rf"(?<![A-Za-z0-9]){re.escape(set_number)}"
            r"(?![A-Za-z0-9])",
            searchable,
            flags=re.IGNORECASE,
        ) is not None

    @staticmethod
    def _archive_file_matches(
        row: dict[str, Any],
        set_number: str,
    ) -> bool:
        return re.search(
            rf"(?<![A-Za-z0-9]){re.escape(set_number)}"
            r"(?![A-Za-z0-9])",
            str(row.get("name") or ""),
            flags=re.IGNORECASE,
        ) is not None

    def _official_source(
        self,
        url: str,
        discovery_source: str,
        *,
        declared_size: int = 0,
    ) -> dict[str, Any]:
        return {
            "source": "lego_public_cdn",
            "label": "Official LEGO instruction PDF",
            "file_name": Path(urllib.parse.urlparse(url).path).name,
            "url": url,
            "declared_size": declared_size,
            "discovery_source": discovery_source,
        }

    @staticmethod
    def _valid_lego_pdf(url: str) -> bool:
        parsed = urllib.parse.urlparse(url)
        return (
            parsed.scheme == "https"
            and parsed.netloc.casefold() == "www.lego.com"
            and parsed.path.startswith("/cdn/")
            and parsed.path.casefold().endswith(".pdf")
        )

    @staticmethod
    def _deduplicate(
        sources: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        source_rank = {
            "official": 0,
            "indexed_official": 1,
            "archival_scan": 2,
            "fan_scan": 3,
            "reconstructed": 4,
            "manual_search": 5,
        }
        ordered = sorted(
            sources,
            key=lambda source: (
                source_rank.get(str(source.get("source_kind")), 99),
                str(source.get("provider_id") or ""),
                str(source.get("url") or ""),
            ),
        )
        unique = {}
        for source in ordered:
            unique.setdefault(str(source["url"]), source)
        return list(unique.values())

    def _read(
        self,
        url: str,
        *,
        method: str = "GET",
        headers: dict[str, str] | None = None,
        data: bytes | None = None,
        allowed_hosts: frozenset[str] | None = None,
    ) -> bytes:
        request = urllib.request.Request(
            url,
            method=method,
            data=data,
            headers={
                "User-Agent": (
                    "LegoInstructionsViewer/1.0 "
                    "(local personal archive)"
                ),
                **(headers or {}),
            },
        )
        opener = urllib.request.build_opener(
            _RestrictedRedirectHandler(allowed_hosts)
        )
        with opener.open(request, timeout=20) as response:
            if allowed_hosts is not None:
                _validate_request_url(response.geturl(), allowed_hosts)
            return response.read(4 * 1024 * 1024)

    def _json(
        self,
        url: str,
        *,
        method: str = "GET",
        headers: dict[str, str] | None = None,
        payload: object | None = None,
        allowed_hosts: frozenset[str] | None = None,
    ) -> dict[str, Any]:
        data = None
        request_headers = dict(headers or {})
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            request_headers["Content-Type"] = "application/json"
        value = json.loads(
            self._read(
                url,
                method=method,
                headers=request_headers,
                data=data,
                allowed_hosts=allowed_hosts,
            )
        )
        if not isinstance(value, dict):
            raise ValueError("Instruction source returned invalid JSON.")
        return value

    def _read_cache(self) -> dict[str, Any]:
        with self._lock:
            return self._read_cache_unlocked()

    def _read_cache_unlocked(self) -> dict[str, Any]:
        if not self.cache_path.is_file():
            return {}
        value = json.loads(self.cache_path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}

    def _cache_matches(
        self,
        cached: dict[str, Any],
        query: SourceQuery,
        known_urls: list[str],
    ) -> bool:
        cached_query = cached.get("query") or {}
        return (
            cached.get("cache_version") == DISCOVERY_CACHE_VERSION
            and cached.get("policy_version") == self.registry.policy_version
            and cached_query.get("set_numbers") == list(query.set_numbers)
            and cached_query.get("set_name") == query.set_name
            and cached_query.get("year") == query.year
            and cached_query.get("known_urls") == known_urls
        )

    def _write_cache_unlocked(self, value: dict[str, Any]) -> None:
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.cache_path.with_suffix(".json.tmp")
        temporary.write_text(
            json.dumps(value, indent=2, ensure_ascii=True) + "\n",
            encoding="utf-8",
        )
        temporary.replace(self.cache_path)

    @staticmethod
    def _is_fresh(value: str, hours: float) -> bool:
        try:
            checked_at = datetime.fromisoformat(value)
        except ValueError:
            return False
        return datetime.now(UTC) - checked_at < timedelta(hours=hours)

    @staticmethod
    def _issue_code(error: Exception) -> str:
        if isinstance(error, TimeoutError):
            return "timeout"
        if isinstance(error, urllib.error.HTTPError):
            if error.code == 429:
                return "rate_limited"
            return "unavailable"
        if isinstance(error, urllib.error.URLError):
            return "unavailable"
        return "invalid_response"

    @staticmethod
    def _retryable(error: Exception) -> bool:
        return not (
            isinstance(error, urllib.error.HTTPError)
            and 400 <= error.code < 500
            and error.code != 429
        )
