"""Background thread that keeps the history up to date and records its own health."""
import logging
import threading
import time
from collections.abc import Callable
from typing import Protocol

from server_track.notices import Inbox, Notice
from server_track.source import Interrupted, LoginError
from server_track.store import Store
from server_track.tracker import MAX_LOOKED_AT, ScanResult, Tracker

log = logging.getLogger(__name__)

# How often to look again at files that are still settling.
LOOK_SECONDS = 0.5
# After changes the server did not name, a full scan finds whatever the quick look missed.
SCAN_AFTER_SWEEP_SECONDS = 10
# A full scan gives way to new changes, but not forever.
MAX_INTERRUPTIONS = 5
# In a mass change, the rest is left to the full scan that follows.
MAX_NOTICES = 500
# Repeated wrong passwords can lock the account on the scan server.
LOGIN_RETRY_SECONDS = 300
MAX_ERRORS_SHOWN = 50


class Watch(Protocol):
    listening: bool
    proven: bool


class Worker(threading.Thread):
    def __init__(
        self, tracker: Tracker, store: Store, inbox: Inbox, watch: Callable[[str], Watch],
        *, scan_seconds: int, idle_scan_seconds: int,
    ):
        super().__init__(name="scanner", daemon=True)
        self._tracker, self._store = tracker, store
        self._inbox = inbox
        self._watch = watch
        self._scan_seconds = scan_seconds
        self._idle_scan_seconds = idle_scan_seconds
        self._watches: dict[str, Watch] = {}
        self._next_scan = 0.0
        self._interruptions = 0
        self._stopping = threading.Event()

    def stop(self) -> None:
        self._stopping.set()
        self._inbox.rescan()
        self.join(timeout=5)

    def run(self) -> None:
        while not self._stopping.is_set():
            self._inbox.wait(self.step())

    def step(self) -> float:
        """Process what is waiting and return the longest pause before the next step."""
        notices, shares, rescan = self._inbox.take()
        for n in notices:
            log.info("Ổ scan báo %s: %s", n.action.value, n.path)
        try:
            result = self._look(notices, shares)
            many = len(notices) + len(self._tracker.open_paths) > MAX_LOOKED_AT
            if rescan or many or time.monotonic() >= self._next_scan:
                result = self._scan()
        except Interrupted:
            self._interruptions += 1
            self._next_scan = 0
            return 0
        except Exception as exc:  # The loop must outlive any single failure.
            self._pause_after(exc)
            return 0
        if result.needs_scan:
            self._next_scan = 0
            return 0
        if result.unsettled:
            return LOOK_SECONDS
        return max(self._next_scan - time.monotonic(), 0)

    def _look(self, notices: list[Notice], shares: set[str]) -> ScanResult:
        """The files that may be gone soon. A full scan takes seconds, so this comes first."""
        if shares:
            log.info("Ổ scan báo có thay đổi trong %s", ", ".join(sorted(shares)))
            self._tracker.sweep(shares)
            self._next_scan = min(self._next_scan, time.monotonic() + SCAN_AFTER_SWEEP_SECONDS)
        if not notices and not self._tracker.open_paths:
            return ScanResult()
        return self._report(self._tracker.check(notices[:MAX_NOTICES]))

    def _scan(self) -> ScanResult:
        started = time.time()
        result = self._report(self._tracker.scan(self._interrupted))
        self._interruptions = 0
        self._store.set_meta(
            scan_error="",
            scan_at=time.time(),
            scan_seconds=round(time.time() - started, 1),
            scan_files=result.files,
            file_errors="\n".join(result.errors[:MAX_ERRORS_SHOWN]),
        )
        for share in result.shares - self._watches.keys():
            self._watches[share] = self._watch(share)
        self._next_scan = time.monotonic() + self._interval()
        return result

    def _interrupted(self) -> bool:
        return self._inbox.urgent and self._interruptions < MAX_INTERRUPTIONS

    @staticmethod
    def _report(result: ScanResult) -> ScanResult:
        if result.changes:
            log.info("Ghi nhận %d thay đổi", result.changes)
        return result

    def _pause_after(self, exc: Exception) -> None:
        if not isinstance(exc, LoginError):
            log.exception("Không đọc được ổ scan")
        text = str(exc).splitlines()[0] if str(exc) else ""
        self._store.set_meta(scan_error=f"{type(exc).__name__}: {text}")
        self._next_scan = 0  # Whatever happened meanwhile is found by a full scan.
        self._stopping.wait(
            LOGIN_RETRY_SECONDS if isinstance(exc, LoginError) else self._scan_seconds)

    def _interval(self) -> float:
        """Scan rarely only while notifications are known to work."""
        watches = self._watches.values()
        trusted = all(w.listening for w in watches) and any(w.proven for w in watches)
        return self._idle_scan_seconds if trusted else self._scan_seconds
