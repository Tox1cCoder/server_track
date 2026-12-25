"""Web pages for browsing the tracked files."""
import hmac
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Annotated
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from server_track.auth import Throttle, check_password
from server_track.config import Settings
from server_track.store import EventFilter, Store

HERE = Path(__file__).parent
SESSION_SECONDS = 12 * 3600
STALE_SECONDS = 600
KINDS = {
    "added": "Thêm", "modified": "Sửa", "deleted": "Xóa",
    "renamed": "Đổi tên", "baseline": "Mốc ban đầu",
}
SIGNS = {"added": "+", "modified": "~", "deleted": "−", "renamed": "→", "baseline": "•"}
# Only formats that cannot run scripts. HTML and SVG must stay download-only.
VIEWABLE = {
    ".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp",
    ".txt": "text/plain", ".csv": "text/plain", ".log": "text/plain",
}


class LoginRequired(Exception):
    pass


def require_login(request: Request) -> None:
    if request.session.get("user") != request.app.state.settings.web_user:
        raise LoginRequired


def human_size(size: float) -> str:
    for unit in ("B", "KB", "MB"):
        if size < 1024:
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.2f} GB"


def viewable(path: str) -> bool:
    return Path(path).suffix.lower() in VIEWABLE


def health_problem(meta: dict[str, str], now: float) -> str:
    """Why the data shown may be out of date, or an empty string."""
    if meta.get("scan_error"):
        return f"Không đọc được ổ scan: {meta['scan_error']}"
    if "scan_at" not in meta:
        return "Đang quét lần đầu, dữ liệu chưa đầy đủ."
    if now - float(meta["scan_at"]) > STALE_SECONDS:
        return "Hơn 10 phút chưa quét được ổ scan. Dữ liệu có thể đã cũ."
    return ""


def make_templates(tz: ZoneInfo, store: Store) -> Jinja2Templates:
    templates = Jinja2Templates(HERE / "templates")
    env = templates.env
    env.filters["size"] = human_size
    env.filters["when"] = lambda t: datetime.fromtimestamp(float(t), tz).strftime("%d/%m/%Y %H:%M")
    env.filters["basename"] = lambda p: p.rsplit("/", 1)[-1]
    env.filters["parent"] = lambda p: p.rpartition("/")[0]
    env.globals.update(
        KINDS=KINDS, SIGNS=SIGNS, viewable=viewable,
        problem=lambda: health_problem(store.meta(), time.time()),
    )
    return templates


def day_start(value: str, tz: ZoneInfo, plus_days: int = 0) -> float | None:
    try:
        day = datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=tz)
        return (day + timedelta(days=plus_days)).timestamp()
    except (ValueError, OverflowError):
        return None


def crumbs(path: str) -> list[tuple[str, str]]:
    parts = path.split("/") if path else []
    return [(name, "/".join(parts[: i + 1])) for i, name in enumerate(parts)]


def add_login_routes(app: FastAPI, settings: Settings, templates: Jinja2Templates) -> None:
    throttle = Throttle()

    @app.get("/login")
    def login_page(request: Request) -> Response:
        return templates.TemplateResponse(request, "login.html", {"error": ""})

    @app.post("/login")
    def login(
        request: Request, user: Annotated[str, Form()], password: Annotated[str, Form()]
    ) -> Response:
        address = request.client.host if request.client else ""
        if throttle.blocked(address):
            error, status = "Sai quá nhiều lần. Thử lại sau 15 phút.", 429
        else:
            valid = check_password(password, settings.web_password_hash)
            if valid and hmac.compare_digest(user.encode(), settings.web_user.encode()):
                throttle.succeeded(address)
                request.session["user"] = settings.web_user
                return RedirectResponse("/", 303)
            throttle.failed(address)
            error, status = "Sai tài khoản hoặc mật khẩu.", 401
        return templates.TemplateResponse(request, "login.html", {"error": error}, status)

    @app.post("/logout")
    def logout(request: Request) -> Response:
        request.session.clear()
        return RedirectResponse("/login", 303)


