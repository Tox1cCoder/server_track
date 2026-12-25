from smbprotocol.change_notify import FileAction, FileNotifyInformation

from server_track.notices import Action, Inbox, Notice
from server_track.watcher import ShareWatcher


def info(action, name):
    item = FileNotifyInformation()
    item["action"] = action
    item["file_name"] = name
    return item


def test_details_become_notices_and_renames_pair_up_across_messages():
    watcher = ShareWatcher("h", "u", "p", "users", Inbox())
    assert watcher.read([
        info(FileAction.FILE_ACTION_ADDED, "PC01\\hóa đơn.pdf"),
        info(FileAction.FILE_ACTION_RENAMED_OLD_NAME, "PC01\\a.pdf"),
    ]) == [Notice(Action.ADDED, "users/PC01/hóa đơn.pdf")]
    assert watcher.read([
        info(FileAction.FILE_ACTION_RENAMED_NEW_NAME, "PC01\\b.pdf"),
        info(FileAction.FILE_ACTION_REMOVED, "PC01\\b.pdf"),
    ]) == [
        Notice(Action.RENAMED, "users/PC01/b.pdf", "users/PC01/a.pdf"),
        Notice(Action.REMOVED, "users/PC01/b.pdf"),
    ]
