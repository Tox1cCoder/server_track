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
        self._shares: set[str] = set()
        self._rescan = False

    def post(self, notices: Iterable[Notice]) -> None:
        with self._lock:
            self._notices.extend(notices)
            self._arrived.set()

    def sweep(self, share: str) -> None:
        """Something changed in this share, but the server does not say what."""
        with self._lock:
            self._shares.add(share)
            self._arrived.set()

    @property
    def urgent(self) -> bool:
        """True when files may be waiting to be copied before they are gone."""
        return bool(self._notices or self._shares)

    def rescan(self) -> None:
        """Ask for a full scan."""
        with self._lock:
            self._rescan = True
            self._arrived.set()

    def take(self) -> tuple[list[Notice], set[str], bool]:
        with self._lock:
            taken = self._notices, self._shares, self._rescan
            self._notices, self._shares, self._rescan = [], set(), False
            self._arrived.clear()
            return taken

    def wait(self, seconds: float) -> None:
        self._arrived.wait(seconds)
