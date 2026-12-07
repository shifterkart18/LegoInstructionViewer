from __future__ import annotations

import json
import logging
import mimetypes
import os
import sqlite3
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable, Literal

from fastapi import FastAPI, File, HTTPException, Request, Response, UploadFile
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageOps
from pydantic import BaseModel, Field
from starlette.types import Message, Receive, Scope, Send

from .content import atomic_replace, confined_path, thumbnail_key
from .completeness import CompletenessCatalog
from .database import Database, utc_now
from .duplicate_review import DuplicateReviewCatalog
from .indexer import ArchiveIndexer
from .instruction_finder import InstructionFinder
from .logging_config import configure_logging
from .metadata_download import MetadataDownloadManager
from .metadata_catalog import MetadataCatalog
from .metadata_images import MetadataImageCache
from .metadata_gallery import MetadataGallery
from .metadata_import import MetadataCatalogImporter
from .media_catalog import MediaCatalog
from .paths import AppPaths
from .pdf_metadata import PdfMetadataManager
from .search import normalized_search_value, search_terms


LOGGER = logging.getLogger("lego_viewer.app")
mimetypes.add_type("text/javascript", ".mjs")
mimetypes.add_type("application/wasm", ".wasm")


def like_search_value(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace("%", "\\%")
        .replace("_", "\\_")
    )


def search_condition(
    query: str | None,
    *,
    set_number: str,
    fields: list[str],
) -> tuple[str | None, list[str]]:
    terms = search_terms(query)
    if not terms:
        return ("0", []) if query and query.strip() else (None, [])
    conditions = []
    parameters = []
    for term in terms:
        alternatives = []
        normalized = normalized_search_value(term)
        if normalized:
            alternatives.append(f"{set_number} LIKE ? ESCAPE '\\'")
            parameters.append(f"%{like_search_value(normalized)}%")
        for field in fields:
            alternatives.append(f"CASEFOLD({field}) LIKE ? ESCAPE '\\'")
            parameters.append(f"%{like_search_value(term)}%")
        conditions.append(f"({' OR '.join(alternatives)})")
    return " AND ".join(conditions), parameters


def search_order(
    query: str | None,
    *,
    set_number: str,
    title: str,
) -> tuple[str, list[str]]:
    terms = search_terms(query)
    if not terms:
        return f"{set_number}, {title}", []
    full_query = " ".join(terms)
    normalized = normalized_search_value(full_query)
    title_terms = " AND ".join(
        f"CASEFOLD({title}) LIKE ? ESCAPE '\\'" for _term in terms
    )
    parameters = [
        normalized,
        full_query,
        f"{like_search_value(full_query)}%",
        *[f"%{like_search_value(term)}%" for term in terms],
    ]
    return (
        "CASE "
        f"WHEN {set_number}=? THEN 0 "
        f"WHEN CASEFOLD({title})=? THEN 1 "
        f"WHEN CASEFOLD({title}) LIKE ? ESCAPE '\\' THEN 2 "
        f"WHEN {title_terms} THEN 3 "
        "ELSE 4 END, "
        f"{set_number}, {title}",
        parameters,
    )


class ReadingState(BaseModel):
    page_number: int = Field(ge=1)
    scale_value: str = "page-fit"
    scroll_left: float = 0
    scroll_top: float = 0
    rotation: int = 0
    file_revision: str


class BookmarkInput(BaseModel):
    page_number: int = Field(ge=1)
    label: str = Field(min_length=1, max_length=200)


class NoteInput(BaseModel):
    page_number: int = Field(ge=1)
    body: str = Field(min_length=1, max_length=20000)


