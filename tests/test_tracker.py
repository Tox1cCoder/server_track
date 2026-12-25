import pytest

from server_track.tracker import Tracker

A = "users/PC01/a.pdf"
B = "users/PC02/b.pdf"


def content(store, version_id):
    return store.blob_path(store.version(version_id)["sha256"]).read_bytes()


def test_first_scan_is_a_baseline_not_a_list_of_additions(source, settle, log):
    source.put(A, b"one")
    settle()
    assert log() == []
    assert log(kind="baseline") == [("baseline", A, None)]


def test_add_modify_delete_and_old_content_stays_readable(source, store, settle, log):
    settle()
    source.put(A, b"one", 1)
    settle()
    source.put(A, b"two!", 2)
    settle()
    del source.files[A]
    settle()
    assert log() == [("added", A, None), ("modified", A, None), ("deleted", A, None)]
    _, history = store.file(1)
    assert [content(store, h["version_id"]) for h in history] == [b"two!", b"two!", b"one"]


def test_file_still_being_written_is_not_captured(source, tracker, log):
    tracker.scan()
    for size in (1, 2, 3):
        source.put(A, b"x" * size, size)
        assert tracker.scan().unsettled
        assert log() == []
    assert not tracker.scan().unsettled
    assert log() == [("added", A, None)]


def test_rename_keeps_history(source, store, settle, log):
    source.put(A, b"one")
    settle()
    source.files[B] = source.files.pop(A)
    settle()
    assert log() == [("renamed", B, A)]
    assert list(store.live_files()) == [B]


def test_empty_files_are_never_matched_as_renames(source, settle, log):
    source.put(A, b"")
    settle()
    source.files[B] = source.files.pop(A)
    settle()
    assert sorted(k for k, *_ in log()) == ["added", "deleted"]


def test_recreated_file_continues_the_deleted_history(source, store, settle, log):
    source.put(A, b"one")
    settle()
    del source.files[A]
    settle()
    source.put(A, b"new", 5)
    settle()
    assert [k for k, *_ in log()] == ["deleted", "added"]
    assert len(store.file(1)[1]) == 3


@pytest.mark.parametrize("breakage", ["folder", "share"])
def test_unreadable_is_never_recorded_as_deleted(source, store, tracker, settle, log, breakage):
    source.put(A, b"one")
    settle()
    if breakage == "folder":
        source.failed = {"users/PC01": "denied"}
    else:
        source.shares = set()
    for _ in range(3):
        assert tracker.scan().errors
    assert log() == []
    assert list(store.live_files()) == [A]


def test_offline_server_records_nothing(source, store, tracker, settle, log):
    source.put(A, b"one")
    settle()
    source.offline = True
    for _ in range(3):
        with pytest.raises(ConnectionError):
            tracker.scan()
    assert log() == []
    assert list(store.live_files()) == [A]


def test_touch_without_new_content_adds_no_version(source, store, settle, log):
    source.put(A, b"one", 1)
    settle()
    source.put(A, b"one", 9)
    settle()
    assert log() == []
    assert store.live_files()[A].mtime == 9


def test_locked_file_is_reported_then_captured_later(source, tracker, settle, log):
    settle()
    source.put(A, b"one")
    source.put(B, b"two")
    source.locked = {A}
    result = settle()
    assert result.errors == [f"{A}: locked"]
    assert log() == [("added", B, None)]
    source.locked = set()
    tracker.scan()
    assert ("added", A, None) in log()


def test_stops_saving_when_the_disk_is_nearly_full(source, store, log):
    tracker = Tracker(source, store, min_free_bytes=2**62)
    tracker.scan()
    source.put(A, b"one")
    tracker.scan()
    assert "sắp đầy" in tracker.scan().errors[0]
    assert log() == []


def test_identical_content_is_stored_once(source, store, settle):
    source.put(A, b"same")
    source.put(B, b"same")
    settle()
    assert len([p for p in store.blobs.rglob("*") if p.is_file()]) == 1
    assert store.stats()["stored_bytes"] == 4
