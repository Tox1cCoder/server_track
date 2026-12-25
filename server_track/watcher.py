"""Wake the worker as soon as the scan server reports a change."""
import logging
import threading
import uuid

from smbprotocol.change_notify import (
    ChangeNotifyFlags,
    CompletionFilter,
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

log = logging.getLogger(__name__)

# Long enough that a wrong password cannot lock the account.
RETRY_SECONDS = 300
# A silently dropped connection never answers, so the watch is renewed regularly.
RENEW_SECONDS = 600
CHANGES = (
    CompletionFilter.FILE_NOTIFY_CHANGE_FILE_NAME
    | CompletionFilter.FILE_NOTIFY_CHANGE_DIR_NAME
    | CompletionFilter.FILE_NOTIFY_CHANGE_SIZE
    | CompletionFilter.FILE_NOTIFY_CHANGE_LAST_WRITE
)


class ShareWatcher(threading.Thread):
    """Sets `changed` on every notification. Regular scans cover whatever this misses."""

    def __init__(self, host: str, user: str, password: str, share: str, changed: threading.Event):
        super().__init__(name=f"watch-{share}", daemon=True)
        self._login = (host, user, password)
        self._share = share
        self._changed = changed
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
                self._changed.set()  # Lets the worker return to frequent scans.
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
            self._changed.set()  # Covers changes made while nobody was listening.
            while self._wait_once(root):
                self.proven = True
                self._changed.set()
        finally:
            connection.disconnect(close=False)

    @staticmethod
    def _wait_once(root: Open) -> bool:
        """True after a notification, False when the watch should be renewed."""
        watcher = FileSystemWatcher(root)
        # Without a buffer the server only says "something changed", which is all we need.
        watcher.start(CHANGES, flags=ChangeNotifyFlags.SMB2_WATCH_TREE, output_buffer_length=0)
        if not watcher.response_event.wait(RENEW_SECONDS):
            return False
        if watcher._t_exc:  # The public `result` hides errors that carry no response.
            raise watcher._t_exc
        return True
