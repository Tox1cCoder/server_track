"""An in-memory scan server, so the tracker is tested without a network."""
from contextlib import contextmanager

import pytest

from server_track.source import Entry, FetchError, Listing
from server_track.store import EventFilter, Store
from server_track.tracker import SETTLE_SECONDS, Tracker


class FakeSource:
    def __init__(self):
        self.files: dict[str, tuple[bytes, float]] = {}
        self.shares = {"users"}
        self.failed: dict[str, str] = {}
        self.locked: set[str] = set()
        self.offline = False
        self.fetched = 0

    def put(self, path, content, mtime=1.0):
        self.files[path] = (content, mtime)

    @contextmanager
    def session(self):
        if self.offline:
            raise ConnectionError("offline")
        yield self

    def walk(self):
        listing = Listing(shares=set(self.shares), failed=dict(self.failed))
        for path, (content, mtime) in self.files.items():
            parts = path.split("/")
            if parts[0] not in self.shares or any(path.startswith(f + "/") for f in self.failed):
                continue
            listing.entries[path] = Entry(path, len(content), mtime)
            listing.folders |= {"/".join(parts[:i]) for i in range(1, len(parts))}
        return listing

    def look(self, paths):
        whole = self.walk()
        found = Listing(shares=whole.shares, failed=whole.failed)
        found.entries = {p: whole.entries[p] for p in paths if p in whole.entries}
        found.folders = whole.folders & set(paths)
        return found

    def fetch(self, entry, out):
        self.fetched += 1
        if entry.path in self.locked:
            raise FetchError("locked")
        out.write(self.files[entry.path][0])
        return True


@pytest.fixture
def source():
    return FakeSource()


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path)


class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def tracker(source, store, clock):
    return Tracker(source, store, 0, clock)


@pytest.fixture
def settle(tracker, clock):
    """Two full scans, far enough apart for changes to count."""
    def run():
        tracker.scan()
        clock.now += SETTLE_SECONDS
        return tracker.scan()
    return run


@pytest.fixture
def log(store):
    """Events oldest first as (kind, path, old_path)."""
    def read(**kw):
        rows, _ = store.events(EventFilter(**kw))
        return [(r["kind"], r["path"], r["old_path"]) for r in reversed(rows)]
    return read
