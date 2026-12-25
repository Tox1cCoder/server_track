"""Compare the scan server with the last known state and record what changed."""
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from server_track.source import Entry, FetchError, Listing, Session, Source
from server_track.store import LiveFile, Store


@dataclass
class ScanResult:
    files: int = 0
    changes: int = 0
    unsettled: bool = False
    shares: set[str] = field(default_factory=set)
    errors: list[str] = field(default_factory=list)


class Tracker:
    """Changes count only once two scans in a row agree on them.

    That keeps half-written scans out of the history, and lets both halves of a rename
    (one path gone, another new) be confirmed by the same scan.
    """

    def __init__(
        self, source: Source, store: Store, min_free_bytes: int,
        clock: Callable[[], float] = time.time,
    ):
        self.source, self.store = source, store
        self.min_free_bytes = min_free_bytes
        self.clock = clock
        self._pending: dict[str, tuple[int, float]] = {}
        self._missing: set[str] = set()

    def scan(self) -> ScanResult:
        with self.source.session() as session:
            listing = session.walk()
            self.store.start_baseline(listing.entries, self.clock())
            self.store.save_folders(listing.folders, complete=not listing.failed)
            live = self.store.live_files()
            result = ScanResult(files=len(listing.entries), shares=listing.shares)
            result.errors = [f"{path}: {why}" for path, why in listing.failed.items()]
            result.errors += self._lost_shares(live, listing)

            ready = self._settled_changes(live, listing, result)
            gone = self._settled_deletions(live, listing, result)
            for entry in ready:
                self._capture(session, entry, live, gone, result)
        for file in gone.values():
            self.store.delete_file(file, self.clock())
            result.changes += 1
        return result

    @staticmethod
    def _lost_shares(live: dict[str, LiveFile], listing: Listing) -> list[str]:
        lost = {path.split("/")[0] for path in live} - listing.shares
        return [f"{share}: không còn thấy share này" for share in sorted(lost)]

    def _settled_changes(
        self, live: dict[str, LiveFile], listing: Listing, result: ScanResult
    ) -> list[Entry]:
        changed = [
            e for e in listing.entries.values()
            if e.path not in live or live[e.path].signature != e.signature
        ]
        ready = [e for e in changed if self._pending.get(e.path) == e.signature]
        self._pending = {e.path: e.signature for e in changed}
        result.unsettled |= len(ready) < len(changed)
        return ready

    def _settled_deletions(
        self, live: dict[str, LiveFile], listing: Listing, result: ScanResult
    ) -> dict[str, LiveFile]:
        missing = {p for p in live if p not in listing.entries and listing.readable(p)}
        gone = {p: live[p] for p in missing & self._missing}
        self._missing = missing
        result.unsettled |= len(gone) < len(missing)
        return gone

    def _capture(
        self, session: Session, entry: Entry, live: dict[str, LiveFile],
        gone: dict[str, LiveFile], result: ScanResult,
    ) -> None:
        if self.store.free_bytes() - entry.size < self.min_free_bytes:
            result.errors.append(f"{entry.path}: chưa lưu vì ổ server sắp đầy")
            return
        with self.store.temp_file() as tmp:
            try:
                if not session.fetch(entry, tmp):
                    result.unsettled = True
                    return
            except FetchError as exc:
                result.errors.append(f"{entry.path}: {exc}")
                return
            sha256 = self.store.save_blob(tmp)
        result.changes += self._record(entry, sha256, live, gone)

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
