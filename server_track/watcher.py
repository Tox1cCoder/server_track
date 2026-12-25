"""Wake the worker as soon as the scan server reports a change."""
import logging
import threading
import uuid

from smbprotocol.change_notify import (
    ChangeNotifyFlags,
    CompletionFilter,
    FileAction,
    FileNotifyInformation,
    FileSystemWatcher,
)
from smbprotocol.connection import Connection
from smbprotocol.open import (
    CreateDisposition,
    CreateOptions,
    DirectoryAccessMask,
    FileAttributes,
    ImpersonationLevel,
    Open,
    ShareAccess,
)
from smbprotocol.session import Session
from smbprotocol.tree import TreeConnect

from server_track.notices import Action, Inbox, Notice

log = logging.getLogger(__name__)

# Long enough that a wrong password cannot lock the account.
RETRY_SECONDS = 300
# A silently dropped connection never answers, so the watch is renewed regularly.
RENEW_SECONDS = 600
BUFFER_BYTES = 65536
ACTIONS = {
    FileAction.FILE_ACTION_ADDED: Action.ADDED,
    FileAction.FILE_ACTION_REMOVED: Action.REMOVED,
    FileAction.FILE_ACTION_REMOVED_BY_DELETE: Action.REMOVED,
    FileAction.FILE_ACTION_MODIFIED: Action.CHANGED,
}
CHANGES = (
    CompletionFilter.FILE_NOTIFY_CHANGE_FILE_NAME
    | CompletionFilter.FILE_NOTIFY_CHANGE_DIR_NAME
    | CompletionFilter.FILE_NOTIFY_CHANGE_SIZE
    | CompletionFilter.FILE_NOTIFY_CHANGE_LAST_WRITE
)


class ShareWatcher(threading.Thread):
    """Passes on every notification. Regular scans cover whatever this misses."""

    def __init__(self, host: str, user: str, password: str, share: str, inbox: Inbox):
        super().__init__(name=f"watch-{share}", daemon=True)
        self._login = (host, user, password)
        self._share = share
        self._inbox = inbox
        self._old_name = ""
        self.listening = False
        # Some servers accept the request but never answer it.
        self.proven = False

    def run(self) -> None:
        pause = threading.Event()
        while True:
            try:
                self._watch()
            except Exception as exc:  # Any failure only costs speed, never correctness.
                log.warning("Mất thông báo của share %s: %s", self._share, exc)
                self.listening = False
                self._inbox.rescan()  # Lets the worker return to frequent scans.
                pause.wait(RETRY_SECONDS)

    def _watch(self) -> None:
        host, user, password = self._login
        connection = Connection(uuid.uuid4(), host, 445)
        connection.connect(timeout=15)
        try:
            session = Session(connection, user, password, require_encryption=False)
            session.connect()
            tree = TreeConnect(session, rf"\\{host}\{self._share}")
            tree.connect()
            root = Open(tree, "")
            root.create(
                ImpersonationLevel.Impersonation,
                DirectoryAccessMask.FILE_LIST_DIRECTORY,
                FileAttributes.FILE_ATTRIBUTE_DIRECTORY,
                ShareAccess.FILE_SHARE_READ
                | ShareAccess.FILE_SHARE_WRITE
                | ShareAccess.FILE_SHARE_DELETE,
                CreateDisposition.FILE_OPEN,
                CreateOptions.FILE_DIRECTORY_FILE,
            )
            log.info("Đang nghe thông báo của share %s", self._share)
            self.listening = True
            self._inbox.rescan()  # Covers changes made while nobody was listening.
            while self._wait_once(root):
                self.proven = True
        finally:
            connection.disconnect(close=False)

    def _wait_once(self, root: Open) -> bool:
        """True after a notification, False when the watch should be renewed."""
        watcher = FileSystemWatcher(root)
        watcher.start(
            CHANGES, flags=ChangeNotifyFlags.SMB2_WATCH_TREE, output_buffer_length=BUFFER_BYTES)
        if not watcher.response_event.wait(RENEW_SECONDS):
            return False
        if watcher._t_exc:  # The public `result` hides errors that carry no response.
            raise watcher._t_exc
        notices = self.read(watcher.result or [])
        if notices:
            self._inbox.post(notices)
        else:  # Some servers never name the files; others do not when there are too many.
            self._inbox.sweep(self._share)
        return True

    def read(self, details: list[FileNotifyInformation]) -> list[Notice]:
        notices = []
        for item in details:
            action = item["action"].get_value()
            path = f"{self._share}/{item['file_name'].get_value()}".replace("\\", "/")
            if action == FileAction.FILE_ACTION_RENAMED_OLD_NAME:
                self._old_name = path  # The new name follows, possibly in the next message.
            elif action == FileAction.FILE_ACTION_RENAMED_NEW_NAME:
                notices.append(Notice(Action.RENAMED, path, self._old_name))
            elif action in ACTIONS:
                notices.append(Notice(ACTIONS[action], path))
        return notices
