"""Change notices passed from the share watchers to the worker."""
import threading
from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum


class Action(Enum):
    ADDED = "added"
    CHANGED = "changed"
    REMOVED = "removed"
    RENAMED = "renamed"


@dataclass(frozen=True)
class Notice:
    action: Action
    path: str
    old_path: str = ""


class Inbox:
    """Collects notices until the worker takes them."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._arrived = threading.Event()
        self._notices: list[Notice] = []
        self._rescan = False

    def post(self, notices: Iterable[Notice]) -> None:
        with self._lock:
            self._notices.extend(notices)
            self._arrived.set()

    def rescan(self) -> None:
        """Ask for a full scan: something changed, but not known what."""
        with self._lock:
            self._rescan = True
            self._arrived.set()

    def take(self) -> tuple[list[Notice], bool]:
        with self._lock:
            taken = self._notices, self._rescan
            self._notices, self._rescan = [], False
            self._arrived.clear()
            return taken

    def wait(self, seconds: float) -> None:
        self._arrived.wait(seconds)
