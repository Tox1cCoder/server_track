"""Metadata in SQLite and file contents in a content-addressed blob folder."""
import hashlib
import os
import shutil
import sqlite3
import tempfile
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    id INTEGER PRIMARY KEY,
    path TEXT NOT NULL,
    version_id INTEGER,
    deleted_at REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS files_live ON files(path) WHERE deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS files_path ON files(path);
CREATE TABLE IF NOT EXISTS versions (
    id INTEGER PRIMARY KEY,
    file_id INTEGER NOT NULL REFERENCES files(id),
    sha256 TEXT NOT NULL,
    size INTEGER NOT NULL,
    mtime REAL NOT NULL,
    captured_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS versions_file ON versions(file_id);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    file_id INTEGER NOT NULL REFERENCES files(id),
    version_id INTEGER NOT NULL REFERENCES versions(id),
    kind TEXT NOT NULL,
    grp TEXT NOT NULL,
    path TEXT NOT NULL,
    old_path TEXT,
    at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS events_at ON events(at);
CREATE INDEX IF NOT EXISTS events_file ON events(file_id);
CREATE TABLE IF NOT EXISTS folders (path TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS baseline (path TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

CHUNK = 1024 * 1024
PAGE_SIZE = 100


def group_of(path: str) -> str:
    """Machine folder of a file: 'share/folder', or just the share for files in its root."""
    parts = path.split("/")
    return "/".join(parts[:2]) if len(parts) > 2 else parts[0]


@dataclass(frozen=True)
class LiveFile:
    id: int
    path: str
    size: int
    mtime: float
    sha256: str

    @property
    def signature(self) -> tuple[int, float]:
        return self.size, self.mtime


@dataclass(frozen=True)
class EventFilter:
    group: str = ""
    kind: str = ""
    text: str = ""
    since: float | None = None
    until: float | None = None
    page: int = 1


@dataclass
class GroupRow:
    path: str
    files: int = 0
    deleted: int = 0
    size: int = 0
    newest: float | None = None
    changes: int = 0


@dataclass
class FolderRow:
    name: str
    path: str
    files: int = 0
    deleted: int = 0
    last_change: float | None = None


class Store:
    def __init__(self, root: Path):
        self.root = root
        self.blobs = root / "blobs"
        self.tmp = root / "tmp"
        self.blobs.mkdir(parents=True, exist_ok=True)
        # A crash mid-download leaves partial files behind; none can be in use at startup.
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.tmp.mkdir(exist_ok=True)
        with self._db() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.root / "track.db", timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    # Blobs

    def new_temp(self) -> Path:
        handle, name = tempfile.mkstemp(dir=self.tmp)
        os.close(handle)
        return Path(name)

    def save_blob(self, file: Path) -> str:
        """Copy a file into the blob folder and return its SHA-256."""
        with file.open("rb") as content:
            digest = hashlib.file_digest(content, "sha256").hexdigest()
            target = self.blob_path(digest)
            if not target.exists():
                target.parent.mkdir(exist_ok=True)
                partial = target.with_suffix(".partial")
                content.seek(0)
                with partial.open("wb") as out:
                    shutil.copyfileobj(content, out, CHUNK)
                    out.flush()
                    os.fsync(out.fileno())
                os.replace(partial, target)
        return digest

    def blob_path(self, sha256: str) -> Path:
        return self.blobs / sha256[:2] / sha256

    def free_bytes(self) -> int:
        return shutil.disk_usage(self.root).free

    # Writes made by the tracker

    def live_files(self) -> dict[str, LiveFile]:
        with self._db() as db:
            rows = db.execute(
                "SELECT f.id, f.path, v.size, v.mtime, v.sha256 FROM files f"
                " JOIN versions v ON v.id = f.version_id WHERE f.deleted_at IS NULL"
            )
            return {r["path"]: LiveFile(**dict(r)) for r in rows}

    def add_file(self, path: str, sha256: str, size: int, mtime: float, now: float) -> str:
        """Record a new file, continuing the history of a deleted one at the same path."""
        with self._db() as db:
            old = db.execute(
                "SELECT id FROM files WHERE path = ? ORDER BY deleted_at DESC LIMIT 1", (path,)
            ).fetchone()
            if old:
                file_id = old["id"]
            else:
                file_id = db.execute("INSERT INTO files(path) VALUES (?)", (path,)).lastrowid
            in_baseline = db.execute("DELETE FROM baseline WHERE path = ?", (path,)).rowcount
            kind = "baseline" if in_baseline else "added"
            self._new_version(db, file_id, path, kind, sha256, size, mtime, now)
        return kind

    def add_vanished(
        self, path: str, sha256: str, size: int, mtime: float, seen: float, now: float
    ) -> None:
        """Record a file that came and went; an empty hash means its content was not saved."""
        self.add_file(path, sha256, size, mtime, seen)
        self.delete_file(self.live_files()[path], now)

    def modify_file(
        self, live: LiveFile, sha256: str, size: int, mtime: float, now: float
    ) -> bool:
        """Record new content. Returns False when only the timestamp changed."""
        with self._db() as db:
            if sha256 == live.sha256:
                db.execute(
                    "UPDATE versions SET mtime = ?"
                    " WHERE id = (SELECT version_id FROM files WHERE id = ?)",
                    (mtime, live.id),
                )
                return False
            self._new_version(db, live.id, live.path, "modified", sha256, size, mtime, now)
            return True

    @staticmethod
    def _new_version(
        db: sqlite3.Connection, file_id: int, path: str, kind: str,
        sha256: str, size: int, mtime: float, now: float,
    ) -> None:
        version_id = db.execute(
            "INSERT INTO versions(file_id, sha256, size, mtime, captured_at)"
            " VALUES (?, ?, ?, ?, ?)", (file_id, sha256, size, mtime, now),
        ).lastrowid
        db.execute(
            "UPDATE files SET version_id = ?, deleted_at = NULL WHERE id = ?",
            (version_id, file_id),
        )
        Store._event(db, file_id, kind, path, None, now)

    @staticmethod
    def _event(
        db: sqlite3.Connection, file_id: int, kind: str, path: str,
        old_path: str | None, now: float,
    ) -> None:
        db.execute(
            "INSERT INTO events(file_id, version_id, kind, grp, path, old_path, at)"
            " SELECT id, version_id, ?, ?, ?, ?, ? FROM files WHERE id = ?",
            (kind, group_of(path), path, old_path, now, file_id),
        )

    def rename_file(self, live: LiveFile, path: str, mtime: float, now: float) -> None:
        with self._db() as db:
            db.execute("UPDATE files SET path = ? WHERE id = ?", (path, live.id))
            db.execute(
                "UPDATE versions SET mtime = ?"
                " WHERE id = (SELECT version_id FROM files WHERE id = ?)", (mtime, live.id),
            )
            db.execute("DELETE FROM baseline WHERE path = ?", (path,))
            self._event(db, live.id, "renamed", path, live.path, now)

    def delete_file(self, live: LiveFile, now: float) -> None:
        with self._db() as db:
            db.execute("UPDATE files SET deleted_at = ? WHERE id = ?", (now, live.id))
            self._event(db, live.id, "deleted", live.path, None, now)

    def start_baseline(self, paths: Iterable[str], now: float) -> None:
        """Remember which files predate tracking so they are not reported as added."""
        with self._db() as db:
            if db.execute("SELECT 1 FROM meta WHERE key = 'baseline_at'").fetchone():
                return
            db.executemany("INSERT INTO baseline VALUES (?)", ((p,) for p in paths))
            db.execute("INSERT INTO meta VALUES ('baseline_at', ?)", (str(now),))

    def save_folders(self, folders: Iterable[str], complete: bool) -> None:
        folders = set(folders)
        with self._db() as db:
            known = {r["path"] for r in db.execute("SELECT path FROM folders")}
            if folders == known or (not complete and folders <= known):
                return  # The usual case: no write, so an idle app leaves the disk alone.
            if complete:
                db.execute("DELETE FROM folders")
            db.executemany("INSERT OR IGNORE INTO folders VALUES (?)", ((f,) for f in folders))

    def set_meta(self, **values: Any) -> None:
        with self._db() as db:
            db.executemany(
                "INSERT INTO meta VALUES (?, ?)"
                " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                [(k, str(v)) for k, v in values.items()],
            )

    # Reads made by the web pages

    def meta(self) -> dict[str, str]:
        with self._db() as db:
            return {r["key"]: r["value"] for r in db.execute("SELECT key, value FROM meta")}

    def events(self, f: EventFilter) -> tuple[list[sqlite3.Row], bool]:
        """One page of events, newest first, and whether another page follows."""
        where, args = ["1"], []
        conditions: list[tuple[str, Any]] = [
            ("e.kind = ?", f.kind),
            ("instr(casefold(e.path), ?)", f.text.casefold()),
            ("e.at >= ?", f.since), ("e.at < ?", f.until),
        ]
        for clause, value in conditions:
            if value not in ("", None):
                where.append(clause)
                args.append(value)
        if f.group:
            # A file moved elsewhere still belongs in the history of the folder it left.
            where.append("(instr(e.path, ?) = 1 OR instr(e.old_path, ?) = 1)")
            args += [f"{f.group}/"] * 2
        if not f.kind:
            where.append("e.kind <> 'baseline'")
        with self._db() as db:
            db.create_function("casefold", 1, str.casefold, deterministic=True)
            rows = db.execute(
                "SELECT e.*, v.size, v.sha256,"
                " (SELECT p.size FROM versions p WHERE p.file_id = e.file_id"
                " AND p.id < e.version_id ORDER BY p.id DESC LIMIT 1) AS old_size"
                " FROM events e JOIN versions v ON v.id = e.version_id"
                f" WHERE {' AND '.join(where)} ORDER BY e.id DESC LIMIT ? OFFSET ?",
                (*args, PAGE_SIZE + 1, (f.page - 1) * PAGE_SIZE),
            ).fetchall()
        return rows[:PAGE_SIZE], len(rows) > PAGE_SIZE

    def groups(self) -> list[str]:
        with self._db() as db:
            folders = {r["path"] for r in db.execute("SELECT path FROM folders")}
            used = {r["grp"] for r in db.execute("SELECT DISTINCT grp FROM events")}
        return sorted({f for f in folders if f.count("/") == 1} | used, key=str.casefold)

    def group_rows(self, changes_since: float) -> list[GroupRow]:
        """Every machine folder with its totals, including empty folders."""
        rows = {path: GroupRow(path) for path in self.groups()}
        with self._db() as db:
            for r in db.execute(
                "SELECT f.path, f.deleted_at, v.size, v.mtime FROM files f"
                " JOIN versions v ON v.id = f.version_id"
            ):
                row = rows.setdefault(group_of(r["path"]), GroupRow(group_of(r["path"])))
                if r["deleted_at"]:
                    row.deleted += 1
                    continue
                row.files += 1
                row.size += r["size"]
                row.newest = max(row.newest or 0, r["mtime"])
            for r in db.execute(
                "SELECT grp, COUNT(*) AS n FROM events"
                " WHERE kind <> 'baseline' AND at >= ? GROUP BY grp", (changes_since,)
            ):
                rows.setdefault(r["grp"], GroupRow(r["grp"])).changes = r["n"]
        return sorted(rows.values(), key=lambda x: x.path.casefold())

    def kind_counts(self, since: float) -> dict[str, int]:
        with self._db() as db:
            return {r["kind"]: r["n"] for r in db.execute(
                "SELECT kind, COUNT(*) AS n FROM events WHERE at >= ? GROUP BY kind", (since,))}

    def changes_after(self, event_id: int) -> tuple[int, int]:
        """How many changes came after an event, and the newest event id."""
        with self._db() as db:
            row = db.execute(
                "SELECT COUNT(*) FILTER (WHERE id > ? AND kind <> 'baseline') AS n,"
                " COALESCE(MAX(id), 0) AS latest FROM events WHERE id >= ?", (event_id, event_id)
            ).fetchone()
            return row["n"], max(row["latest"], event_id)

    def newest_files(self, limit: int) -> list[sqlite3.Row]:
        with self._db() as db:
            return db.execute(
                "SELECT f.id, f.path, f.deleted_at, f.version_id, v.size, v.mtime, v.sha256"
                " FROM files f JOIN versions v ON v.id = f.version_id WHERE f.deleted_at IS NULL"
                " ORDER BY v.mtime DESC LIMIT ?", (limit,)
            ).fetchall()

    def search(self, text: str, limit: int) -> list[sqlite3.Row]:
        """Files whose path contains the text, deleted ones included, newest first."""
        with self._db() as db:
            db.create_function("casefold", 1, str.casefold, deterministic=True)
            return db.execute(
                "SELECT f.id, f.path, f.deleted_at, f.version_id, v.size, v.mtime, v.sha256"
                " FROM files f JOIN versions v ON v.id = f.version_id"
                " WHERE instr(casefold(f.path), ?) ORDER BY v.mtime DESC LIMIT ?",
                (text.casefold(), limit),
            ).fetchall()

    def browse(self, path: str, deleted: bool) -> tuple[list[FolderRow], list[sqlite3.Row]]:
        """Direct sub-folders and files of a folder; an empty path lists the shares."""
        prefix = f"{path}/" if path else ""
        # "0" is the character after "/", so this range is exactly the paths below the folder.
        inside, bounds = ("path > ? AND path < ?", (prefix, f"{path}0")) if path else ("1", ())
        folders: dict[str, FolderRow] = {}
        files = []
        with self._db() as db:
            for r in db.execute(f"SELECT path FROM folders WHERE {inside}", bounds):
                name = r["path"][len(prefix):].split("/")[0]
                folders.setdefault(name, FolderRow(name, prefix + name))
            rows = db.execute(
                "SELECT f.id, f.path, f.deleted_at, f.version_id, v.size, v.mtime, v.sha256,"
                " (SELECT COUNT(*) FROM versions x WHERE x.file_id = f.id) AS version_count,"
                " (SELECT MAX(at) FROM events x WHERE x.file_id = f.id AND x.kind <> 'baseline')"
                " AS last_change FROM files f JOIN versions v ON v.id = f.version_id"
                f" WHERE {inside}", bounds,
            ).fetchall()
        for r in rows:
            if r["deleted_at"] and not deleted:
                continue
            name, _, rest = r["path"][len(prefix):].partition("/")
            if not rest:
                files.append(r)
                continue
            folder = folders.setdefault(name, FolderRow(name, prefix + name))
            folder.deleted += bool(r["deleted_at"])
            folder.files += not r["deleted_at"]
            if r["last_change"]:
                folder.last_change = max(folder.last_change or 0, r["last_change"])
        return (
            sorted(folders.values(), key=lambda x: x.name.casefold()),
            sorted(files, key=lambda x: x["path"].casefold()),
        )

    def file(self, file_id: int) -> tuple[sqlite3.Row, list[sqlite3.Row]] | None:
        """A file and its events, newest first."""
        with self._db() as db:
            row = db.execute("SELECT * FROM files WHERE id = ?", (file_id,)).fetchone()
            if not row:
                return None
            history = db.execute(
                "SELECT e.*, v.size, v.mtime, v.sha256 FROM events e"
                " JOIN versions v ON v.id = e.version_id WHERE e.file_id = ? ORDER BY e.id DESC",
                (file_id,),
            ).fetchall()
            return row, history

    def version(self, version_id: int) -> sqlite3.Row | None:
        """A version with the path it had when it was captured."""
        with self._db() as db:
            return db.execute(
                "SELECT v.*, e.path FROM versions v JOIN events e ON e.version_id = v.id"
                " WHERE v.id = ? ORDER BY e.id LIMIT 1", (version_id,)
            ).fetchone()

    def stats(self) -> dict[str, int]:
        with self._db() as db:
            row = db.execute(
                "SELECT (SELECT COUNT(*) FROM files WHERE deleted_at IS NULL) AS live,"
                " (SELECT COUNT(*) FROM files WHERE deleted_at IS NOT NULL) AS deleted,"
                " (SELECT COUNT(*) FROM versions) AS versions,"
                " (SELECT COALESCE(SUM(size), 0) FROM"
                "   (SELECT DISTINCT sha256, size FROM versions)) AS stored_bytes"
            ).fetchone()
            return dict(row)
