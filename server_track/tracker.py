"""Compare the scan server with the last known state and record what changed."""
import logging
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path

from server_track.notices import Action, Notice
from server_track.source import Entry, FetchError, Listing, Session, Source, ignored
from server_track.store import LiveFile, Store

log = logging.getLogger(__name__)

SETTLE_SECONDS = 3
# Larger files are only copied once they stop changing, not at every step of an upload.
EARLY_COPY_BYTES = 200 * 1024 * 1024
# Above this size a file that keeps growing is not copied again every second.
COPY_OFTEN_BYTES = 5 * 1024 * 1024
# Looking at files one by one is only faster than a full scan while there are few of them.
MAX_LOOKED_AT = 50


@dataclass
class ScanResult:
    files: int = 0
    changes: int = 0
    unsettled: bool = False
    needs_scan: bool = False
    shares: set[str] = field(default_factory=set)
    errors: list[str] = field(default_factory=list)


@dataclass
class EarlyCopy:
    """Content saved as soon as a file appears, in case it is gone a moment later."""

    entry: Entry
    file: Path
    at: float


@dataclass
class Candidate:
    """A new or changed file that has not been recorded yet."""

    entry: Entry
    since: float
    copy: EarlyCopy | None = None
    failed: bool = False


@dataclass
class FolderTime:
    """When a folder last changed, and when that was seen and the folder read, by our clock."""

    time: float
    seen: float
    read: float = 0


