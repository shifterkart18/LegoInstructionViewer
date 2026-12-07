from __future__ import annotations

import copy
import json
import logging
import threading
from pathlib import Path
from typing import Any

from .search import normalized_search_value, search_terms


LOGGER = logging.getLogger("lego_viewer.completeness")


def search_rank(row: dict[str, Any], query: str) -> tuple[int, str, str]:
    terms = search_terms(query)
    full_query = " ".join(terms)
    number = str(row["set_number"]).casefold()
    title = str(row["title"]).casefold()
    normalized_number = normalized_search_value(number)
    normalized_query = normalized_search_value(full_query)
    if normalized_query and normalized_number == normalized_query:
        relevance = 0
    elif title == full_query:
        relevance = 1
    elif title.startswith(full_query):
        relevance = 2
    elif all(term in title for term in terms):
        relevance = 3
    else:
        relevance = 4
    return relevance, normalized_number, title


class CompletenessCatalog:
    def __init__(self, report_path: Path) -> None:
        self.report_path = report_path
        self._lock = threading.RLock()
        self._signature: tuple[int, int] | None = None
        self._error: str | None = None
        self._created_at: str | None = None
        self._totals: dict[str, Any] = {}
        self._themes: list[dict[str, Any]] = []
        self._subthemes: dict[int, list[dict[str, Any]]] = {}
        self._sets: list[dict[str, Any]] = []
        self._sets_by_id: dict[int, dict[str, Any]] = {}
        self._catalog_review_sets = 0

    def status(self) -> dict[str, Any]:
        with self._lock:
            self._refresh()
            return {
                "available": bool(self._signature and not self._error),
                "error": self._error,
                "created_at": self._created_at,
                "expected_sets": self._totals.get("expected_sets", 0),
                "available_sets": self._totals.get("available_sets", 0),
                "missing_sets": self._totals.get("missing_sets", 0),
                "catalog_review_sets": self._catalog_review_sets,
            }

    def themes(
        self,
        query: str | None = None,
    ) -> list[dict[str, Any]]:
        with self._lock:
            self._require_available()
            if query and query.strip():
                rows = self._matching_sets(query)
                counts: dict[int, int] = {}
                for row in rows:
                    theme_id = int(row["theme_id"])
                    counts[theme_id] = counts.get(theme_id, 0) + 1
                return [
                    {**theme, "set_count": counts[int(theme["id"])]}
                    for theme in self._themes
                    if int(theme["id"]) in counts
                ]
            return copy.deepcopy(self._themes)

    def subthemes(
        self,
        theme_id: int,
        query: str | None = None,
    ) -> list[dict[str, Any]]:
        with self._lock:
            self._require_available()
            if theme_id not in self._subthemes:
                raise KeyError(theme_id)
            if query and query.strip():
                rows = [
                    row
                    for row in self._matching_sets(query)
                    if int(row["theme_id"]) == theme_id
                ]
                counts: dict[int, int] = {}
                for row in rows:
                    subtheme_id = int(row["subtheme_id"])
                    counts[subtheme_id] = counts.get(subtheme_id, 0) + 1
                return [
                    {**subtheme, "set_count": counts[int(subtheme["id"])]}
                    for subtheme in self._subthemes[theme_id]
                    if int(subtheme["id"]) in counts
                ]
            return copy.deepcopy(self._subthemes[theme_id])

    def sets(
        self,
        theme_id: int | None = None,
        subtheme_id: int | None = None,
        query: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, Any]:
        with self._lock:
            self._require_available()
            rows = self._sets
            if theme_id is not None:
                rows = [row for row in rows if row["theme_id"] == theme_id]
            if subtheme_id is not None:
                rows = [
                    row for row in rows if row["subtheme_id"] == subtheme_id
                ]
            if query and query.strip():
                rows = self._matching_sets(query, rows)
            return {
                "items": copy.deepcopy(rows[offset : offset + limit]),
                "total": len(rows),
            }

    def _matching_sets(
        self,
        query: str,
        rows: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        terms = search_terms(query)
        if not terms:
            return []
        candidates = self._sets if rows is None else rows
        matches = [
            row
            for row in candidates
            if all(
                (
                    bool(normalized_search_value(term))
                    and normalized_search_value(term)
                    in normalized_search_value(str(row["set_number"]))
                )
                or any(
                    term in value
                    for value in (
                        str(row["title"]).casefold(),
                        str(row["theme"]).casefold(),
                        str(row["subtheme"]).casefold(),
                    )
                )
                for term in terms
            )
        ]
        return sorted(matches, key=lambda row: search_rank(row, query))

    def set_detail(self, set_id: int) -> dict[str, Any] | None:
        with self._lock:
            self._require_available()
            row = self._sets_by_id.get(set_id)
            return copy.deepcopy(row) if row else None

    def _require_available(self) -> None:
        self._refresh()
        if self._error:
            raise RuntimeError(self._error)
        if not self._signature:
            raise FileNotFoundError(self.report_path)

    def _refresh(self) -> None:
        with self._lock:
            if not self.report_path.is_file():
                self._signature = None
                self._error = None
                self._created_at = None
                self._totals = {}
                self._themes = []
                self._subthemes = {}
                self._sets = []
                self._sets_by_id = {}
                self._catalog_review_sets = 0
                return
            stat = self.report_path.stat()
            signature = (stat.st_size, stat.st_mtime_ns)
            if signature == self._signature:
                return
            try:
                payload = json.loads(
                    self.report_path.read_text(encoding="utf-8")
                )
                if payload.get("report_version") != 1:
                    raise ValueError("Unsupported completeness report version.")
                records = payload.get("sets")
                totals = payload.get("totals")
                if not isinstance(records, list) or not isinstance(
                    totals,
                    dict,
                ):
                    raise ValueError("Completeness report is malformed.")
                self._build(records)
                self._created_at = str(payload.get("created_at") or "")
                self._totals = dict(totals)
                self._error = None
                self._signature = signature
                LOGGER.info(
                    "completeness report loaded gaps=%d file=%s",
                    len(self._sets),
                    self.report_path.name,
                )
            except Exception as error:
                self._signature = signature
                self._error = str(error)
                self._created_at = None
                self._totals = {}
                self._themes = []
                self._subthemes = {}
                self._sets = []
                self._sets_by_id = {}
                self._catalog_review_sets = 0
                LOGGER.exception(
                    "completeness report load failed file=%s",
                    self.report_path,
                )

    def _build(self, records: list[dict[str, Any]]) -> None:
        gaps = [
            row
            for row in records
            if row.get("eligibility") in {"expected", "review_only"}
            and row.get("local_status") != "available"
        ]
        self._catalog_review_sets = sum(
            row.get("eligibility") == "review_only" for row in gaps
        )
        theme_names = sorted(
            {str(row["theme"]) for row in gaps},
            key=str.casefold,
        )
        theme_ids = {
            name: index + 1 for index, name in enumerate(theme_names)
        }
        subtheme_keys = sorted(
            {
                (str(row["theme"]), str(row["subtheme"]))
                for row in gaps
            },
            key=lambda item: (item[0].casefold(), item[1].casefold()),
        )
        subtheme_ids = {
            key: index + 1 for index, key in enumerate(subtheme_keys)
        }

        theme_counts = {name: 0 for name in theme_names}
        subtheme_counts = {key: 0 for key in subtheme_keys}
        prepared = []
        for index, row in enumerate(
            sorted(
                gaps,
                key=lambda item: (
                    str(item["theme"]).casefold(),
                    str(item["subtheme"]).casefold(),
                    self._set_sort_key(str(item["set_number"])),
                ),
            )
        ):
            theme = str(row["theme"])
            subtheme = str(row["subtheme"])
            theme_counts[theme] += 1
            subtheme_counts[(theme, subtheme)] += 1
            prepared.append(
                {
                    "id": -(index + 1),
                    "set_number": str(row["set_number"]),
                    "title": str(row["set_name"]),
                    "theme": theme,
                    "subtheme": subtheme,
                    "theme_id": theme_ids[theme],
                    "subtheme_id": subtheme_ids[(theme, subtheme)],
                    "year": row.get("year"),
                    "num_parts": row.get("num_parts"),
                    "availability": (
                        "catalog_review"
                        if row.get("eligibility") == "review_only"
                        else str(row["local_status"])
                    ),
                    "availability_reason": (
                        str(row.get("eligibility_reason", "review_only"))
                        if row.get("eligibility") == "review_only"
                        else str(row["status_reason"])
                    ),
                    "eligibility": str(row.get("eligibility", "expected")),
                    "official_check_status": str(
                        row.get("official_check_status", "not_checked")
                    ),
                    "equivalent_set_numbers": list(
                        row.get("equivalent_set_numbers", [])
                    ),
                    "record_source": row.get("record_source"),
                    "official_classification": row.get(
                        "official_classification"
                    ),
                    "official_classification_confidence": row.get(
                        "official_classification_confidence"
                    ),
                    "official_classification_evidence": list(
                        row.get("official_classification_evidence", [])
                    ),
                    "official_themes": list(
                        row.get("official_themes", [])
                    ),
                    "official_instruction_count": int(
                        row.get("official_instruction_count", 0)
                    ),
                    "official_instruction_urls": list(
                        row.get("official_instruction_urls", [])
                    ),
                    "official_image_urls": list(
                        row.get("official_image_urls", [])
                    ),
                    "favorite": 0,
                    "representative_image_id": None,
                    "booklet_count": 0,
                }
            )

        self._themes = [
            {
                "id": theme_ids[name],
                "name": name,
                "set_count": theme_counts[name],
            }
            for name in theme_names
        ]
        self._subthemes = {
            theme_ids[theme]: [
                {
                    "id": subtheme_ids[(theme, subtheme)],
                    "name": subtheme,
                    "set_count": subtheme_counts[(theme, subtheme)],
                }
                for candidate_theme, subtheme in subtheme_keys
                if candidate_theme == theme
            ]
            for theme in theme_names
        }
        self._sets = prepared
        self._sets_by_id = {row["id"]: row for row in prepared}

    @staticmethod
    def _set_sort_key(value: str) -> tuple[int, int, str]:
        if value.isdigit():
            return (0, int(value), value)
        return (1, 0, value.casefold())
