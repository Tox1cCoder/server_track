"""Who uses each machine, from a small list kept next to the app."""
import csv
import logging
from pathlib import Path

log = logging.getLogger(__name__)

HEADER = ["folder", "user"]


class MachineUsers:
    """Reads `folder,user` lines. An edited list is picked up without a restart."""

    def __init__(self, file: Path):
        self._file = file
        self._read_at: int | None = None
        self._names: dict[str, str] = {}

    def of(self, path: str) -> str:
        """The user of the machine folder (`share/machine`) that holds this path, or ''."""
        parts = path.split("/")
        self._refresh()
        return self._names.get(parts[1].casefold(), "") if len(parts) > 1 else ""

    def _refresh(self) -> None:
        try:
            changed = self._file.stat().st_mtime_ns
        except FileNotFoundError:
            self._names, self._read_at = {}, None
            return
        if changed == self._read_at:
            return
        self._read_at = changed
        try:
            with self._file.open(encoding="utf-8-sig", newline="") as lines:
                rows = [row for row in csv.reader(lines) if len(row) > 1 and row != HEADER]
        except (OSError, UnicodeDecodeError, csv.Error) as exc:
            log.warning("Không đọc được %s, cần file CSV UTF-8: %s", self._file, exc)
            return
        self._names = {row[0].strip().casefold(): row[1].strip() for row in rows}