class ClientError(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    context: str = Field(default="browser", max_length=200)


class DuplicateDecisionInput(BaseModel):
    decision: Literal["keep", "not_duplicates", "needs_review"]
    selected_sha256: str | None = Field(default=None, min_length=64, max_length=64)


class LastViewedSetInput(BaseModel):
    set_number: str = Field(min_length=1, max_length=100)
    view_mode: Literal["all", "missing"]


class RfcFileResponse(FileResponse):
    async def __call__(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        async def normalize_content_range(message: Message) -> None:
            if (
                message["type"] == "http.response.start"
                and message["status"] == 416
            ):
                message = {
                    **message,
                    "headers": [
                        (
                            name,
                            b"bytes " + value
                            if name.lower() == b"content-range"
                            and value.startswith(b"*/")
                            else value,
                        )
                        for name, value in message["headers"]
                    ],
                }
            await send(message)

        await super().__call__(scope, receive, normalize_content_range)


def create_app(
    paths: AppPaths | None = None,
    shutdown_callback: Callable[[], None] | None = None,
) -> FastAPI:
    paths = paths or AppPaths.discover()
    log_path = configure_logging(paths.data_dir / "logs")
    LOGGER.info(
        "application initialization viewer_root_name=%s archive_root_name=%s log=%s",
        paths.viewer_root.name,
        paths.archive_root.name,
        log_path.name,
    )
    database = Database(paths.data_dir / "viewer.sqlite3")
    indexer = ArchiveIndexer(database, paths.archive_root)
    completeness = CompletenessCatalog(
        paths.archive_root
        / "_organization"
        / "reports"
        / "completeness_report.json"
    )
    metadata_importer = MetadataCatalogImporter(
        paths.data_dir / "catalog",
        paths.data_dir / "metadata.sqlite3",
    )
    metadata_catalog = MetadataCatalog(paths.data_dir / "metadata.sqlite3")
    media_catalog = MediaCatalog(
        paths.data_dir / "media.sqlite3",
        paths.media_dir,
    )
    duplicate_review = DuplicateReviewCatalog(
        paths.archive_root
        / "_organization"
        / "reports"
        / "near_duplicate_review.jsonl",
        database,
        media_catalog,
    )
    metadata_images = MetadataImageCache(paths.cache_dir / "metadata-images")
    metadata_gallery = MetadataGallery(
        metadata_catalog,
        paths.data_dir / "image-source-cache",
        limit=15,
    )
    pdf_metadata = PdfMetadataManager(database, paths.archive_root)
    metadata_downloads = MetadataDownloadManager(
        paths.data_dir / "catalog",
        import_callback=metadata_importer.import_catalog,
    )
    instruction_finder = InstructionFinder(
        paths.archive_root,
        paths.data_dir / "instruction-discovery.json",
    )
    app = FastAPI(title="LEGO Instruction Viewer", docs_url=None, redoc_url=None)
    app.state.paths = paths
    app.state.database = database
    app.state.indexer = indexer
    app.state.completeness = completeness
    app.state.metadata_downloads = metadata_downloads
    app.state.metadata_catalog = metadata_catalog
    app.state.instruction_finder = instruction_finder
    app.state.media_catalog = media_catalog
    app.state.duplicate_review = duplicate_review
    app.state.pdf_metadata = pdf_metadata
    app.state.shutdown_callback = shutdown_callback
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=["127.0.0.1", "localhost", "testserver"],
    )

    def state_changed() -> None:
        today = datetime.now(UTC).date().isoformat()
        if database.get_state("last_daily_backup") == today:
            return
        timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        destination = paths.backups_dir / f"viewer-{timestamp}.sqlite3"
        database.backup(destination)
        _prune_backups(paths.backups_dir)
        database.set_state("last_daily_backup", today)
        LOGGER.info("automatic daily backup created file=%s", destination.name)

    @app.middleware("http")
    async def validate_origin(request: Request, call_next):
        started = time.perf_counter()
        origin = request.headers.get("origin")
        if origin:
            allowed = (
                origin.startswith("http://127.0.0.1:")
                or origin.startswith("http://localhost:")
                or origin == "http://testserver"
            )
            if not allowed:
                LOGGER.warning(
                    "request rejected method=%s route=%s reason=untrusted_origin",
                    request.method,
                    request.url.path,
                )
                return JSONResponse(
                    status_code=403, content={"detail": "Untrusted request origin."}
                )
        try:
            response = await call_next(request)
        except Exception:
            LOGGER.exception(
                "request failed method=%s route=%s",
                request.method,
                request.url.path,
            )
            raise
        duration_ms = (time.perf_counter() - started) * 1000
        if response.status_code >= 400 or request.method not in {"GET", "HEAD"}:
            LOGGER.info(
                "request completed method=%s route=%s status=%d duration_ms=%.1f",
                request.method,
                request.url.path,
                response.status_code,
                duration_ms,
            )
        return response

    @app.on_event("startup")
    def startup() -> None:
        LOGGER.info("application startup")
        if not database.query_one("SELECT id FROM sets LIMIT 1"):
            indexer.start(full=True)
        else:
            indexer.start(full=False)

    @app.on_event("shutdown")
    def shutdown() -> None:
        LOGGER.info("application shutdown")

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "archive_root": paths.archive_root.name}

    @app.get("/api/status")
    def status() -> dict[str, Any]:
        counts = database.query_one(
            """
            SELECT
                (SELECT COUNT(*) FROM sets WHERE missing_since IS NULL) AS sets,
                (SELECT COUNT(*) FROM archive_files
                    WHERE kind='booklet' AND missing_since IS NULL) AS booklets,
                (SELECT COUNT(*) FROM archive_files
                    WHERE kind='image' AND missing_since IS NULL)
                    AS archive_images
            """
        )
        media = media_catalog.summary()
        return {
            **(counts or {}),
            "images": media["images"],
            "image_sets": media["sets_with_images"],
            "scan": vars(indexer.progress),
            "last_scan_at": database.get_state("last_scan_at"),
            "completeness": completeness.status(),
            "metadata_download": metadata_downloads.status_dict(),
            "metadata": metadata_catalog.status(),
            "pdf_metadata": pdf_metadata.status_dict(),
        }

    @app.post("/api/metadata/refresh", status_code=202)
    def refresh_metadata() -> dict[str, Any]:
        started = metadata_downloads.start()
        if not started:
            raise HTTPException(
                status_code=409,
                detail="A metadata refresh is already running.",
            )
        LOGGER.info("metadata refresh requested")
        return {"started": True}

    def metadata_set_number(set_id: int) -> str:
        row = database.query_one(
            """
            SELECT set_number FROM sets
            WHERE id=? AND missing_since IS NULL
            """,
            (set_id,),
        )
        if not row:
            raise HTTPException(status_code=404, detail="Set not found.")
        return str(row["set_number"])

    def metadata_error(error: Exception) -> HTTPException:
        if isinstance(error, FileNotFoundError):
            return HTTPException(
                status_code=503,
                detail="Rich metadata has not been downloaded yet.",
            )
        LOGGER.exception("metadata query failed")
        return HTTPException(
            status_code=503,
            detail=f"Rich metadata could not be queried: {error}",
        )

    @app.get("/api/metadata/sets/{set_id}")
    def metadata_set_summary(set_id: int) -> dict[str, Any]:
        try:
            result = metadata_catalog.set_summary(
                metadata_set_number(set_id)
            )
        except (FileNotFoundError, sqlite3.Error) as error:
            raise metadata_error(error) from error
        if not result:
            raise HTTPException(
                status_code=404,
                detail="Rich metadata is not available for this set.",
            )
        return result

    @app.get("/api/metadata/catalog-sets/{set_num}")
    def metadata_catalog_set_summary(set_num: str) -> dict[str, Any]:
        try:
            result = metadata_catalog.set_summary(set_num)
        except (FileNotFoundError, sqlite3.Error) as error:
            raise metadata_error(error) from error
        if not result:
            raise HTTPException(
                status_code=404,
                detail="Rich metadata is not available for this set.",
            )
        return result

    @app.get("/api/metadata/catalog-sets/{set_num}/parts")
    def metadata_inventory_parts(
        set_num: str,
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, Any]:
        try:
            result = metadata_catalog.inventory_parts(
                set_num,
                limit=min(max(limit, 1), 250),
                offset=max(offset, 0),
            )
        except (FileNotFoundError, sqlite3.Error) as error:
            raise metadata_error(error) from error
        if result is None:
            raise HTTPException(
                status_code=404,
                detail="Rich metadata is not available for this set.",
            )
        return result

    @app.get("/api/metadata/rankings/{ranking}")
    def metadata_rankings(
        ranking: str,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        bounded_limit = min(max(limit, 1), 100)
        if ranking == "pages":
            return pdf_metadata.page_rankings(bounded_limit)
        try:
            return metadata_catalog.rankings(
                ranking,
                limit=bounded_limit,
            )
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        except (FileNotFoundError, sqlite3.Error) as error:
            raise metadata_error(error) from error

    @app.get("/api/sets/{set_id}/pdf-stats")
    def set_pdf_statistics(
        set_id: int,
        refresh: bool = False,
    ) -> dict[str, Any]:
        try:
            return pdf_metadata.set_statistics(set_id, refresh=refresh)
        except KeyError as error:
            raise HTTPException(
                status_code=404,
                detail="Set not found.",
            ) from error

    @app.post("/api/metadata/pdf-stats/scan", status_code=202)
    def scan_pdf_statistics() -> dict[str, Any]:
        if not pdf_metadata.start_full_scan():
            raise HTTPException(
                status_code=409,
                detail="A PDF metadata scan is already running.",
            )
        LOGGER.info("full PDF metadata scan requested")
        return {"started": True}

    @app.get("/api/metadata/images/{kind}/{identifier}")
    def metadata_image(
        kind: str,
        identifier: str,
        color_id: int | None = None,
    ) -> Response:
        try:
            source = metadata_catalog.image_source(
                kind,
                identifier,
                color_id,
            )
            if not source:
                raise HTTPException(
                    status_code=404,
                    detail="Metadata image not found.",
                )
            cached = metadata_images.get(source)
            if kind == "set":
                cached = media_catalog.ingest_cached_image(
                    identifier,
                    source,
                    cached,
                    source_kind="rebrickable",
                    role="product",
                    priority=90,
                )
        except HTTPException:
            raise
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except (FileNotFoundError, sqlite3.Error) as error:
            raise metadata_error(error) from error
        except Exception as error:
            LOGGER.exception(
                "metadata image retrieval failed kind=%s identifier=%s",
                kind,
                identifier,
            )
            raise HTTPException(
                status_code=502,
                detail=f"Metadata image could not be retrieved: {error}",
            ) from error
        return FileResponse(
            cached,
            headers={"Cache-Control": "public, max-age=31536000, immutable"},
        )

    @app.get("/api/metadata/catalog-sets/{set_num}/gallery")
    def metadata_set_gallery(set_num: str) -> list[dict[str, Any]]:
        return metadata_gallery.sources(set_num)

    @app.get("/api/metadata/catalog-sets/{set_num}/gallery/{index}")
    def metadata_set_gallery_image(set_num: str, index: int) -> Response:
        try:
            source = metadata_gallery.source_url(set_num, index)
            cached = metadata_images.get(source)
            cached = media_catalog.ingest_cached_image(
                set_num,
                source,
                cached,
                source_kind=(
                    "internet_archive"
                    if "archive.org" in source.casefold()
                    else "rebrickable"
                ),
                role="gallery",
                priority=40,
            )
        except IndexError as error:
            raise HTTPException(
                status_code=404,
                detail="Catalog gallery image not found.",
            ) from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except Exception as error:
            LOGGER.exception(
                "catalog gallery image failed set=%s index=%d",
                set_num,
                index,
            )
            raise HTTPException(
                status_code=502,
                detail=f"Catalog gallery image could not be retrieved: {error}",
            ) from error
        return FileResponse(
            cached,
            headers={"Cache-Control": "public, max-age=31536000, immutable"},
        )

    @app.get("/api/media/sets/{set_num}")
    def managed_set_media(set_num: str) -> list[dict[str, Any]]:
        return media_catalog.assets(set_num)

    @app.get("/api/media/assets/{asset_id}")
    def managed_media_asset(asset_id: int) -> Response:
        path = media_catalog.asset_path(asset_id)
        if not path:
            raise HTTPException(
                status_code=404,
                detail="Managed media asset not found.",
            )
        return FileResponse(
            path,
            media_type="image/webp",
            headers={"Cache-Control": "public, max-age=31536000, immutable"},
        )

    @app.get("/api/media/sets/{set_num}/representative")
    def managed_set_representative(set_num: str) -> Response:
        path = media_catalog.representative_path(set_num)
        if not path:
            raise HTTPException(
                status_code=404,
                detail="Managed representative image not found.",
            )
        return FileResponse(
            path,
            media_type="image/webp",
            headers={"Cache-Control": "public, max-age=31536000, immutable"},
        )

    @app.get("/api/duplicates/status")
    def duplicate_review_status() -> dict[str, Any]:
        return duplicate_review.status()

    @app.get("/api/duplicates/groups")
    def duplicate_review_groups(
        decision: str = "unreviewed",
        limit: int = 25,
        offset: int = 0,
    ) -> dict[str, Any]:
        try:
            return duplicate_review.groups(
                decision_filter=decision,
                limit=min(max(limit, 1), 100),
                offset=max(offset, 0),
            )
        except FileNotFoundError:
            raise HTTPException(
                status_code=404,
                detail="Near-duplicate review report is not available.",
            )
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error))
        except RuntimeError as error:
            raise HTTPException(status_code=500, detail=str(error))

    @app.get("/api/duplicates/groups/{group_id}")
    def duplicate_review_group(group_id: str) -> dict[str, Any]:
        try:
            group = duplicate_review.group(group_id)
        except FileNotFoundError:
            raise HTTPException(
                status_code=404,
                detail="Near-duplicate review report is not available.",
            )
        except RuntimeError as error:
            raise HTTPException(status_code=500, detail=str(error))
        if group is None:
            raise HTTPException(
                status_code=404,
                detail="Near-duplicate group not found.",
            )
        return group

    @app.put("/api/duplicates/groups/{group_id}/decision")
    def save_duplicate_review_decision(
        group_id: str,
        value: DuplicateDecisionInput,
    ) -> dict[str, Any]:
        try:
            result = duplicate_review.save_decision(
                group_id,
                value.decision,
                value.selected_sha256,
            )
        except KeyError:
            raise HTTPException(
                status_code=404,
                detail="Near-duplicate group not found.",
            )
        except (ValueError, RuntimeError) as error:
            raise HTTPException(status_code=400, detail=str(error))
        state_changed()
        return result

    @app.delete(
        "/api/duplicates/groups/{group_id}/decision",
        status_code=204,
    )
    def clear_duplicate_review_decision(group_id: str) -> Response:
        try:
            duplicate_review.clear_decision(group_id)
        except KeyError:
            raise HTTPException(
                status_code=404,
                detail="Near-duplicate group not found.",
            )
        except (FileNotFoundError, RuntimeError) as error:
            raise HTTPException(status_code=400, detail=str(error))
        state_changed()
        return Response(status_code=204)

    @app.get("/api/duplicates/blobs/{sha256}")
    def duplicate_review_image(sha256: str) -> Response:
        path = media_catalog.blob_path(sha256)
        if path is None:
            raise HTTPException(
                status_code=404,
                detail="Managed media blob not found.",
            )
        return FileResponse(
            path,
            media_type="image/webp",
            headers={"Cache-Control": "public, max-age=31536000, immutable"},
        )

    def completeness_error(error: Exception) -> HTTPException:
        if isinstance(error, FileNotFoundError):
            return HTTPException(
                status_code=404,
                detail="Completeness report is not available.",
            )
        return HTTPException(
            status_code=503,
            detail=f"Completeness report could not be loaded: {error}",
        )

    @app.get("/api/completeness/themes")
    def completeness_themes(
        query: str | None = None,
    ) -> list[dict[str, Any]]:
        try:
            return completeness.themes(query=query)
        except (FileNotFoundError, RuntimeError) as error:
            raise completeness_error(error) from error

    @app.get("/api/completeness/themes/{theme_id}/subthemes")
    def completeness_subthemes(
        theme_id: int,
        query: str | None = None,
    ) -> list[dict[str, Any]]:
        try:
            return completeness.subthemes(theme_id, query=query)
        except KeyError as error:
            raise HTTPException(
                status_code=404,
                detail="Completeness theme not found.",
            ) from error
        except (FileNotFoundError, RuntimeError) as error:
            raise completeness_error(error) from error

    @app.get("/api/completeness/sets")
    def completeness_sets(
        theme_id: int | None = None,
        subtheme_id: int | None = None,
        query: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, Any]:
        try:
            result = completeness.sets(
                theme_id=theme_id,
                subtheme_id=subtheme_id,
                query=query,
                limit=min(max(limit, 1), 250),
                offset=max(offset, 0),
            )
            availability = metadata_catalog.image_availability(
                [str(row["set_number"]) for row in result["items"]]
            )
            managed = media_catalog.representative_availability(
                [str(row["set_number"]) for row in result["items"]]
            )
            for row in result["items"]:
                row["metadata_image_available"] = availability.get(
                    str(row["set_number"]),
                    False,
                )
                row["managed_image_available"] = managed.get(
                    str(row["set_number"]),
                    False,
                )
            return result
        except (FileNotFoundError, RuntimeError) as error:
            raise completeness_error(error) from error

    @app.get("/api/completeness/sets/{set_id}")
    def completeness_set_detail(set_id: int) -> dict[str, Any]:
        try:
            row = completeness.set_detail(set_id)
        except (FileNotFoundError, RuntimeError) as error:
            raise completeness_error(error) from error
        if not row:
            raise HTTPException(
                status_code=404,
                detail="Missing catalog set not found.",
            )
        return row

    @app.post("/api/completeness/sets/{set_id}/discover-instructions")
    def discover_missing_instructions(
        set_id: int,
        refresh: bool = False,
    ) -> dict[str, Any]:
        try:
            row = completeness.set_detail(set_id)
        except (FileNotFoundError, RuntimeError) as error:
            raise completeness_error(error) from error
        if not row:
            raise HTTPException(
                status_code=404,
                detail="Missing catalog set not found.",
            )
        if row.get("availability") == "catalog_review":
            raise HTTPException(
                status_code=409,
                detail=(
                    "This catalog record must be confirmed as an "
                    "instruction set before source discovery."
                ),
            )
        try:
            return app.state.instruction_finder.find(
                [
                    str(row["set_number"]),
                    *[
                        str(value)
                        for value in row.get(
                            "equivalent_set_numbers",
                            [],
                        )
                    ],
                ],
                [
                    str(value)
                    for value in row.get(
                        "official_instruction_urls",
                        [],
                    )
                ],
                set_name=str(row.get("title") or row.get("set_name") or ""),
                year=(
                    int(row["year"])
                    if row.get("year") is not None
                    else None
                ),
                refresh=refresh,
            )
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error

    @app.get("/api/themes")
    def themes(
        query: str | None = None,
    ) -> list[dict[str, Any]]:
        search, parameters = search_condition(
            query,
            set_number="s.set_number_norm",
            fields=[
                "s.title",
                """COALESCE(
                    cc.corrected_theme,
                    CASE
                        WHEN t.rel_path='Official Catalog'
                        THEN 'Official-only review'
                        ELSE t.name
                    END
                )""",
                "COALESCE(cc.corrected_subtheme, child.name)",
            ],
        )
        search_clause = f" AND {search}" if search else ""
        return database.query_all(
            f"""
            SELECT t.id,
                CASE
                    WHEN t.rel_path='Official Catalog'
                    THEN 'Official-only review'
                    ELSE t.name
                END AS name,
                t.rel_path,
                COUNT(DISTINCT s.id) AS set_count
            FROM themes t
            LEFT JOIN themes child ON child.parent_id=t.id
                AND child.missing_since IS NULL
            LEFT JOIN sets s ON s.theme_id=child.id
                AND s.missing_since IS NULL
            LEFT JOIN catalog_corrections cc ON cc.set_id=s.id
            WHERE t.parent_id IS NULL AND t.missing_since IS NULL
                {search_clause}
            GROUP BY t.id
            ORDER BY t.sort_name
            """,
            tuple(parameters),
        )

    @app.get("/api/themes/{theme_id}/subthemes")
    def subthemes(
        theme_id: int,
        query: str | None = None,
    ) -> list[dict[str, Any]]:
        search, search_parameters = search_condition(
            query,
            set_number="s.set_number_norm",
            fields=[
                "s.title",
                """COALESCE(
                    cc.corrected_theme,
                    CASE
                        WHEN parent.rel_path='Official Catalog'
                        THEN 'Official-only review'
                        ELSE parent.name
                    END
                )""",
                "COALESCE(cc.corrected_subtheme, t.name)",
            ],
        )
        search_clause = f" AND {search}" if search else ""
        return database.query_all(
            f"""
            SELECT t.id,
                CASE
                    WHEN parent.rel_path='Official Catalog'
                    THEN COALESCE(MAX(cc.corrected_subtheme), t.name)
                    ELSE t.name
                END AS name,
                t.rel_path,
                COUNT(s.id) AS set_count
            FROM themes t
            JOIN themes parent ON parent.id=t.parent_id
            LEFT JOIN sets s ON s.theme_id=t.id AND s.missing_since IS NULL
            LEFT JOIN catalog_corrections cc ON cc.set_id=s.id
            WHERE t.parent_id=? AND t.missing_since IS NULL
                {search_clause}
            GROUP BY t.id
            ORDER BY t.sort_name
            """,
            tuple([theme_id, *search_parameters]),
        )

    @app.get("/api/sets")
    def sets(
        theme_id: int | None = None,
        root_theme_id: int | None = None,
        query: str | None = None,
        favorites: bool = False,
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, Any]:
        limit = min(max(limit, 1), 250)
        offset = max(offset, 0)
        parameters: list[Any] = []
        joins = """
            JOIN themes filter_theme ON filter_theme.id=s.theme_id
            JOIN themes filter_parent ON filter_parent.id=filter_theme.parent_id
            LEFT JOIN catalog_corrections cc ON cc.set_id=s.id
        """
        conditions = ["s.missing_since IS NULL"]
        order = "s.set_number_norm, s.title"
        if favorites:
            joins += " JOIN favorites fav ON fav.set_id=s.id "
        if theme_id is not None:
            conditions.append("s.theme_id=?")
            parameters.append(theme_id)
        elif root_theme_id is not None:
            conditions.append("filter_theme.parent_id=?")
            parameters.append(root_theme_id)
        search, search_parameters = search_condition(
            query,
            set_number="s.set_number_norm",
            fields=[
                "s.title",
                """COALESCE(
                    cc.corrected_theme,
                    CASE
                        WHEN filter_parent.rel_path='Official Catalog'
                        THEN 'Official-only review'
                        ELSE filter_parent.name
                    END
                )""",
                "COALESCE(cc.corrected_subtheme, filter_theme.name)",
            ],
        )
        if search:
            conditions.append(search)
            parameters.extend(search_parameters)
            order, order_parameters = search_order(
                query,
                set_number="s.set_number_norm",
                title="s.title",
            )
        else:
            order_parameters = []
        where = " AND ".join(conditions)
        total = database.query_one(
            f"SELECT COUNT(*) AS count FROM sets s {joins} WHERE {where}",
            tuple(parameters),
        )
        rows = database.query_all(
            f"""
            SELECT s.id, s.set_number, s.title, s.rel_dir,
                COALESCE(cc.corrected_subtheme, t.name) AS subtheme,
                COALESCE(
                    cc.corrected_theme,
                    CASE
                        WHEN parent.rel_path='Official Catalog'
                        THEN 'Official-only review'
                        ELSE parent.name
                    END
                ) AS theme,
                EXISTS(SELECT 1 FROM favorites f WHERE f.set_id=s.id) AS favorite,
                (SELECT id FROM archive_files af
                    WHERE af.set_id=s.id AND af.kind='image'
                        AND af.missing_since IS NULL
                    ORDER BY af.ordinal LIMIT 1) AS representative_image_id,
                (SELECT COUNT(*) FROM archive_files af
                    WHERE af.set_id=s.id AND af.kind='booklet'
                        AND af.missing_since IS NULL) AS booklet_count
            FROM sets s
            JOIN themes t ON t.id=s.theme_id
            JOIN themes parent ON parent.id=t.parent_id
            {joins}
            WHERE {where}
            ORDER BY {order}
            LIMIT ? OFFSET ?
            """,
            tuple([*parameters, *order_parameters, limit, offset]),
        )
        availability = metadata_catalog.image_availability(
            [str(row["set_number"]) for row in rows]
        )
        managed = media_catalog.representative_availability(
            [str(row["set_number"]) for row in rows]
        )
        for row in rows:
            row["metadata_image_available"] = availability.get(
                str(row["set_number"]),
                False,
            )
            row["managed_image_available"] = managed.get(
                str(row["set_number"]),
                False,
            )
        return {"items": rows, "total": total["count"] if total else 0}

    @app.get("/api/ui/last-viewed-set")
    def get_last_viewed_set() -> dict[str, str] | None:
        return database.get_state("last_viewed_set")

    @app.put("/api/ui/last-viewed-set", status_code=204)
    def put_last_viewed_set(value: LastViewedSetInput) -> Response:
        database.set_state(
            "last_viewed_set",
            {
                "set_number": value.set_number.strip(),
                "view_mode": value.view_mode,
            },
        )
        state_changed()
        return Response(status_code=204)

    @app.get("/api/sets/{set_id}")
    def set_detail(set_id: int) -> dict[str, Any]:
        row = database.query_one(
            """
            SELECT s.id, s.set_number, s.title, s.rel_dir,
                COALESCE(cc.corrected_subtheme, t.name) AS subtheme,
                COALESCE(
                    cc.corrected_theme,
                    CASE
                        WHEN parent.rel_path='Official Catalog'
                        THEN 'Official-only review'
                        ELSE parent.name
                    END
                ) AS theme,
                EXISTS(SELECT 1 FROM favorites f WHERE f.set_id=s.id) AS favorite
            FROM sets s
            JOIN themes t ON t.id=s.theme_id
            JOIN themes parent ON parent.id=t.parent_id
            LEFT JOIN catalog_corrections cc ON cc.set_id=s.id
            WHERE s.id=? AND s.missing_since IS NULL
            """,
            (set_id,),
        )
        if not row:
            raise HTTPException(status_code=404, detail="Set not found.")
        row["files"] = database.query_all(
            """
            SELECT id, kind, display_name, size_bytes, revision
            FROM archive_files
            WHERE set_id=? AND missing_since IS NULL
            ORDER BY kind, ordinal, display_name
            """,
            (set_id,),
        )
        last_read = database.query_one(
            """
            SELECT af.id
            FROM reading_state rs
            JOIN archive_files af ON af.id=rs.booklet_file_id
            WHERE af.set_id=? AND af.kind='booklet' AND af.missing_since IS NULL
            ORDER BY rs.updated_at DESC, af.id
            LIMIT 1
            """,
            (set_id,),
        )
        row["last_booklet_id"] = last_read["id"] if last_read else None
        with database.transaction() as connection:
            connection.execute(
                """
                INSERT INTO recent_sets(set_id, last_opened_at, open_count)
                VALUES (?, ?, 1)
                ON CONFLICT(set_id) DO UPDATE SET
                    last_opened_at=excluded.last_opened_at,
                    open_count=open_count+1
                """,
                (set_id, utc_now()),
            )
        state_changed()
        return row

    def file_record(file_id: int, expected_kind: str | None = None) -> dict[str, Any]:
        row = database.query_one(
            """
            SELECT id, set_id, kind, rel_path, display_name,
                size_bytes, mtime_ns, revision
            FROM archive_files
            WHERE id=? AND missing_since IS NULL
            """,
            (file_id,),
        )
        if not row or (expected_kind and row["kind"] != expected_kind):
            raise HTTPException(status_code=404, detail="Content not found.")
        return row

    @app.api_route(
        "/api/booklets/{file_id}/content", methods=["GET", "HEAD"]
    )
    def booklet_content(file_id: int, request: Request) -> Response:
        row = file_record(file_id, "booklet")
        path = confined_path(paths.archive_root, row["rel_path"])
        if path.suffix.lower() != ".pdf":
            raise HTTPException(status_code=415, detail="Content is not a PDF.")
        etag = f'"{row["revision"]}"'
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers={"ETag": etag})
        response = RfcFileResponse(
            path,
            media_type="application/pdf",
            filename=row["display_name"],
            content_disposition_type="inline",
        )
        response.headers["Cache-Control"] = "private, no-cache"
        response.headers["ETag"] = etag
        return response

    @app.get("/api/images/{file_id}")
    def image_content(file_id: int, thumbnail: bool = False) -> Response:
        row = file_record(file_id, "image")
        source = confined_path(paths.archive_root, row["rel_path"])
        if not thumbnail:
            return FileResponse(
                source,
                filename=row["display_name"],
                content_disposition_type="inline",
                headers={"Cache-Control": "private, no-cache"},
            )

        key = thumbnail_key(
            row["rel_path"], row["size_bytes"], row["mtime_ns"], 480, 360
        )
        destination = paths.cache_dir / "thumbnails" / f"{key}.webp"
        if not destination.exists():
            Image.MAX_IMAGE_PIXELS = 80_000_000
            descriptor, temporary_name = tempfile.mkstemp(
                prefix=f"{key}.", suffix=".tmp", dir=destination.parent
            )
            os.close(descriptor)
            temporary = Path(temporary_name)
            try:
                with Image.open(source) as image:
                    image = ImageOps.exif_transpose(image)
                    image.thumbnail((480, 360), Image.Resampling.LANCZOS)
                    if image.mode not in {"RGB", "RGBA"}:
                        image = image.convert("RGB")
                    image.save(temporary, format="WEBP", quality=82, method=4)
                atomic_replace(temporary, destination)
            except Exception:
                temporary.unlink(missing_ok=True)
                raise
        return FileResponse(
            destination,
            media_type="image/webp",
            headers={"Cache-Control": "public, max-age=31536000, immutable"},
        )

    @app.put("/api/favorites/{set_id}", status_code=204)
    def add_favorite(set_id: int) -> Response:
        with database.transaction() as connection:
            connection.execute(
                "INSERT OR IGNORE INTO favorites(set_id, created_at) VALUES (?, ?)",
                (set_id, utc_now()),
            )
        state_changed()
        return Response(status_code=204)

    @app.delete("/api/favorites/{set_id}", status_code=204)
    def remove_favorite(set_id: int) -> Response:
        with database.transaction() as connection:
            connection.execute("DELETE FROM favorites WHERE set_id=?", (set_id,))
        state_changed()
        return Response(status_code=204)

    @app.get("/api/recent")
    def recent(limit: int = 30) -> list[dict[str, Any]]:
        return database.query_all(
            """
            SELECT s.id, s.set_number, s.title, r.last_opened_at, r.open_count
            FROM recent_sets r JOIN sets s ON s.id=r.set_id
            ORDER BY r.last_opened_at DESC LIMIT ?
            """,
            (min(max(limit, 1), 100),),
        )

    @app.get("/api/booklets/{file_id}/reading-state")
    def get_reading_state(file_id: int) -> dict[str, Any] | None:
        file_record(file_id, "booklet")
        return database.query_one(
            "SELECT * FROM reading_state WHERE booklet_file_id=?", (file_id,)
        )

    @app.put("/api/booklets/{file_id}/reading-state", status_code=204)
    def put_reading_state(file_id: int, state: ReadingState) -> Response:
        row = file_record(file_id, "booklet")
        revision = state.file_revision if state.file_revision == row["revision"] else row["revision"]
        with database.transaction() as connection:
            connection.execute(
                """
                INSERT INTO reading_state(
                    booklet_file_id, page_number, scale_value,
                    scroll_left, scroll_top, rotation, file_revision, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(booklet_file_id) DO UPDATE SET
                    page_number=excluded.page_number,
                    scale_value=excluded.scale_value,
                    scroll_left=excluded.scroll_left,
                    scroll_top=excluded.scroll_top,
                    rotation=excluded.rotation,
                    file_revision=excluded.file_revision,
                    updated_at=excluded.updated_at
                """,
                (
                    file_id,
                    state.page_number,
                    state.scale_value,
                    state.scroll_left,
                    state.scroll_top,
                    state.rotation,
                    revision,
                    utc_now(),
                ),
            )
        state_changed()
        return Response(status_code=204)

    @app.get("/api/booklets/{file_id}/bookmarks")
    def bookmarks(file_id: int) -> list[dict[str, Any]]:
        file_record(file_id, "booklet")
        return database.query_all(
            "SELECT * FROM bookmarks WHERE booklet_file_id=? ORDER BY page_number, id",
            (file_id,),
        )

    @app.post("/api/booklets/{file_id}/bookmarks")
    def add_bookmark(file_id: int, value: BookmarkInput) -> dict[str, Any]:
        file_record(file_id, "booklet")
        with database.transaction() as connection:
            cursor = connection.execute(
                """
                INSERT INTO bookmarks(booklet_file_id, page_number, label, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (file_id, value.page_number, value.label, utc_now()),
            )
            bookmark_id = cursor.lastrowid
        state_changed()
        return database.query_one("SELECT * FROM bookmarks WHERE id=?", (bookmark_id,))

    @app.put("/api/bookmarks/{bookmark_id}")
    def update_bookmark(bookmark_id: int, value: BookmarkInput) -> dict[str, Any]:
        with database.transaction() as connection:
            connection.execute(
                "UPDATE bookmarks SET page_number=?, label=? WHERE id=?",
                (value.page_number, value.label, bookmark_id),
            )
        row = database.query_one("SELECT * FROM bookmarks WHERE id=?", (bookmark_id,))
        if not row:
            raise HTTPException(status_code=404, detail="Bookmark not found.")
        state_changed()
        return row

    @app.delete("/api/bookmarks/{bookmark_id}", status_code=204)
    def delete_bookmark(bookmark_id: int) -> Response:
        with database.transaction() as connection:
            connection.execute("DELETE FROM bookmarks WHERE id=?", (bookmark_id,))
        state_changed()
        return Response(status_code=204)

    @app.get("/api/booklets/{file_id}/notes")
    def notes(file_id: int) -> list[dict[str, Any]]:
        file_record(file_id, "booklet")
        return database.query_all(
            "SELECT * FROM page_notes WHERE booklet_file_id=? ORDER BY page_number, id",
            (file_id,),
        )

    @app.post("/api/booklets/{file_id}/notes")
    def add_note(file_id: int, value: NoteInput) -> dict[str, Any]:
        file_record(file_id, "booklet")
        timestamp = utc_now()
        with database.transaction() as connection:
            cursor = connection.execute(
                """
                INSERT INTO page_notes(
                    booklet_file_id, page_number, body, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (file_id, value.page_number, value.body, timestamp, timestamp),
            )
            note_id = cursor.lastrowid
        state_changed()
        return database.query_one("SELECT * FROM page_notes WHERE id=?", (note_id,))

    @app.put("/api/notes/{note_id}")
    def update_note(note_id: int, value: NoteInput) -> dict[str, Any]:
        with database.transaction() as connection:
            connection.execute(
                """
                UPDATE page_notes
                SET page_number=?, body=?, updated_at=?
                WHERE id=?
                """,
                (value.page_number, value.body, utc_now(), note_id),
            )
        state_changed()
        row = database.query_one("SELECT * FROM page_notes WHERE id=?", (note_id,))
        if not row:
            raise HTTPException(status_code=404, detail="Note not found.")
        return row

    @app.delete("/api/notes/{note_id}", status_code=204)
    def delete_note(note_id: int) -> Response:
        with database.transaction() as connection:
            connection.execute("DELETE FROM page_notes WHERE id=?", (note_id,))
        state_changed()
        return Response(status_code=204)

    @app.post("/api/system/reindex")
    def reindex(full: bool = True) -> dict[str, Any]:
        started = indexer.start(full=full)
        LOGGER.info("manual reindex requested full=%s started=%s", full, started)
        return {"started": started}

    @app.post("/api/system/backup")
    def backup() -> dict[str, Any]:
        timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        destination = paths.backups_dir / f"viewer-{timestamp}.sqlite3"
        database.backup(destination)
        _prune_backups(paths.backups_dir)
        LOGGER.info("manual backup created file=%s", destination.name)
        return {"file": destination.name}

    @app.get("/api/system/export")
    def export_state() -> Response:
        payload = _export_state(database)
        return Response(
            content=json.dumps(payload, indent=2),
            media_type="application/json",
            headers={
                "Content-Disposition": "attachment; filename=lego-viewer-state.json"
            },
        )

    @app.post("/api/system/import")
    async def import_state(file: UploadFile = File(...)) -> dict[str, Any]:
        data = await file.read()
        if len(data) > 10_000_000:
            raise HTTPException(status_code=413, detail="Import file is too large.")
        try:
            payload = json.loads(data)
        except json.JSONDecodeError as error:
            raise HTTPException(status_code=400, detail="Invalid JSON import.") from error
        if payload.get("schema_version") != 1:
            raise HTTPException(status_code=400, detail="Unsupported import version.")
        backup()
        imported = _import_state(database, payload)
        LOGGER.info("state import completed records=%d", imported)
        return {"imported": imported}

    @app.post("/api/diagnostics/client-error", status_code=204)
    def client_error(error: ClientError) -> Response:
        LOGGER.warning(
            "browser error context=%s message=%s",
            error.context.replace("\n", " "),
            error.message.replace("\n", " "),
        )
        return Response(status_code=204)

    @app.get("/api/system/logs/latest")
    def latest_log() -> Response:
        if not log_path.exists():
            raise HTTPException(status_code=404, detail="Log file is unavailable.")
        return FileResponse(
            log_path,
            media_type="text/plain",
            filename="lego-viewer.log",
        )

    @app.post("/api/system/quit", status_code=204)
    def quit_viewer() -> Response:
        LOGGER.info("shutdown requested by browser")
        if app.state.shutdown_callback:
            app.state.shutdown_callback()
        return Response(status_code=204)

    if paths.static_dir.exists():
        app.mount(
            "/assets",
            StaticFiles(directory=paths.static_dir / "assets"),
            name="assets",
        )
        pdfjs_dir = paths.static_dir / "pdfjs"
        if pdfjs_dir.exists():
            app.mount("/pdfjs", StaticFiles(directory=pdfjs_dir), name="pdfjs")

        @app.get("/{path:path}")
        def frontend(path: str) -> Response:
            requested = paths.static_dir / path
            if path and requested.is_file():
                return FileResponse(requested)
            return FileResponse(
                paths.static_dir / "index.html",
                headers={"Cache-Control": "no-cache"},
            )

    return app


def _export_state(database: Database) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "exported_at": utc_now(),
        "favorites": database.query_all(
            "SELECT s.rel_dir AS set_path, f.created_at FROM favorites f JOIN sets s ON s.id=f.set_id"
        ),
        "recent": database.query_all(
            "SELECT s.rel_dir AS set_path, r.last_opened_at, r.open_count FROM recent_sets r JOIN sets s ON s.id=r.set_id"
        ),
        "reading_state": database.query_all(
            """
            SELECT af.rel_path AS booklet_path, rs.page_number, rs.scale_value,
                rs.scroll_left, rs.scroll_top, rs.rotation, rs.file_revision,
                rs.updated_at
            FROM reading_state rs JOIN archive_files af ON af.id=rs.booklet_file_id
            """
        ),
        "bookmarks": database.query_all(
            """
            SELECT af.rel_path AS booklet_path, b.page_number, b.label, b.created_at
            FROM bookmarks b JOIN archive_files af ON af.id=b.booklet_file_id
            """
        ),
        "notes": database.query_all(
            """
            SELECT af.rel_path AS booklet_path, n.page_number, n.body,
                n.created_at, n.updated_at
            FROM page_notes n JOIN archive_files af ON af.id=n.booklet_file_id
            """
        ),
        "duplicate_review_decisions": database.query_all(
            """
            SELECT group_id, group_fingerprint, decision,
                selected_sha256, updated_at
            FROM duplicate_review_decisions
            ORDER BY group_id
            """
        ),
    }


