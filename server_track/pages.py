"""Routes for browsing the tracked files. All of them require a login."""
import time
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

from server_track.render import Clock, Pages, health, preview_kind
from server_track.store import EventFilter, GroupRow, Store

WEEK = 7 * 86400
NEWEST_SHOWN = 8
SEARCH_LIMIT = 200
MEDIA = {
    ".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp",
}


class TimelineQuery(BaseModel):
    group: str = ""
    kind: str = ""
    q: str = ""
    since: str = ""
    until: str = ""
    page: int = 1


def crumbs(path: str) -> list[tuple[str, str]]:
    parts = path.split("/") if path else []
    return [(name, "/".join(parts[: i + 1])) for i, name in enumerate(parts)]


def link(filters: dict[str, str], **changes: str | int) -> str:
    """Timeline URL with some filters replaced; empty ones are left out."""
    return "/?" + urlencode({k: v for k, v in (filters | changes).items() if v})


def page_router(store: Store, pages: Pages, clock: Clock) -> APIRouter:
    router = APIRouter()

    @router.get("/")
    def timeline(request: Request, query: Annotated[TimelineQuery, Query()]) -> Response:
        chosen = query.model_dump(exclude={"page"})
        page = min(max(query.page, 1), 1_000_000)
        events, more = store.events(EventFilter(
            query.group, query.kind, query.q.strip(), clock.day_start(query.since),
            clock.day_start(query.until, 1), page))
        plain = page == 1 and not any(chosen.values())
        return pages.page(
            request, "timeline.html", "timeline", days=clock.by_day(events), more=more,
            groups=store.groups(), f=chosen, link=link, page=page, plain=plain,
            counts=store.kind_counts(time.time() - WEEK),
            recent=store.newest_files(NEWEST_SHOWN) if plain else [],
            started=store.meta().get("baseline_at"),
        )

    @router.get("/machines")
    def machines(request: Request) -> Response:
        shares: dict[str, list[GroupRow]] = {}
        for row in store.group_rows(time.time() - WEEK):
            shares.setdefault(row.path.split("/")[0], []).append(row)
        # The share holding the machine folders is the one with the most of them.
        ordered = sorted(shares.items(), key=lambda s: -len(s[1]))
        return pages.page(request, "machines.html", "machines", shares=ordered)

    @router.get("/browse")
    def browse(request: Request, path: str = "", deleted: bool = False) -> Response:
        path = path.strip("/")
        folders, files = store.browse(path, deleted)
        return pages.page(
            request, "browse.html", "browse", path=path, crumbs=crumbs(path), deleted=deleted,
            folders=folders, files=files,
        )

    @router.get("/status")
    def status(request: Request) -> Response:
        return pages.page(
            request, "status.html", "status", meta=store.meta(), stats=store.stats(),
            free=store.free_bytes(),
        )

    @router.get("/api/pulse")
    def pulse(after: int = 0) -> dict[str, str | int]:
        return {"changes": store.changes_after(after)[0], **health(store)}

    return router


def file_router(store: Store, pages: Pages) -> APIRouter:
    router = APIRouter()

    @router.get("/search")
    def search(request: Request, q: str = "") -> Response:
        text = q.strip()
        found = store.search(text, SEARCH_LIMIT + 1) if text else []
        return pages.page(
            request, "search.html", "search", q=text, files=found[:SEARCH_LIMIT],
            more=len(found) > SEARCH_LIMIT,
        )

    @router.get("/file/{file_id}")
    def file(request: Request, file_id: int, v: int = 0, partial: bool = False) -> Response:
        found = store.file(file_id)
        if not found:
            raise HTTPException(404)
        row, events = found
        shown = next((e for e in events if e["version_id"] == v), events[0])
        values: dict[str, Any] = {"file": row, "events": events, "shown": shown}
        if partial:
            return pages.bare(request, "_file.html", **values)
        return pages.page(request, "file.html", "browse", **values)

    return router


def content_router(store: Store) -> APIRouter:
    router = APIRouter()

    def send(version_id: int, inline: bool) -> FileResponse:
        version = store.version(version_id)
        if not version:
            raise HTTPException(404)
        if not version["sha256"]:
            raise HTTPException(410, "Không kịp lưu nội dung file này.")
        name = version["path"].rsplit("/", 1)[-1]
        if inline and preview_kind(name) not in ("pdf", "image"):
            raise HTTPException(415, "Loại file này không mở trực tiếp được.")
        media = MEDIA[Path(name).suffix.lower()] if inline else "application/octet-stream"
        return FileResponse(
            store.blob_path(version["sha256"]), filename=name, media_type=media,
            content_disposition_type="inline" if inline else "attachment",
        )

    @router.get("/version/{version_id}/view")
    def view(version_id: int) -> FileResponse:
        return send(version_id, inline=True)

    @router.get("/version/{version_id}/download")
    def download(version_id: int) -> FileResponse:
        return send(version_id, inline=False)

    return router
