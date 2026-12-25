"""Password hashing and login throttling for the single web account."""
import getpass
import hashlib
import hmac
import secrets
import time
from collections.abc import Callable

MAX_FAILURES = 5
LOCK_SECONDS = 15 * 60


def _derive(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)


def hash_password(password: str) -> str:
    """Hex only: Docker Compose would expand a `$` inside .env."""
    salt = secrets.token_bytes(16)
    return f"{salt.hex()}:{_derive(password, salt).hex()}"


def check_password(password: str, stored: str) -> bool:
    salt, _, digest = stored.partition(":")
    return hmac.compare_digest(_derive(password, bytes.fromhex(salt)), bytes.fromhex(digest))


class Throttle:
    """Blocks an address after repeated failed logins."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._failures: dict[str, list[float]] = {}

    def blocked(self, address: str) -> bool:
        now = self._clock()
        self._failures = {
            a: recent for a, times in self._failures.items()
            if (recent := [t for t in times if now - t < LOCK_SECONDS])
        }
        return len(self._failures.get(address, [])) >= MAX_FAILURES

    def failed(self, address: str) -> None:
        self._failures.setdefault(address, []).append(self._clock())

    def succeeded(self, address: str) -> None:
        self._failures.pop(address, None)


if __name__ == "__main__":
    print(hash_password(getpass.getpass("Mật khẩu web: ")))
