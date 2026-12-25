import time

import pytest

from server_track.notices import Action, Inbox, Notice
from server_track.source import LoginError
from server_track.store import Store
from server_track.tracker import SETTLE_SECONDS
from server_track.worker import (
    LOGIN_RETRY_SECONDS,
    LOOK_SECONDS,
    MAX_INTERRUPTIONS,
    SCAN_AFTER_SWEEP_SECONDS,
    Worker,
)

A = "users/PC01/a.pdf"


class FakeWatch:
    listening = True
    proven = False


@pytest.fixture
def watches():
    return {}


@pytest.fixture
def inbox():
    return Inbox()


@pytest.fixture
def worker(tracker, store, inbox, watches):
    def watch(share):
        assert share not in watches
        watches[share] = FakeWatch()
        return watches[share]
    return Worker(tracker, store, inbox, watch, scan_seconds=60, idle_scan_seconds=300)


@pytest.fixture
def pauses(worker, monkeypatch):
    seen = []
    monkeypatch.setattr(worker._stopping, "wait", seen.append)
    return seen


def test_looks_again_soon_until_changes_settle(source, worker, clock):
    source.put(A, b"one")
    assert worker.step() == LOOK_SECONDS
    clock.now += SETTLE_SECONDS
    assert worker.step() > 50


def test_notices_are_handled_without_a_full_scan(source, store, worker, inbox, clock, log):
    worker.step()
    scanned = store.meta()["scan_at"]
    source.put(A, b"one")
    inbox.post([Notice(Action.ADDED, A)])
    worker.step()
    del source.files[A]
    inbox.post([Notice(Action.REMOVED, A)])
    worker.step()
    assert log() == [("added", A, None), ("deleted", A, None)]
    assert store.meta()["scan_at"] == scanned


def test_notices_waiting_when_a_full_scan_is_due_are_not_lost(worker, inbox, log):
    worker.step()
    inbox.post([Notice(Action.ADDED, A), Notice(Action.REMOVED, A)])
    inbox.rescan()
    worker.step()
    assert log() == [("added", A, None), ("deleted", A, None)]


def test_unnamed_change_is_copied_at_once_and_followed_by_a_full_scan(
        source, store, worker, inbox, log):
    worker.step()
    scanned = store.meta()["scan_at"]
    source.put(A, b"one")
    inbox.sweep("users")
    assert worker.step() == LOOK_SECONDS
    del source.files[A]
    inbox.sweep("users")
    assert worker.step() <= SCAN_AFTER_SWEEP_SECONDS
    assert log() == [("added", A, None), ("deleted", A, None)]
    assert store.version(1)["sha256"]
    assert store.meta()["scan_at"] == scanned


def test_full_scan_gives_way_to_new_changes_but_not_forever(
        source, store, tracker, worker, inbox, monkeypatch):
    worker.step()
    scanned = store.meta()["scan_at"]
    scan = tracker.scan

    def busy(interrupted):
        inbox.sweep("users")  # Someone changes a file whenever a full scan starts.
        return scan(interrupted)
    monkeypatch.setattr(tracker, "scan", busy)
    inbox.rescan()
    for _ in range(MAX_INTERRUPTIONS):
        assert worker.step() == 0
        assert store.meta()["scan_at"] == scanned
    worker.step()
    assert store.meta()["scan_at"] != scanned


def test_failure_is_shown_and_cleared_after_recovery(source, store, worker, pauses):
    source.offline = True
    worker.step()
    assert pauses == [60]
    assert "offline" in store.meta()["scan_error"]
    assert "scan_at" not in store.meta()
    source.offline = False
    worker.step()
    assert store.meta()["scan_error"] == ""


def test_wrong_password_waits_long_enough_to_avoid_lockout(tracker, worker, pauses, monkeypatch):
    def refuse(interrupted):
        raise LoginError("refused")
    monkeypatch.setattr(tracker, "scan", refuse)
    worker.step()
    assert pauses == [LOGIN_RETRY_SECONDS]


def test_each_share_is_watched_once_including_new_ones(source, worker, inbox, watches):
    for shares in ({"users"}, {"users", "share"}, {"users", "share"}):
        source.shares = shares
        inbox.rescan()
        worker.step()
    assert list(watches) == ["users", "share"]


def test_scans_rarely_only_while_notifications_are_proven(worker, inbox, watches):
    def pause():
        inbox.rescan()
        return round(worker.step())
    assert pause() == 60
    watches["users"].proven = True
    assert pause() == 300
    watches["users"].listening = False
    assert pause() == 60


def test_notice_wakes_the_worker(source, store, worker, inbox, log):
    worker.start()
    try:
        deadline = time.time() + 5
        while "scan_at" not in store.meta() and time.time() < deadline:
            time.sleep(0.02)
        inbox.post([Notice(Action.ADDED, A), Notice(Action.REMOVED, A)])
        while not log() and time.time() < deadline:
            time.sleep(0.02)
        assert len(log()) == 2
    finally:
        worker.stop()
    assert not worker.is_alive()


def test_store_survives_reopening_with_unsaved_content(store):
    store.add_vanished(A, "", 0, 1.0, 1.0, 2.0)
    assert Store(store.root).stats()["deleted"] == 1
