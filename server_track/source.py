"""Read-only access to the scan server over SMB."""
from collections.abc import Iterable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from typing import BinaryIO, Protocol

from smb.smb_structs import OperationFailure
from smb.SMBConnection import SMBConnection

IGNORED_NAMES = {"thumbs.db", "desktop.ini"}
# NTSTATUS codes: no such file, name not found, path not found, delete pending.
NOT_FOUND = {0xC000000F, 0xC0000034, 0xC000003A, 0xC0000056}
CONNECT_TIMEOUT = 15
READ_TIMEOUT = 60
DISK_SHARE = 0


class SourceError(Exception):
    """The scan server could not be reached or read."""


class LoginError(SourceError):
    """The scan server rejected the account."""


class FetchError(Exception):
    """One file could not be read; the others may still be fine."""


@dataclass(frozen=True)
class Entry:
    path: str
    size: int
    mtime: float

    @property
    def signature(self) -> tuple[int, float]:
        return self.size, self.mtime


@dataclass
class Listing:
    shares: set[str] = field(default_factory=set)
    entries: dict[str, Entry] = field(default_factory=dict)
    folders: set[str] = field(default_factory=set)
    failed: dict[str, str] = field(default_factory=dict)

    def readable(self, path: str) -> bool:
        """False when the file's absence may only mean that its folder was unreadable."""
        parts = path.split("/")
        if parts[0] not in self.shares:
            return False
        return not any("/".join(parts[:i]) in self.failed for i in range(1, len(parts) + 1))


class Session(Protocol):
    def walk(self) -> Listing: ...

    def look(self, paths: Iterable[str]) -> Listing:
        """Current state of single files; those that are gone are left out."""

    def fetch(self, entry: Entry, out: BinaryIO) -> bool:
        """Download a file. Returns False when it changed meanwhile."""


class Source(Protocol):
    def session(self) -> AbstractContextManager[Session]: ...


def ignored(name: str) -> bool:
    """System files, and the temporary files Office creates while saving."""
    lower = name.lower()
    return (
        lower in IGNORED_NAMES or lower.startswith("~$")
        or (lower.startswith("~") and lower.endswith(".tmp"))
    )


def storable(name: str) -> bool:
    """Windows allows names that are not valid Unicode; SQLite and URLs do not."""
    try:
        name.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def reason(exc: OperationFailure) -> str:
    return str(exc).splitlines()[0] if str(exc) else "không rõ lý do"


def not_found(exc: OperationFailure) -> bool:
    status = getattr(exc.smb_messages[-1], "status", None) if exc.smb_messages else None
    return getattr(status, "internal_value", status) in NOT_FOUND


class SmbSession:
    def __init__(self, conn: SMBConnection):
        self._conn = conn

    def walk(self) -> Listing:
        listing = Listing()
        for share in self._conn.listShares(timeout=READ_TIMEOUT):
            if share.type == DISK_SHARE and not share.name.endswith("$"):
                listing.shares.add(share.name)
        stack = sorted(listing.shares)
        while stack:
            stack.extend(self._read_folder(stack.pop(), listing))
        return listing

    def _read_folder(self, folder: str, listing: Listing) -> list[str]:
        share, _, inner = folder.partition("/")
        try:
            found = self._conn.listPath(share, f"/{inner}", timeout=READ_TIMEOUT)
        except OperationFailure as exc:
            listing.failed[folder] = reason(exc)
            return []
        listing.folders.add(folder)
        subfolders = []
        for item in found:
            path = f"{folder}/{item.filename}"
            if item.filename in (".", "..") or ignored(item.filename):
                continue
            if not storable(item.filename):
                listing.failed[path.encode("utf-8", "replace").decode()] = "tên file không hợp lệ"
            elif item.isDirectory:
                subfolders.append(path)
            else:
                listing.entries[path] = Entry(path, item.file_size, item.last_write_time)
        return subfolders

    def look(self, paths: Iterable[str]) -> Listing:
        listing = Listing(shares={path.split("/")[0] for path in paths})
        for path in paths:
            share, _, inner = path.partition("/")
            try:
                item = self._conn.getAttributes(share, f"/{inner}", timeout=READ_TIMEOUT)
            except OperationFailure as exc:
                if not_found(exc):
                    continue
                listing.failed[path] = reason(exc)
                continue
            if item.isDirectory:
                listing.folders.add(path)
            else:
                listing.entries[path] = Entry(path, item.file_size, item.last_write_time)
        return listing

    def fetch(self, entry: Entry, out: BinaryIO) -> bool:
        share, _, inner = entry.path.partition("/")
        try:
            _, size = self._conn.retrieveFile(share, f"/{inner}", out, timeout=READ_TIMEOUT)
            after = self._conn.getAttributes(share, f"/{inner}", timeout=READ_TIMEOUT)
        except OperationFailure as exc:
            raise FetchError(reason(exc)) from exc
        return size == entry.size and (after.file_size, after.last_write_time) == entry.signature


class SmbSource:
    def __init__(self, host: str, user: str, password: str):
        self.host, self.user, self.password = host, user, password

    @contextmanager
    def session(self) -> Iterator[Session]:
        conn = SMBConnection(
            self.user, self.password, "server-track", self.host,
            use_ntlm_v2=True, is_direct_tcp=True,
        )
        try:
            if not conn.connect(self.host, 445, timeout=CONNECT_TIMEOUT):
                raise LoginError(f"{self.host} từ chối tài khoản {self.user}")
            yield SmbSession(conn)
        finally:
            conn.close()
