from __future__ import annotations

import hashlib
import json
import logging
import threading
from pathlib import Path
from typing import Any

from .database import Database, utc_now
from .media_catalog import MediaCatalog


LOGGER = logging.getLogger("lego_viewer.duplicate_review")
DECISIONS = {"keep", "not_duplicates", "needs_review"}


class DuplicateReviewCatalog:
    def __init__(
        self,
        report_path: Path,
        database: Database,
        media_catalog: MediaCatalog,
    ) -> None:
        self.report_path = report_path
        self.database = database
        self.media_catalog = media_catalog
        self._lock = threading.RLock()
        self._signature: tuple[int, int] | None = None
        self._error: str | None = None
        self._manifest: dict[str, Any] = {}
        self._groups: list[dict[str, Any]] = []
        self._groups_by_id: dict[str, dict[str, Any]] = {}

    def status(self) -> dict[str, Any]:
        self._refresh()
        if not self._signature or self._error:
            return {
                "available": False,
                "error": self._error,
                "total": 0,
                "reviewed": 0,
                "unreviewed": 0,
                "keep": 0,
                "not_duplicates": 0,
                "needs_review": 0,
                "stale": 0,
                "automatic": 0,
            }
        decisions = self._decision_map()
        counts = {
            "keep": 0,
            "not_duplicates": 0,
            "needs_review": 0,
            "stale": 0,
            "automatic": 0,
        }
        current_group_ids = {
            str(group["group_id"]) for group in self._groups
        }
        counts["stale"] = sum(
            group_id not in current_group_ids for group_id in decisions
        )
        for group in self._groups:
            decision = decisions.get(str(group["group_id"]))
            if not decision:
                automatic = group.get("automatic_decision")
                if automatic:
                    counts[str(automatic["decision"])] += 1
                    counts["automatic"] += 1
                continue
            if decision["group_fingerprint"] != group["group_fingerprint"]:
                counts["stale"] += 1
                continue
            counts[str(decision["decision"])] += 1
        reviewed = counts["keep"] + counts["not_duplicates"] + counts[
            "needs_review"
        ]
        return {
            "available": True,
            "error": None,
            "total": len(self._groups),
            "reviewed": reviewed,
            "unreviewed": len(self._groups) - reviewed,
            **counts,
            "accepted_pairs": int(
                self._manifest.get("accepted_pair_count", 0)
            ),
        }

    def groups(
        self,
        decision_filter: str = "unreviewed",
        limit: int = 25,
        offset: int = 0,
    ) -> dict[str, Any]:
        self._require_available()
        if decision_filter not in {
            "all",
            "unreviewed",
            "reviewed",
            *DECISIONS,
        }:
            raise ValueError("Unknown duplicate review filter.")
        decisions = self._decision_map()
        rows = [
            self._with_decision(self._summary(group), decisions)
            for group in self._groups
        ]
        if decision_filter == "unreviewed":
            rows = [row for row in rows if row["decision"] is None]
        elif decision_filter == "reviewed":
            rows = [row for row in rows if row["decision"] is not None]
        elif decision_filter != "all":
            rows = [
                row
                for row in rows
                if row["decision"] == decision_filter
            ]
        return {
            "items": rows[offset : offset + limit],
            "total": len(rows),
            "offset": offset,
            "limit": limit,
        }

    def group(self, group_id: str) -> dict[str, Any] | None:
        self._require_available()
        group = self._groups_by_id.get(group_id)
        if group is None:
            return None
        result = {
            **group,
            "members": [
                {
                    **member,
                    "associations": self.media_catalog.blob_associations(
                        str(member["sha256"])
                    ),
                }
                for member in group["members"]
            ],
        }
        return self._with_decision(result, self._decision_map())

    def save_decision(
        self,
        group_id: str,
        decision: str,
        selected_sha256: str | None,
    ) -> dict[str, Any]:
        self._require_available()
        group = self._groups_by_id.get(group_id)
        if group is None:
            raise KeyError(group_id)
        if decision not in DECISIONS:
            raise ValueError("Unknown duplicate review decision.")
        member_hashes = {
            str(member["sha256"]) for member in group["members"]
        }
        if decision == "keep":
            if selected_sha256 not in member_hashes:
                raise ValueError(
                    "The selected image is not a member of this group."
                )
        elif selected_sha256 is not None:
            raise ValueError(
                "Only keep decisions may select a preferred image."
            )
        with self.database.transaction() as connection:
            connection.execute(
                """
                INSERT INTO duplicate_review_decisions(
                    group_id, group_fingerprint, decision,
                    selected_sha256, updated_at
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(group_id) DO UPDATE SET
                    group_fingerprint=excluded.group_fingerprint,
                    decision=excluded.decision,
                    selected_sha256=excluded.selected_sha256,
                    updated_at=excluded.updated_at
                """,
                (
                    group_id,
                    group["group_fingerprint"],
                    decision,
                    selected_sha256,
                    utc_now(),
                ),
            )
        saved = self.group(group_id)
        if saved is None:
            raise RuntimeError("Saved duplicate review group disappeared.")
        return saved

    def clear_decision(self, group_id: str) -> None:
        self._require_available()
        if group_id not in self._groups_by_id:
            raise KeyError(group_id)
        with self.database.transaction() as connection:
            connection.execute(
                "DELETE FROM duplicate_review_decisions WHERE group_id=?",
                (group_id,),
            )

    def _summary(self, group: dict[str, Any]) -> dict[str, Any]:
        return {
            "group_id": group["group_id"],
            "canonical_sha256": group["canonical_sha256"],
            "group_fingerprint": group["group_fingerprint"],
            "automatic_decision": group.get("automatic_decision"),
            "member_count": len(group["members"]),
            "members": [
                {
                    key: member[key]
                    for key in (
                        "sha256",
                        "width",
                        "height",
                        "file_size",
                        "recommended_canonical",
                    )
                }
                for member in group["members"]
            ],
        }

    def _with_decision(
        self,
        group: dict[str, Any],
        decisions: dict[str, dict[str, Any]],
    ) -> dict[str, Any]:
        result = dict(group)
        decision = decisions.get(str(group["group_id"]))
        if not decision:
            automatic = group.get("automatic_decision")
            if automatic:
                result.update(
                    {
                        "decision": automatic["decision"],
                        "selected_sha256": automatic["selected_sha256"],
                        "decision_updated_at": None,
                        "decision_source": "automatic",
                        "automatic_reason": automatic["reason"],
                        "stale_decision": False,
                    }
                )
                return result
            result.update(
                {
                    "decision": None,
                    "selected_sha256": None,
                    "decision_updated_at": None,
                    "decision_source": None,
                    "automatic_reason": None,
                    "stale_decision": False,
                }
            )
            return result
        stale = (
            decision["group_fingerprint"] != group["group_fingerprint"]
        )
        result.update(
            {
                "decision": None if stale else decision["decision"],
                "selected_sha256": (
                    None if stale else decision["selected_sha256"]
                ),
                "decision_updated_at": decision["updated_at"],
                "decision_source": None if stale else "human",
                "automatic_reason": None,
                "stale_decision": stale,
            }
        )
        return result

    def _decision_map(self) -> dict[str, dict[str, Any]]:
        return {
            str(row["group_id"]): row
            for row in self.database.query_all(
                "SELECT * FROM duplicate_review_decisions"
            )
        }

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
                self._manifest = {}
                self._groups = []
                self._groups_by_id = {}
                return
            stat = self.report_path.stat()
            signature = (stat.st_size, stat.st_mtime_ns)
            if signature == self._signature:
                return
            try:
                manifest: dict[str, Any] | None = None
                groups: list[dict[str, Any]] = []
                with self.report_path.open(encoding="utf-8") as handle:
                    for line in handle:
                        record = json.loads(line)
                        if record.get("record_type") == "manifest":
                            manifest = record
                        elif record.get("record_type") == "group":
                            groups.append(self._prepare_group(record))
                if (
                    not manifest
                    or manifest.get("output_version") not in {1, 2}
                ):
                    raise ValueError(
                        "Unsupported near-duplicate report version."
                    )
                expected = int(manifest.get("group_count", -1))
                if expected != len(groups):
                    raise ValueError(
                        "Near-duplicate report group count does not match."
                    )
                self._manifest = manifest
                self._groups = groups
                self._groups_by_id = {
                    str(group["group_id"]): group for group in groups
                }
                self._error = None
                self._signature = signature
                LOGGER.info(
                    "near-duplicate report loaded groups=%d file=%s",
                    len(groups),
                    self.report_path.name,
                )
            except Exception as error:
                self._signature = signature
                self._error = str(error)
                self._manifest = {}
                self._groups = []
                self._groups_by_id = {}
                LOGGER.exception(
                    "near-duplicate report load failed file=%s",
                    self.report_path,
                )

    @staticmethod
    def _prepare_group(record: dict[str, Any]) -> dict[str, Any]:
        members = record.get("members")
        group_id = record.get("group_id")
        if not isinstance(group_id, str) or not isinstance(members, list):
            raise ValueError("Near-duplicate group is malformed.")
        hashes = sorted(str(member["sha256"]) for member in members)
        fingerprint = hashlib.sha256(
            "\n".join(hashes).encode("ascii")
        ).hexdigest()
        automatic = record.get("automatic_decision")
        if automatic is not None:
            if not isinstance(automatic, dict):
                raise ValueError(
                    "Near-duplicate automatic decision is malformed."
                )
            pixel_counts = {
                str(member["sha256"]): (
                    int(member["width"]) * int(member["height"])
                )
                for member in members
            }
            selected_sha256 = automatic.get("selected_sha256")
            low_limit = automatic.get("low_resolution_pixel_limit")
            minimum_ratio = automatic.get("minimum_pixel_ratio")
            evidence = record.get("evidence")
            highest_pixel_count = max(pixel_counts.values())
            if (
                automatic.get("decision") != "keep"
                or selected_sha256 not in hashes
                or automatic.get("reason") != "resolution_dominated"
                or not isinstance(low_limit, int)
                or isinstance(low_limit, bool)
                or low_limit <= 0
                or not isinstance(minimum_ratio, (int, float))
                or isinstance(minimum_ratio, bool)
                or minimum_ratio <= 1
                or selected_sha256 != record.get("canonical_sha256")
                or pixel_counts[selected_sha256] != highest_pixel_count
                or list(pixel_counts.values()).count(
                    highest_pixel_count
                ) != 1
                or highest_pixel_count <= low_limit
                or any(
                    count != highest_pixel_count
                    and (
                        count > low_limit
                        or count * minimum_ratio > highest_pixel_count
                    )
                    for count in pixel_counts.values()
                )
                or not isinstance(evidence, list)
                or not evidence
                or any(
                    row.get("association_scope") != "same_set"
                    for row in evidence
                    if isinstance(row, dict)
                )
                or any(not isinstance(row, dict) for row in evidence)
            ):
                raise ValueError(
                    "Near-duplicate automatic decision is malformed."
                )
        return {
            **record,
            "group_fingerprint": fingerprint,
        }
