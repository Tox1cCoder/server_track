"""Settings read from environment variables."""
import os
from dataclasses import dataclass, field
from pathlib import Path

REQUIRED = ("SMB_HOST", "SMB_USER", "SMB_PASSWORD", "WEB_USER", "WEB_PASSWORD_HASH", "SECRET_KEY")


@dataclass(frozen=True)
class Settings:
    smb_host: str
    smb_user: str
    smb_password: str = field(repr=False)
    web_user: str
    web_password_hash: str = field(repr=False)
    secret_key: str = field(repr=False)
    data_dir: Path = Path("data")
    users_file: Path = Path("config/users.csv")
    # Optional: without them there is no page for print jobs.
    printer_url: str = ""
    printer_user: str = ""
    printer_password: str = field(default="", repr=False)
    timezone: str = "Asia/Ho_Chi_Minh"
    scan_seconds: int = 60
    idle_scan_seconds: int = 300
    min_free_bytes: int = 20 * 1024**3

    @classmethod
    def from_env(cls) -> "Settings":
        missing = [name for name in REQUIRED if not os.environ.get(name)]
        if missing:
            raise SystemExit(f"Thiếu biến môi trường: {', '.join(missing)}. Xem .env.example.")
        return cls(
            **{name.lower(): os.environ[name] for name in REQUIRED},  # type: ignore[arg-type]
            data_dir=Path(os.environ.get("DATA_DIR", "data")),
            printer_url=os.environ.get("PRINTER_URL", ""),
            printer_user=os.environ.get("PRINTER_USER", ""),
            printer_password=os.environ.get("PRINTER_PASSWORD", ""),
        )
