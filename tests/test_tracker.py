import pytest

from server_track.notices import Action, Notice
from server_track.source import Interrupted
from server_track.tracker import SETTLE_SECONDS, Tracker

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


def test_file_still_being_written_is_not_captured(source, tracker, clock, log):
    tracker.scan()
    for size in (1, 2, 3):
        source.put(A, b"x" * size, size)
        clock.now += SETTLE_SECONDS
        assert tracker.scan().unsettled
        assert log() == []
    clock.now += SETTLE_SECONDS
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


def test_stops_saving_when_the_disk_is_nearly_full(source, store, clock, log):
    tracker = Tracker(source, store, 2**62, clock)
    tracker.scan()
    source.put(A, b"one")
    tracker.scan()
    clock.now += SETTLE_SECONDS
    assert "sắp đầy" in tracker.scan().errors[0]
    assert log() == []


def test_identical_content_is_stored_once(source, store, settle):
    source.put(A, b"same")
    source.put(B, b"same")
    settle()
    assert len([p for p in store.blobs.rglob("*") if p.is_file()]) == 1
    assert store.stats()["stored_bytes"] == 4


# Reacting to notices


def added(path):
    return Notice(Action.ADDED, path)


def changed(path):
    return Notice(Action.CHANGED, path)


def removed(path):
    return Notice(Action.REMOVED, path)


@pytest.fixture
def ready(settle):
    settle()


def test_file_deleted_right_after_it_appeared_is_kept(ready, source, store, tracker, clock, log):
    source.put(A, b"invoice")
    tracker.check([added(A), changed(A)])
    clock.now += 1
    del source.files[A]
    assert tracker.check([removed(A)]).changes == 2
    assert log() == [("added", A, None), ("deleted", A, None)]
    assert content(store, store.file(1)[1][0]["version_id"]) == b"invoice"
    assert not tracker.open_paths
    assert list(store.tmp.iterdir()) == []


def test_file_gone_before_it_could_be_copied_still_leaves_a_trace(ready, store, tracker, log):
    tracker.check([added(A), removed(A)])
    assert log() == [("added", A, None), ("deleted", A, None)]
    assert store.version(1)["sha256"] == ""


def test_vanished_file_is_noticed_even_without_a_removal_notice(ready, source, tracker, log):
    source.put(A, b"x")
    tracker.check([added(A)])
    del source.files[A]
    tracker.check([])
    assert [k for k, *_ in log()] == ["added", "deleted"]


def test_empty_file_that_is_filled_a_moment_later_is_copied_again(
        ready, source, store, tracker, log):
    source.put(A, b"", 1)
    tracker.check([added(A)])
    source.put(A, b"full", 2)
    tracker.check([changed(A)])
    del source.files[A]
    tracker.check([removed(A)])
    assert content(store, 1) == b"full"


def test_added_file_is_recorded_once_and_downloaded_once(ready, source, tracker, clock, log):
    source.put(A, b"one")
    assert tracker.check([added(A)]).unsettled
    clock.now += SETTLE_SECONDS
    assert not tracker.check([]).unsettled
    tracker.scan()
    assert log() == [("added", A, None)]
    assert source.fetched == 1


def test_renamed_live_file(ready, source, tracker, clock, settle, log):
    source.put(A, b"one")
    settle()
    source.files[B] = source.files.pop(A)
    tracker.check([Notice(Action.RENAMED, B, A)])
    clock.now += SETTLE_SECONDS
    tracker.check([])
    assert log() == [("added", A, None), ("renamed", B, A)]


def test_file_renamed_while_settling_is_recorded_under_its_final_name(
        ready, source, tracker, clock, log):
    source.put(A, b"one")
    tracker.check([added(A)])
    source.files[B] = source.files.pop(A)
    tracker.check([Notice(Action.RENAMED, B, A)])
    clock.now += SETTLE_SECONDS
    tracker.check([])
    assert log() == [("added", B, None)]


def test_change_followed_by_deletion_keeps_the_last_content(
        source, store, tracker, clock, settle, log):
    source.put(A, b"one", 1)
    settle()
    source.put(A, b"two", 2)
    tracker.check([changed(A)])
    del source.files[A]
    tracker.check([removed(A)])
    clock.now += SETTLE_SECONDS
    tracker.check([])
    assert log() == [("modified", A, None), ("deleted", A, None)]
    assert content(store, store.file(1)[1][0]["version_id"]) == b"two"


