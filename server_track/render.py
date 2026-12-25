"""Template environment: filters, file kinds and health text."""
import hashlib
import time
from collections.abc import Iterable
from datetime import datetime, timedelta
from itertools import groupby
from pathlib import Path
from sqlite3 import Row
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import Request
from fastapi.templating import Jinja2Templates

from server_track.store import Store

HERE = Path(__file__).parent
STALE_SECONDS = 900
KINDS = {
    "added": "Thêm", "modified": "Sửa", "deleted": "Xóa",
    "renamed": "Đổi tên", "baseline": "Có sẵn",
}
SIGNS = {"added": "+", "modified": "~", "deleted": "−", "renamed": "→", "baseline": "•"}
# How the browser shows each format. PDF and images are displayed by the browser itself; the
# others are drawn by scripts in an isolated frame. HTML and SVG can run code: download only.
PREVIEWS = {
    "pdf": ("pdf",),
    "image": ("png", "jpg", "jpeg", "gif", "webp", "bmp"),
    "docx": ("docx",),
    "sheet": ("xlsx", "xlsm", "xlsb", "xls", "ods", "csv"),
    "text": ("txt", "log", "md", "json", "xml", "ini"),
}
PREVIEW_OF = {ext: kind for kind, exts in PREVIEWS.items() for ext in exts}


def extension(path: str) -> str:
    return Path(path).suffix.lower().lstrip(".")


def preview_kind(path: str) -> str:
    return PREVIEW_OF.get(extension(path), "none")


def file_family(path: str) -> str:
    """Colour group of the file badge."""
    ext = extension(path)
    if ext in ("doc", "docx"):
        return "word"
    kind = preview_kind(path)
    return kind if kind in ("pdf", "image", "sheet") else "other"


def human_size(size: float) -> str:
    for unit in ("B", "KB", "MB"):
        if size < 1024:
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.2f} GB"


def ago(seconds: float) -> str:
    if seconds < 60:
        return "vừa xong"
    if seconds < 3600:
        return f"{seconds // 60:.0f} phút trước"
    if seconds < 86400:
        return f"{seconds // 3600:.0f} giờ trước"
    return f"{seconds // 86400:.0f} ngày trước"


def health_problem(meta: dict[str, str], now: float) -> str:
    """Why the data shown may be out of date, or an empty string."""
    if meta.get("scan_error"):
        return f"Không đọc được ổ scan: {meta['scan_error']}"
    if "scan_at" not in meta:
        return "Đang quét lần đầu, dữ liệu chưa đầy đủ."
    if now - float(meta["scan_at"]) > STALE_SECONDS:
        return "Hơn 15 phút chưa quét được ổ scan. Dữ liệu có thể đã cũ."
    return ""


def health(store: Store) -> dict[str, str]:
    meta, now = store.meta(), time.time()
    scanned = f"Quét {ago(now - float(meta['scan_at']))}" if "scan_at" in meta else "Đang quét"
    return {"problem": health_problem(meta, now), "scanned": scanned}


class Clock:
    """Dates in the office time zone."""

    def __init__(self, zone: str):
        self.tz = ZoneInfo(zone)

    def at(self, stamp: float | str) -> datetime:
        return datetime.fromtimestamp(float(stamp), self.tz)

    def day_start(self, value: str, plus_days: int = 0) -> float | None:
        try:
            day = datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=self.tz)
            return (day + timedelta(days=plus_days)).timestamp()
        except (ValueError, OverflowError):
            return None

    def day_label(self, stamp: float) -> str:
        day = self.at(stamp).date()
        days_ago = (self.at(time.time()).date() - day).days
        date = day.strftime("%d/%m/%Y")
        return {0: f"Hôm nay, {date}", 1: f"Hôm qua, {date}"}.get(days_ago, date)

    def by_day(self, events: Iterable[Row]) -> list[tuple[str, list[Row]]]:
        return [(d, list(rows)) for d, rows in groupby(events, lambda e: self.day_label(e["at"]))]


class Pages:
    """Renders templates with the values every page shares."""

    def __init__(self, store: Store, clock: Clock):
        self._store = store
        self._templates = Jinja2Templates(HERE / "templates")
        self._versions: dict[str, str] = {}
        env = self._templates.env
        env.filters.update(
            size=human_size,
            when=lambda t: clock.at(t).strftime("%d/%m/%Y %H:%M"),
            day=lambda t: clock.at(t).strftime("%d/%m/%Y"),
            time=lambda t: clock.at(t).strftime("%H:%M"),
            basename=lambda p: p.rsplit("/", 1)[-1],
            parent=lambda p: p.rpartition("/")[0],
        )
        env.globals.update(
            KINDS=KINDS, SIGNS=SIGNS, asset=self._asset, extension=extension,
            preview_kind=preview_kind, file_family=file_family,
        )

    def _asset(self, name: str) -> str:
        """URL that changes with the content, so browsers can cache it for good."""
        if name not in self._versions:
            content = (HERE / "static" / name).read_bytes()
            self._versions[name] = hashlib.sha256(content).hexdigest()[:10]
        return f"/static/{name}?v={self._versions[name]}"

    def bare(self, request: Request, name: str, status: int = 200, **values: Any) -> Any:
        return self._templates.TemplateResponse(request, name, values, status)

    def page(self, request: Request, name: str, section: str, **values: Any) -> Any:
        newest = self._store.changes_after(0)[1]
        return self.bare(
            request, name, section=section, health=health(self._store), newest=newest, **values)
