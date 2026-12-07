from __future__ import annotations

import hashlib
import urllib.parse
from dataclasses import dataclass
from typing import Any, Callable, Literal, Protocol


SourceKind = Literal[
    "official",
    "indexed_official",
    "archival_scan",
    "fan_scan",
    "reconstructed",
    "manual_search",
]
AutomationPermission = Literal[
    "automatic_metadata",
    "confirmation_required",
    "manual_only",
]


@dataclass(frozen=True)
class SourceQuery:
    set_numbers: tuple[str, ...]
    set_name: str
    year: int | None

    @property
    def primary_number(self) -> str:
        return self.set_numbers[0]


@dataclass(frozen=True)
class ProviderManifest:
    provider_id: str
    display_name: str
    source_kind: SourceKind
    automation: AutomationPermission
    allowed_hosts: frozenset[str]
    request_hosts: frozenset[str]
    cache_hours: int
    policy_version: int = 1


class DiscoveryProvider(Protocol):
    manifest: ProviderManifest

    def discover(self, query: SourceQuery) -> list[dict[str, Any]]:
        ...


class CallableProvider:
    def __init__(
        self,
        manifest: ProviderManifest,
        discover: Callable[
            [str, "ScopedHttpClient"],
            list[dict[str, Any]],
        ],
        read: Callable[..., bytes],
        read_json: Callable[..., dict[str, Any]],
    ):
        self.manifest = manifest
        self._discover = discover
        self._client = ScopedHttpClient(
            manifest.request_hosts,
            read,
            read_json,
        )

    def discover(self, query: SourceQuery) -> list[dict[str, Any]]:
        return [
            source
            for set_number in query.set_numbers
            for source in self.discover_set_number(set_number)
        ]

    def discover_set_number(
        self,
        set_number: str,
    ) -> list[dict[str, Any]]:
        return [
            enrich_source(source, self.manifest, set_number)
            for source in self._discover(set_number, self._client)
        ]


class ManualSearchProvider:
    def __init__(
        self,
        manifest: ProviderManifest,
        url_factory: Callable[[SourceQuery], str],
        description: str,
        *,
        actionable: bool = True,
    ):
        self.manifest = manifest
        self._url_factory = url_factory
        self._description = description
        self._actionable = actionable

    def discover(self, query: SourceQuery) -> list[dict[str, Any]]:
        url = self._url_factory(query)
        return [
            {
                "provider_id": self.manifest.provider_id,
                "provider_name": self.manifest.display_name,
                "source_kind": self.manifest.source_kind,
                "automation": self.manifest.automation,
                "label": self.manifest.display_name,
                "url": url,
                "description": self._description,
                "actionable": self._actionable,
            }
        ]


class ProviderRegistry:
    def __init__(self, providers: list[DiscoveryProvider]):
        identifiers = [item.manifest.provider_id for item in providers]
        if len(identifiers) != len(set(identifiers)):
            raise ValueError("Instruction source provider IDs must be unique.")
        self._providers = tuple(providers)

    @property
    def providers(self) -> tuple[DiscoveryProvider, ...]:
        return self._providers

    @property
    def policy_version(self) -> str:
        value = "|".join(
            (
                f"{item.manifest.provider_id}:"
                f"{item.manifest.policy_version}"
            )
            for item in self._providers
        )
        return hashlib.sha256(value.encode("utf-8")).hexdigest()


class ScopedHttpClient:
    def __init__(
        self,
        allowed_hosts: frozenset[str],
        read: Callable[..., bytes],
        read_json: Callable[..., dict[str, Any]],
    ):
        self._allowed_hosts = allowed_hosts
        self._read = read
        self._read_json = read_json

    def read(self, url: str, **kwargs: Any) -> bytes:
        self._validate(url)
        return self._read(
            url,
            allowed_hosts=self._allowed_hosts,
            **kwargs,
        )

    def json(self, url: str, **kwargs: Any) -> dict[str, Any]:
        self._validate(url)
        return self._read_json(
            url,
            allowed_hosts=self._allowed_hosts,
            **kwargs,
        )

    def _validate(self, url: str) -> None:
        parsed = urllib.parse.urlparse(url)
        if (
            parsed.scheme != "https"
            or parsed.hostname is None
            or parsed.hostname.casefold() not in self._allowed_hosts
        ):
            raise ValueError(
                "Instruction provider attempted an unapproved request host."
            )


def enrich_source(
    source: dict[str, Any],
    manifest: ProviderManifest,
    matched_set_number: str,
) -> dict[str, Any]:
    url = str(source["url"])
    parsed = urllib.parse.urlparse(url)
    final_host = (parsed.hostname or "").casefold()
    host_allowed = final_host in manifest.allowed_hosts
    direct_pdf = parsed.path.casefold().endswith(".pdf")
    if (
        parsed.scheme == "https"
        and host_allowed
        and direct_pdf
        and manifest.automation != "manual_only"
    ):
        eligibility = "confirmable"
    elif manifest.automation == "manual_only":
        eligibility = "manual_only"
    else:
        eligibility = "blocked"
    candidate_id = hashlib.sha256(
        (
            f"{manifest.provider_id}|{matched_set_number}|{url}|"
            f"{manifest.policy_version}"
        ).encode("utf-8")
    ).hexdigest()
    return {
        **source,
        "candidate_id": candidate_id,
        "provider_id": manifest.provider_id,
        "provider_name": manifest.display_name,
        "source_kind": manifest.source_kind,
        "automation": manifest.automation,
        "download_eligibility": eligibility,
        "matched_set_number": matched_set_number,
        "confidence_reasons": [
            f"source class: {manifest.source_kind}",
            f"set number match: {matched_set_number}",
            (
                "approved direct host"
                if host_allowed
                else "host requires manual review"
            ),
        ],
    }


def quoted_search(value: str) -> str:
    return urllib.parse.quote_plus(value)
