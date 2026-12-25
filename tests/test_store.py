from server_track.store import EventFilter, Store, group_of

ODD = "users/PC01/100%_báo cáo #1 見積.pdf"


def add(store, path, now=1.0):
    store.add_file(path, "0" * 64, 1, 1.0, now)


def test_group_is_the_machine_folder():
    assert group_of("users/PC01/deep/a.pdf") == "users/PC01"
    assert group_of("users/loose.pdf") == "users"


def test_browse_lists_direct_children_and_empty_folders(store):
    store.save_folders(["users", "users/PC01", "users/PC02", "users/PC01/sub"], complete=True)
    add(store, "users/PC01/sub/a.pdf")
    add(store, ODD)
    assert [f.name for f in store.browse("", False)[0]] == ["users"]
    shown = [(f.name, f.files) for f in store.browse("users", False)[0]]
    assert shown == [("PC01", 2), ("PC02", 0)]
    folders, files = store.browse("users/PC01", False)
    assert [f.name for f in folders] == ["sub"]
    assert [f["path"] for f in files] == [ODD]


def test_wildcard_characters_do_not_match_sibling_folders(store):
    add(store, "users/PC_1/a.pdf")
    add(store, "users/PCx1/b.pdf")
    assert [f["path"] for f in store.browse("users/PC_1", False)[1]] == ["users/PC_1/a.pdf"]


def test_deleted_files_show_only_on_request(store):
    add(store, ODD)
    store.delete_file(store.live_files()[ODD], 2.0)
    assert store.browse("users/PC01", False)[1] == []
    assert len(store.browse("users/PC01", True)[1]) == 1


def test_event_filters(store):
    add(store, ODD, 10)
    add(store, "users/PC02/b.pdf", 20)

    def paths(**kw):
        return [r["path"] for r in store.events(EventFilter(**kw))[0]]

    assert paths(text="BÁO CÁO") == [ODD]
    assert paths(text="100%_") == [ODD]
    assert paths(group="users/PC02") == ["users/PC02/b.pdf"]
    assert paths(since=15) == ["users/PC02/b.pdf"]
    assert paths(until=15) == [ODD]
    assert paths(kind="deleted") == []


def test_folder_filter_covers_any_depth_and_files_that_moved_away(store):
    add(store, "users/PC01/deep/a.pdf")
    store.rename_file(store.live_files()["users/PC01/deep/a.pdf"], "users/PC02/a.pdf", 1.0, 2.0)
    for group in ("users", "users/PC01", "users/PC01/deep"):
        assert len(store.events(EventFilter(group=group))[0]) == 2
    assert len(store.events(EventFilter(group="users/PC02"))[0]) == 1
    assert store.events(EventFilter(group="users/PC0"))[0] == []


def test_paging(store):
    for i in range(101):
        add(store, f"users/PC01/{i}.pdf")
    first, more = store.events(EventFilter())
    second, last = store.events(EventFilter(page=2))
    assert (len(first), more, len(second), last) == (100, True, 1, False)


def test_reopening_keeps_data_and_clears_partial_downloads(store):
    add(store, ODD)
    (store.tmp / "partial").write_bytes(b"x")
    again = Store(store.root)
    assert ODD in again.live_files()
    assert list(again.tmp.iterdir()) == []