def _import_state(database: Database, payload: dict[str, Any]) -> int:
    imported = 0
    with database.transaction() as connection:
        for item in payload.get("favorites", []):
            connection.execute(
                """
                INSERT OR IGNORE INTO favorites(set_id, created_at)
                SELECT id, ? FROM sets WHERE rel_dir=?
                """,
                (item.get("created_at", utc_now()), item["set_path"]),
            )
            imported += 1
        for item in payload.get("recent", []):
            connection.execute(
                """
                INSERT INTO recent_sets(set_id, last_opened_at, open_count)
                SELECT id, ?, ? FROM sets WHERE rel_dir=?
                ON CONFLICT(set_id) DO UPDATE SET
                    last_opened_at=excluded.last_opened_at,
                    open_count=excluded.open_count
                """,
                (
                    item["last_opened_at"],
                    max(int(item.get("open_count", 1)), 1),
                    item["set_path"],
                ),
            )
            imported += 1
        for item in payload.get("reading_state", []):
            connection.execute(
                """
                INSERT INTO reading_state(
                    booklet_file_id, page_number, scale_value, scroll_left,
                    scroll_top, rotation, file_revision, updated_at
                )
                SELECT id, ?, ?, ?, ?, ?, ?, ? FROM archive_files WHERE rel_path=?
                ON CONFLICT(booklet_file_id) DO UPDATE SET
                    page_number=excluded.page_number,
                    scale_value=excluded.scale_value,
                    scroll_left=excluded.scroll_left,
                    scroll_top=excluded.scroll_top,
                    rotation=excluded.rotation,
                    file_revision=excluded.file_revision,
                    updated_at=excluded.updated_at
                """,
                (
                    max(int(item.get("page_number", 1)), 1),
                    item.get("scale_value", "page-fit"),
                    float(item.get("scroll_left", 0)),
                    float(item.get("scroll_top", 0)),
                    int(item.get("rotation", 0)),
                    item.get("file_revision", ""),
                    item.get("updated_at", utc_now()),
                    item["booklet_path"],
                ),
            )
            imported += 1
        for table, key in (("bookmarks", "label"), ("page_notes", "body")):
            source_key = "bookmarks" if table == "bookmarks" else "notes"
            for item in payload.get(source_key, []):
                if table == "bookmarks":
                    connection.execute(
                        """
                        INSERT INTO bookmarks(booklet_file_id, page_number, label, created_at)
                        SELECT id, ?, ?, ? FROM archive_files WHERE rel_path=?
                        """,
                        (
                            max(int(item.get("page_number", 1)), 1),
                            item[key],
                            item.get("created_at", utc_now()),
                            item["booklet_path"],
                        ),
                    )
                else:
                    connection.execute(
                        """
                        INSERT INTO page_notes(
                            booklet_file_id, page_number, body, created_at, updated_at
                        )
                        SELECT id, ?, ?, ?, ? FROM archive_files WHERE rel_path=?
                        """,
                        (
                            max(int(item.get("page_number", 1)), 1),
                            item[key],
                            item.get("created_at", utc_now()),
                            item.get("updated_at", utc_now()),
                            item["booklet_path"],
                        ),
                    )
                imported += 1
        for item in payload.get("duplicate_review_decisions", []):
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
                    item["group_id"],
                    item["group_fingerprint"],
                    item["decision"],
                    item.get("selected_sha256"),
                    item.get("updated_at", utc_now()),
                ),
            )
            imported += 1
    return imported


def _prune_backups(directory: Path) -> None:
    files = sorted(directory.glob("viewer-*.sqlite3"), reverse=True)
    keep: set[Path] = set(files[:7])
    weekly: set[tuple[int, int]] = set()
    monthly: set[tuple[int, int]] = set()
    for path in files[7:]:
        modified = datetime.fromtimestamp(path.stat().st_mtime, UTC)
        week = modified.isocalendar()[:2]
        month = (modified.year, modified.month)
        if week not in weekly and len(weekly) < 4:
            weekly.add(week)
            keep.add(path)
        if month not in monthly and len(monthly) < 12:
            monthly.add(month)
            keep.add(path)
    for path in files:
        if path not in keep:
            path.unlink(missing_ok=True)
