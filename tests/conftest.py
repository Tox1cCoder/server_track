"""An in-memory scan server, so the tracker is tested without a network."""
from contextlib import contextmanager

import pytest

from server_track.source import Entry, FetchError, Listing
from server_track.store import EventFilter, Store
from server_track.tracker import Tracker


class FakeSource:
    def __init__(self):
        self.files: dict[str, tuple[bytes, float]] = {}
        self.shares = {"users"}
        self.failed: dict[str, str] = {}
        self.locked: set[str] = set()
        self.offline = False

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

    def fetch(self, entry, out):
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


@pytest.fixture
def tracker(source, store):
    return Tracker(source, store, min_free_bytes=0)


@pytest.fixture
def settle(tracker):
    def run():
        tracker.scan()
        return tracker.scan()
    return run


@pytest.fixture
def log(store):
    """Events oldest first as (kind, path, old_path)."""
    def read(**kw):
        rows, _ = store.events(EventFilter(**kw))
        return [(r["kind"], r["path"], r["old_path"]) for r in reversed(rows)]
    return read
