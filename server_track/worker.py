"""Background thread that keeps scanning and records its own health."""
import logging
import threading
import time
from collections.abc import Callable
from typing import Protocol

from server_track.source import LoginError
from server_track.store import Store
from server_track.tracker import ScanResult, Tracker

log = logging.getLogger(__name__)

SETTLE_SECONDS = 3
# Repeated wrong passwords can lock the account on the scan server.
LOGIN_RETRY_SECONDS = 300
MAX_ERRORS_SHOWN = 50


class Watch(Protocol):
    listening: bool
    proven: bool


class Worker(threading.Thread):
    def __init__(
        self, tracker: Tracker, store: Store, changed: threading.Event,
        watch: Callable[[str], Watch], *, scan_seconds: int, idle_scan_seconds: int,
    ):
        super().__init__(name="scanner", daemon=True)
        self._tracker, self._store = tracker, store
        self._scan_seconds = scan_seconds
        self._idle_scan_seconds = idle_scan_seconds
        self._changed = changed
        self._watch = watch
        self._watches: dict[str, Watch] = {}
        self._stopping = threading.Event()

    def stop(self) -> None:
        self._stopping.set()
        self._changed.set()
        self.join(timeout=5)

    def run(self) -> None:
        while not self._stopping.is_set():
            self._changed.clear()
            delay, wake_early = self.step()
            (self._changed if wake_early else self._stopping).wait(delay)

    def step(self) -> tuple[float, bool]:
        """Scan once. Returns the pause before the next scan and whether changes may cut it."""
        started = time.time()
        try:
            result = self._tracker.scan()
        except LoginError as exc:
            self._failed(exc)
            return LOGIN_RETRY_SECONDS, False
        except Exception as exc:  # The loop must outlive any single failed scan.
            log.exception("Quét thất bại")
            self._failed(exc)
            return self._scan_seconds, False
        self._succeeded(result, started)
        return (SETTLE_SECONDS, False) if result.unsettled else (self._interval(), True)

    def _interval(self) -> float:
        """Scan rarely only while notifications are known to work."""
        watches = self._watches.values()
        trusted = all(w.listening for w in watches) and any(w.proven for w in watches)
        return self._idle_scan_seconds if trusted else self._scan_seconds

    def _failed(self, exc: Exception) -> None:
        text = str(exc).splitlines()[0] if str(exc) else ""
        self._store.set_meta(scan_error=f"{type(exc).__name__}: {text}")

    def _succeeded(self, result: ScanResult, started: float) -> None:
        self._store.set_meta(
            scan_error="",
            scan_at=time.time(),
            scan_seconds=round(time.time() - started, 1),
            scan_files=result.files,
            file_errors="\n".join(result.errors[:MAX_ERRORS_SHOWN]),
        )
        if result.changes:
            log.info("Ghi nhận %d thay đổi", result.changes)
        for share in result.shares - self._watches.keys():
            self._watches[share] = self._watch(share)
