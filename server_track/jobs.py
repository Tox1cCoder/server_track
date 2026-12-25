"""Print, copy and scan jobs, kept for good because the printer forgets them after a while."""
import logging
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import astuple, dataclass
from sqlite3 import Row
from typing import Any

from server_track.store import PAGE_SIZE, Store

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    number INTEGER NOT NULL,
    printer_time TEXT NOT NULL,
    at REAL NOT NULL,
    machine TEXT NOT NULL,
    name TEXT NOT NULL,
    pages INTEGER NOT NULL,
    copies INTEGER NOT NULL,
    error TEXT NOT NULL,
    UNIQUE (kind, number, printer_time)
);
CREATE INDEX IF NOT EXISTS jobs_at ON jobs(at);
CREATE INDEX IF NOT EXISTS jobs_name ON jobs(name);
"""
READ_SECONDS = 600
# Repeated wrong passwords can lock the account on the printer.
LOGIN_RETRY_SECONDS = 3600


@dataclass(frozen=True)
class Job:
    kind: str
    number: int
    # As the printer writes it: identifies the job even when its clock is corrected later.
    printer_time: str
    at: float
    machine: str
    name: str
    pages: int
    copies: int
    error: str


@dataclass
class JobFilter:
    machine: str = ""
    kind: str = ""
    since: float = 0
    until: float = 1e12
    page: int = 1


@dataclass
class Total:
    jobs: int = 0
    pages: int = 0


class JobLog:
    def __init__(self, store: Store):
        self._store = store
        with store.db() as db:
            db.executescript(SCHEMA)

    def add(self, jobs: Iterable[Job]) -> int:
        """Keep the jobs not seen before, and return how many there were."""
        with self._store.db() as db:
            before = db.total_changes
            db.executemany(
                "INSERT OR IGNORE INTO jobs"
                " (kind, number, printer_time, at, machine, name, pages, copies, error)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", [astuple(job) for job in jobs])
            return db.total_changes - before

    @staticmethod
    def _where(f: JobFilter) -> tuple[str, list[Any]]:
        # Scans are files on the scan drive, so the list of changes already shows them.
        where = "kind <> 'scan' AND at >= ? AND at < ?"
        args: list[Any] = [f.since, f.until]
        for column, value in (("machine", f.machine), ("kind", f.kind)):
            if value:
                where += f" AND {column} = ?"
                args.append(value)
        return where, args

    def jobs(self, f: JobFilter) -> tuple[list[Row], bool]:
        """One page of jobs, newest first, and whether another page follows."""
        where, args = self._where(f)
        with self._store.db() as db:
            rows = db.execute(
                f"SELECT * FROM jobs WHERE {where} ORDER BY at DESC, id LIMIT ? OFFSET ?",
                (*args, PAGE_SIZE + 1, (f.page - 1) * PAGE_SIZE)).fetchall()
        return rows[:PAGE_SIZE], len(rows) > PAGE_SIZE

    def totals(self, f: JobFilter) -> dict[str, Total]:
        """Jobs and printed pages of each kind."""
        where, args = self._where(f)
        with self._store.db() as db:
            return {r["kind"]: Total(r["n"], r["pages"]) for r in db.execute(
                "SELECT kind, COUNT(*) AS n, SUM(pages) AS pages FROM jobs"
                f" WHERE {where} GROUP BY kind", args)}

    def period(self, f: JobFilter) -> tuple[float | None, float | None]:
        """When the first and the last matching job happened."""
        where, args = self._where(f)
        with self._store.db() as db:
            first, last = db.execute(
                f"SELECT MIN(at), MAX(at) FROM jobs WHERE {where}", args).fetchone()
            return first, last

    def machines(self) -> list[str]:
        with self._store.db() as db:
            return [r["machine"] for r in db.execute(
                "SELECT DISTINCT machine FROM jobs WHERE kind <> 'scan' AND machine <> ''"
                " ORDER BY machine COLLATE NOCASE")]

    def scanned_by(self, paths: Iterable[str]) -> str:
        """The machine account that scanned a file, given every path the file has had."""
        names = {path.rsplit("/", 1)[-1].rpartition(".")[0] for path in paths} - {""}
        marks = ", ".join("?" * len(names))
        with self._store.db() as db:
            row = db.execute(
                f"SELECT machine FROM jobs WHERE kind = 'scan' AND name IN ({marks}) LIMIT 1",
                list(names)).fetchone()
        return row["machine"] if row else ""


class JobReader(threading.Thread):
    """Copies the printer's log now and then, before the printer forgets it."""

    def __init__(
        self, log_: JobLog, store: Store, read: Callable[[], list[Job]],
        rejected: type[Exception],
    ):
        super().__init__(name="printer", daemon=True)
        self._log, self._store, self._read, self._rejected = log_, store, read, rejected
        self._stopping = threading.Event()

    def stop(self) -> None:
        self._stopping.set()

    def run(self) -> None:
        while not self._stopping.wait(self.step()):
            pass

    def step(self) -> float:
        """Read once and return the pause before the next time."""
        try:
            new = self._log.add(self._read())
        except Exception as exc:  # The loop must outlive any single failure.
            log.warning("Không đọc được nhật ký máy in: %s", exc)
            self._store.set_meta(print_error=f"{type(exc).__name__}: {exc}")
            return LOGIN_RETRY_SECONDS if isinstance(exc, self._rejected) else READ_SECONDS
        if new:
            log.info("Thêm %d lệnh từ nhật ký máy in", new)
        self._store.set_meta(print_error="", print_at=time.time())
        return READ_SECONDS