def test_office_save_is_one_modification(source, tracker, clock, settle, log):
    doc, new, old = "users/PC01/a.docx", "users/PC01/~WRD1.tmp", "users/PC01/~WRL1.tmp"
    source.put(doc, b"one", 1)
    settle()
    source.put(doc, b"two", 2)
    tracker.check([
        added("users/PC01/~$a.docx"), added(new), changed(new), Notice(Action.RENAMED, old, doc),
        Notice(Action.RENAMED, doc, new), removed(old), removed("users/PC01/~$a.docx"),
    ])
    clock.now += SETTLE_SECONDS
    tracker.check([])
    assert log() == [("modified", doc, None)]


def test_excel_save_is_one_modification(source, tracker, clock, settle, log):
    book, new, old = "users/PC01/b.xlsx", "users/PC01/5F3A1000", "users/PC01/7C21.tmp"
    source.put(book, b"one", 1)
    settle()
    source.put(book, b"two", 2)
    tracker.check([
        added(new), changed(new), Notice(Action.RENAMED, old, book),
        Notice(Action.RENAMED, book, new), removed(old),
    ])
    clock.now += SETTLE_SECONDS
    tracker.check([])
    assert log() == [("modified", book, None)]


def test_folder_that_arrives_or_leaves_asks_for_a_full_scan(ready, source, tracker, settle, log):
    source.put("users/PC01/new/a.pdf", b"one")
    assert tracker.check([added("users/PC01/new")]).needs_scan
    settle()
    del source.files["users/PC01/new/a.pdf"]
    assert tracker.check([removed("users/PC01/new")]).needs_scan
    assert [k for k, *_ in log()] == ["added"]


def test_new_empty_folder_that_vanishes_is_not_a_file(ready, tracker, log):
    tracker.check([added("users/PC01/New folder"), removed("users/PC01/New folder")])
    assert log() == []


def test_unreadable_folder_is_not_mistaken_for_a_vanished_file(ready, source, tracker, log):
    source.put(A, b"one")
    tracker.check([added(A)])
    source.failed = {"users/PC01": "denied"}
    tracker.check([changed(A)])
    assert log() == []
    assert tracker.open_paths == {A}


def test_file_still_open_elsewhere_is_copied_as_soon_as_it_is_released(
        ready, source, store, tracker, log):
    source.put(A, b"one")
    source.locked = {A}
    tracker.check([added(A)])
    source.locked = set()
    tracker.check([])
    del source.files[A]
    tracker.check([removed(A)])
    assert content(store, 1) == b"one"


# Servers that only say that something changed


def test_file_is_kept_when_the_server_never_names_it(ready, source, store, tracker, log):
    source.put(A, b"invoice")
    assert tracker.sweep({"users"}).unsettled
    assert log() == []
    del source.files[A]
    tracker.check([])
    assert log() == [("added", A, None), ("deleted", A, None)]
    assert content(store, 1) == b"invoice"


def test_sweep_reads_only_folders_that_changed(source, tracker, settle):
    nested = "users/PC03/sub/c.pdf"
    for path in (A, B, nested):
        source.put(path, b"x")
    settle()
    source.put("users/PC03/sub/new.pdf", b"y")
    tracker.sweep({"users"})
    assert source.read == ["users", "users/PC03", "users/PC03/sub"]
    assert tracker.open_paths == {"users/PC03/sub/new.pdf"}


def test_folder_is_read_again_when_it_may_have_changed_twice_in_one_second(
        source, tracker, clock, settle, monkeypatch):
    source.put(A, b"x")
    settle()
    monkeypatch.setattr(source, "time_of", lambda folder, listing: 7.0)
    source.put("users/PC01/first.pdf", b"1")
    tracker.sweep({"users"})
    source.put("users/PC01/second.pdf", b"2")
    clock.now += 0.5
    tracker.sweep({"users"})
    assert "users/PC01/second.pdf" in tracker.open_paths


def test_unnamed_deletion_and_move_are_recorded_after_settling(
        source, tracker, clock, settle, log):
    moved = "users/PC02/a.pdf"
    source.put(A, b"one")
    source.put(B, b"two")
    settle()
    source.files[moved] = source.files.pop(A)
    del source.files[B]
    tracker.sweep({"users"})
    clock.now += SETTLE_SECONDS
    tracker.check([])
    assert sorted(log()) == [("deleted", B, None), ("renamed", moved, A)]


def test_interrupted_scan_changes_nothing(ready, source, tracker, log):
    source.put(A, b"one")
    with pytest.raises(Interrupted):
        tracker.scan(lambda: True)
    assert log() == []
    assert not tracker.open_paths