class Tracker:
    """Records a change once it has been stable for a few seconds.

    That keeps half-written scans out of the history, and lets both halves of a rename (one path
    gone, another new) be recorded together. Files that vanish before then are recorded too.
    """

    def __init__(
        self, source: Source, store: Store, min_free_bytes: int,
        clock: Callable[[], float] = time.time,
    ):
        self.source, self.store = source, store
        self.min_free_bytes = min_free_bytes
        self.clock = clock
        self._pending: dict[str, Candidate] = {}
        self._missing: dict[str, float] = {}
        self._folders: dict[str, FolderTime] = {}

    @property
    def open_paths(self) -> set[str]:
        """Paths waiting to settle. Failed ones wait for the next notice or full scan."""
        return {p for p, c in self._pending.items() if not c.failed} | self._missing.keys()

    def scan(self, interrupted: Callable[[], bool] = lambda: False) -> ScanResult:
        """Compare the whole scan server. Raises Interrupted, unchanged, when asked to give way."""
        started = self.clock()
        with self.source.session() as session:
            listing = session.walk(interrupted)
            self._folders = {p: f for p, f in self._folders.items() if p in listing.times}
            self._remember(listing, started)
            self.store.start_baseline(listing.entries, self.clock())
            self.store.save_folders(listing.folders, complete=not listing.failed)
            live = self.store.live_files()
            result = ScanResult(files=len(listing.entries), shares=listing.shares)
            result.errors = [f"{path}: {why}" for path, why in listing.failed.items()]
            lost = {path.split("/")[0] for path in live} - listing.shares
            result.errors += [f"{share}: không còn thấy share này" for share in sorted(lost)]
            known = set(self._pending)
            self._compare(session, listing, live, known, result, early=False)
        return result

    def sweep(self, shares: Iterable[str]) -> ScanResult:
        """Find out what changed in these shares, and copy new files on the spot.

        Nothing is recorded yet: `check` does that once the files have settled or vanished.
        """
        everything = self.store.live_files()
        parents = self._parents()
        with self.source.session() as session:
            for share in sorted(shares):
                for listing in session.sweep(share, self._unchanged, parents):
                    now = self.clock()
                    self._remember(listing, now)
                    for folder in listing.folders:
                        below = {p: f for p, f in everything.items() if p.startswith(f"{folder}/")}
                        self._settled_changes(session, listing, below, early=True)
                        for path in below:
                            child = "/".join(path.split("/")[:folder.count("/") + 2])
                            if child not in listing.entries and child not in listing.times:
                                self._missing.setdefault(path, now)
        return ScanResult(unsettled=bool(self.open_paths))

    def _parents(self) -> dict[str, float]:
        """Folders with subfolders, and the latest change anywhere below them."""
        latest: dict[str, float] = {}
        for folder, known in self._folders.items():
            above = parent(folder)
            while above:
                latest[above] = max(latest.get(above, 0), known.time)
                above = parent(above)
        return latest

    def _remember(self, listing: Listing, seen: float) -> None:
        for folder, changed in listing.times.items():
            if folder not in self._folders or self._folders[folder].time != changed:
                self._folders[folder] = FolderTime(changed, seen)
        for folder in listing.folders & self._folders.keys():
            self._folders[folder].read = self.clock()

    def _unchanged(self, folder: str) -> bool:
        """Folder times can be whole seconds, so one read right after a change proves nothing."""
        known = self._folders[folder]
        return known.read - known.seen >= SETTLE_SECONDS

    def check(self, notices: Iterable[Notice]) -> ScanResult:
        """Compare only the files named in the notices and those still waiting to settle."""
        notices = [n for n in notices if not (ignored_path(n.path) and ignored_path(n.old_path))]
        named, appeared = self._follow(notices)
        waiting = self.open_paths
        scope = named | (waiting if len(waiting) <= MAX_LOOKED_AT else set())
        result = ScanResult()
        with self.source.session() as session:
            listing = session.look(scope)
            everything = self.store.live_files()
            live = {p: everything[p] for p in scope if p in everything}
            # Notices about a folder say nothing about the files that came or went with it.
            new_folders = listing.folders & {n.path for n in notices if n.action != Action.CHANGED}
            gone = [f"{p}/" for p in scope if p not in listing.entries and p not in live]
            result.needs_scan = bool(new_folders) or any(
                path.startswith(folder) for folder in gone for path in everything)
            known = (self._pending.keys() | appeared) & scope
            self._compare(session, listing, live, known, result, early=True)
        return result

    def _follow(self, notices: Iterable[Notice]) -> tuple[set[str], set[str]]:
        """Paths to look at, and those that did not exist before."""
        named, appeared = set(), set()
        for n in notices:
            named |= {p for p in (n.path, n.old_path) if p and not ignored_path(p)}
            if n.action == Action.ADDED:
                appeared.add(n.path)
            if n.action != Action.RENAMED:
                continue
            if n.old_path in appeared or ignored_path(n.old_path):
                appeared.discard(n.old_path)
                appeared.add(n.path)
            moved = self._pending.pop(n.old_path, None)
            self._drop(n.path)
            if moved and ignored_path(n.path):
                self._pending[n.old_path] = moved
                self._drop(n.old_path)
            elif moved:
                moved.entry = replace(moved.entry, path=n.path)
                if moved.copy:
                    moved.copy.entry = replace(moved.copy.entry, path=n.path)
                self._pending[n.path] = moved
        return named, {p for p in appeared if not ignored_path(p)}

    def _compare(
        self, session: Session, listing: Listing, live: dict[str, LiveFile], known: set[str],
        result: ScanResult, *, early: bool,
    ) -> None:
        now = self.clock()
        for path in known:
            if path not in listing.entries and path not in listing.folders:
                if listing.readable(path):
                    result.changes += self._record_vanished(path, live, now)
        ready = self._settled_changes(session, listing, live, early)
        gone = self._settled_deletions(listing, live, now)
        for candidate in ready:
            result.changes += self._capture(session, candidate, live, gone, result)
        for file in gone.values():
            self.store.delete_file(file, self.clock())
            result.changes += 1
        result.unsettled = bool(self.open_paths)

    def _settled_changes(
        self, session: Session, listing: Listing, live: dict[str, LiveFile], early: bool
    ) -> list[Candidate]:
        ready = []
        for entry in listing.entries.values():
            if entry.path in live and live[entry.path].signature == entry.signature:
                self._drop(entry.path)
                continue
            now = self.clock()
            candidate = self._pending.setdefault(entry.path, Candidate(entry, now))
            if candidate.entry != entry:
                candidate.entry, candidate.since = entry, now
            if early:
                self._copy_early(session, candidate, now)
            if now - candidate.since >= SETTLE_SECONDS:
                ready.append(candidate)
        return ready

    def _settled_deletions(
        self, listing: Listing, live: dict[str, LiveFile], now: float
    ) -> dict[str, LiveFile]:
        gone = {}
        for path, file in live.items():
            if path in listing.entries or not listing.readable(path):
                self._missing.pop(path, None)
            elif now - self._missing.setdefault(path, now) >= SETTLE_SECONDS:
                gone[path] = file
                del self._missing[path]
        return gone

    # Content

    def _room_for(self, size: int) -> bool:
        return self.store.free_bytes() - size >= self.min_free_bytes

    def _copy_early(self, session: Session, candidate: Candidate, now: float) -> None:
        entry, old = candidate.entry, candidate.copy
        if entry.size > EARLY_COPY_BYTES or not self._room_for(entry.size):
            return
        if old and old.entry == entry:
            return
        if old and entry.size > COPY_OFTEN_BYTES and now - old.at < SETTLE_SECONDS:
            return
        file = self.store.new_temp()
        try:
            with file.open("wb") as out:
                complete = session.fetch(entry, out)
        except FetchError as exc:  # Usually still open in the program writing it.
            log.info("Chưa chép được %s, sẽ thử lại: %s", entry.path, exc)
            complete = False
        if not complete:
            file.unlink()
            return
        if old:
            old.file.unlink()
        candidate.copy = EarlyCopy(entry, file, now)

    def _drop(self, path: str) -> None:
        candidate = self._pending.pop(path, None)
        if candidate and candidate.copy:
            candidate.copy.file.unlink(missing_ok=True)

    def _content(self, session: Session, candidate: Candidate) -> str | None:
        """Store the settled content and return its hash, or None if it changed meanwhile."""
        entry, copy = candidate.entry, candidate.copy
        if copy and copy.entry == entry:
            return self.store.save_blob(copy.file)
        file = self.store.new_temp()
        try:
            with file.open("wb") as out:
                complete = session.fetch(entry, out)
            return self.store.save_blob(file) if complete else None
        finally:
            file.unlink()

    # Recording

    def _capture(
        self, session: Session, candidate: Candidate, live: dict[str, LiveFile],
        gone: dict[str, LiveFile], result: ScanResult,
    ) -> bool:
        entry = candidate.entry
        try:
            if not self._room_for(entry.size):
                raise FetchError("chưa lưu vì ổ server sắp đầy")
            sha256 = self._content(session, candidate)
        except FetchError as exc:
            candidate.failed = True
            result.errors.append(f"{entry.path}: {exc}")
            return False
        candidate.failed = False
        if sha256 is None:
            candidate.since = self.clock()
            return False
        self._drop(entry.path)
        return self._record(entry, sha256, live, gone)

    def _record(
        self, entry: Entry, sha256: str, live: dict[str, LiveFile], gone: dict[str, LiveFile]
    ) -> bool:
        now = self.clock()
        if entry.path in live:
            return self.store.modify_file(
                live[entry.path], sha256, entry.size, entry.mtime, now)
        origin = self._rename_origin(entry, sha256, gone)
        if origin:
            del gone[origin.path]
            self.store.rename_file(origin, entry.path, entry.mtime, now)
            return True
        return self.store.add_file(entry.path, sha256, entry.size, entry.mtime, now) == "added"

    def _record_vanished(self, path: str, live: dict[str, LiveFile], now: float) -> int:
        """Record a file that is gone before it settled, with its content if it was copied."""
        candidate = self._pending.get(path)
        copy = candidate.copy if candidate and candidate.copy else None
        if copy and candidate and copy.entry != candidate.entry:
            copy = None  # Only part of a file that was still being written.
        changes = 0
        if path in live:
            if copy:  # The last content before the deletion, which is recorded separately.
                sha256, entry = self.store.save_blob(copy.file), copy.entry
                changes = int(self.store.modify_file(
                    live[path], sha256, entry.size, entry.mtime, now))
                live[path] = replace(
                    live[path], sha256=sha256, size=entry.size, mtime=entry.mtime)
        elif candidate or "." in path.rsplit("/", 1)[-1]:  # Otherwise most likely a folder.
            entry = copy.entry if copy else candidate.entry if candidate else Entry(path, 0, now)
            sha256 = self.store.save_blob(copy.file) if copy else ""
            seen = candidate.since if candidate else now
            self.store.add_vanished(path, sha256, entry.size, entry.mtime, seen, now)
            changes = 2
        self._drop(path)
        return changes

    @staticmethod
    def _rename_origin(
        entry: Entry, sha256: str, gone: dict[str, LiveFile]
    ) -> LiveFile | None:
        if entry.size == 0:
            return None  # All empty files look alike.
        same = [f for f in gone.values() if f.sha256 == sha256]
        name = entry.path.rsplit("/", 1)[-1]
        same.sort(key=lambda f: f.path.rsplit("/", 1)[-1] != name)
        return same[0] if same else None


def parent(path: str) -> str:
    return path.rpartition("/")[0]


def ignored_path(path: str) -> bool:
    return not path or ignored(path.rsplit("/", 1)[-1])