def add_page_routes(app: FastAPI, store: Store, templates: Jinja2Templates, tz: ZoneInfo) -> None:
    guarded = [Depends(require_login)]

    @app.get("/", dependencies=guarded)
    def timeline(
        request: Request, group: str = "", kind: str = "", q: str = "",
        since: str = "", until: str = "", page: int = 1,
    ) -> Response:
        page = min(max(page, 1), 1_000_000)
        events, more = store.events(EventFilter(
            group, kind, q.strip(), day_start(since, tz), day_start(until, tz, 1), page))
        chosen = {"group": group, "kind": kind, "q": q, "since": since, "until": until}
        return templates.TemplateResponse(request, "timeline.html", {
            "events": events, "groups": store.groups(), "f": chosen, "page": page, "more": more,
            "query": urlencode({k: v for k, v in chosen.items() if v}),
        })

    @app.get("/browse", dependencies=guarded)
    def browse(request: Request, path: str = "", deleted: bool = False) -> Response:
        path = path.strip("/")
        folders, files = store.browse(path, deleted)
        return templates.TemplateResponse(request, "browse.html", {
            "path": path, "crumbs": crumbs(path), "deleted": deleted,
            "folders": folders, "files": files,
        })

    @app.get("/file/{file_id}", dependencies=guarded)
    def history(request: Request, file_id: int) -> Response:
        found = store.file(file_id)
        if not found:
            raise HTTPException(404)
        file, events = found
        return templates.TemplateResponse(request, "file.html", {
            "file": file, "events": events, "crumbs": crumbs(file["path"].rpartition("/")[0]),
        })

    @app.get("/status", dependencies=guarded)
    def status(request: Request) -> Response:
        return templates.TemplateResponse(request, "status.html", {
            "meta": store.meta(), "stats": store.stats(), "free": store.free_bytes(),
        })


def add_content_routes(app: FastAPI, store: Store) -> None:
    def send(version_id: int, inline: bool) -> FileResponse:
        version = store.version(version_id)
        if not version:
            raise HTTPException(404)
        name = version["path"].rsplit("/", 1)[-1]
        media = VIEWABLE.get(Path(name).suffix.lower()) if inline else None
        if inline and not media:
            raise HTTPException(415, "Loại file này chỉ tải về được.")
        return FileResponse(
            store.blob_path(version["sha256"]), filename=name,
            media_type=media or "application/octet-stream",
            content_disposition_type="inline" if inline else "attachment",
        )

    @app.get("/version/{version_id}/view", dependencies=[Depends(require_login)])
    def view(version_id: int) -> FileResponse:
        return send(version_id, inline=True)

    @app.get("/version/{version_id}/download", dependencies=[Depends(require_login)])
    def download(version_id: int) -> FileResponse:
        return send(version_id, inline=False)


def create_app(settings: Settings, store: Store) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings
    app.add_middleware(
        SessionMiddleware, secret_key=settings.secret_key, session_cookie="server_track",
        max_age=SESSION_SECONDS, same_site="strict",
    )

    @app.middleware("http")
    async def headers(request: Request, call_next):  # type: ignore[no-untyped-def]
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "same-origin"
        if not request.url.path.startswith("/static"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(LoginRequired)
    async def to_login(request: Request, exc: LoginRequired) -> Response:
        return RedirectResponse("/login", 303)

    @app.get("/healthz")
    def healthz() -> Response:
        return PlainTextResponse("ok")

    app.mount("/static", StaticFiles(directory=HERE / "static"))
    tz = ZoneInfo(settings.timezone)
    templates = make_templates(tz, store)
    add_login_routes(app, settings, templates)
    add_page_routes(app, store, templates, tz)
    add_content_routes(app, store)
    return app
