"""Web application: login, security headers and page routes."""
import hmac
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, Form, Request
from fastapi.responses import PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from server_track.auth import Throttle, check_password
from server_track.config import Settings
from server_track.jobs import JobLog
from server_track.pages import content_router, file_router, page_router
from server_track.print_pages import print_router
from server_track.render import Clock, Pages
from server_track.store import Store
from server_track.users import MachineUsers

SESSION_SECONDS = 12 * 3600
PAGE_POLICY = (
    "default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none';"
    " form-action 'self'; frame-ancestors 'self'"
)
# The viewer draws untrusted documents. It is also sandboxed by the page that embeds it, so it
# has no access to the session; this policy keeps documents from loading or sending anything.
VIEWER_POLICY = (
    "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline';"
    " img-src data: blob:; font-src data: blob:; base-uri 'none'; form-action 'none';"
    " frame-ancestors 'self'"
)


class LoginRequired(Exception):
    pass


def require_login(request: Request) -> None:
    if request.session.get("user") != request.app.state.settings.web_user:
        raise LoginRequired


def login_router(settings: Settings, pages: Pages) -> APIRouter:
    router = APIRouter()
    throttle = Throttle()

    @router.get("/login")
    def login_page(request: Request) -> Response:
        return pages.bare(request, "login.html", error="")

    @router.post("/login")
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
        return pages.bare(request, "login.html", status, error=error)

    @router.post("/logout")
    def logout(request: Request) -> Response:
        request.session.clear()
        return RedirectResponse("/login", 303)

    return router


def add_headers(request: Request, response: Response) -> None:
    path, headers = request.url.path, response.headers
    headers["X-Content-Type-Options"] = "nosniff"
    headers["X-Frame-Options"] = "SAMEORIGIN"
    headers["Referrer-Policy"] = "same-origin"
    if path.startswith("/static/"):
        versioned = "v" in request.query_params or "/vendor/" in path or "/fonts/" in path
        headers["Cache-Control"] = f"max-age={31536000 if versioned else 3600}"
        # The sandboxed viewer has no origin of its own, and these files hold nothing private.
        headers["Access-Control-Allow-Origin"] = "*"
        return
    headers["Cache-Control"] = "no-store"
    if not path.startswith("/version/"):  # Would break the browser's own PDF viewer.
        headers["Content-Security-Policy"] = VIEWER_POLICY if path == "/viewer" else PAGE_POLICY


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
        add_headers(request, response)
        return response

    @app.exception_handler(LoginRequired)
    async def to_login(request: Request, exc: LoginRequired) -> Response:
        return RedirectResponse("/login", 303)

    @app.get("/healthz")
    def healthz() -> Response:
        return PlainTextResponse("ok")

    clock = Clock(settings.timezone)
    pages = Pages(store, clock, MachineUsers(settings.users_file), bool(settings.printer_url))
    jobs = JobLog(store)

    @app.get("/viewer")
    def viewer(request: Request) -> Response:
        return pages.bare(request, "viewer.html")

    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"))
    app.include_router(login_router(settings, pages))
    guarded = [Depends(require_login)]
    app.include_router(page_router(store, pages, clock), dependencies=guarded)
    app.include_router(file_router(store, jobs, pages), dependencies=guarded)
    app.include_router(print_router(store, jobs, pages, clock), dependencies=guarded)
    app.include_router(content_router(store), dependencies=guarded)
    return app
