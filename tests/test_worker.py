import threading
import time

import pytest

from server_track.source import LoginError
from server_track.worker import LOGIN_RETRY_SECONDS, SETTLE_SECONDS, Worker


class FakeWatch:
    listening = True
    proven = False


@pytest.fixture
def watches():
    return {}


@pytest.fixture
def changed():
    return threading.Event()


@pytest.fixture
def worker(tracker, store, changed, watches):
    def watch(share):
        assert share not in watches
        watches[share] = FakeWatch()
        return watches[share]
    return Worker(tracker, store, changed, watch, scan_seconds=60, idle_scan_seconds=300)


def test_rescans_soon_until_changes_settle(source, worker):
    source.put("users/PC01/a.pdf", b"one")
    assert worker.step() == (SETTLE_SECONDS, False)
    assert worker.step() == (60, True)


def test_failure_is_shown_and_cleared_after_recovery(source, store, worker):
    source.offline = True
    assert worker.step() == (60, False)
    assert "offline" in store.meta()["scan_error"]
    assert "scan_at" not in store.meta()
    source.offline = False
    worker.step()
    assert store.meta()["scan_error"] == ""


def test_wrong_password_waits_long_enough_to_avoid_lockout(tracker, worker, monkeypatch):
    def refuse():
        raise LoginError("refused")
    monkeypatch.setattr(tracker, "scan", refuse)
    assert worker.step() == (LOGIN_RETRY_SECONDS, False)


def test_each_share_is_watched_once_including_new_ones(source, worker, watches):
    worker.step()
    source.shares.add("share")
    worker.step()
    worker.step()
    assert list(watches) == ["users", "share"]


def test_scans_rarely_only_while_notifications_are_proven(worker, watches):
    assert worker.step() == (60, True)
    watches["users"].proven = True
    assert worker.step() == (300, True)
    watches["users"].listening = False
    assert worker.step() == (60, True)


def test_notification_triggers_a_scan_before_the_interval(store, worker, changed):
    worker.start()
    try:
        deadline = time.time() + 5
        while "scan_at" not in store.meta() and time.time() < deadline:
            time.sleep(0.02)
        first = store.meta()["scan_at"]
        while store.meta()["scan_at"] == first and time.time() < deadline:
            changed.set()
            time.sleep(0.02)
        assert store.meta()["scan_at"] != first
    finally:
        worker.stop()
    assert not worker.is_alive()
