"""Run the web server together with the background scanner."""
import logging

import uvicorn

from server_track.config import Settings
from server_track.jobs import JobLog, JobReader
from server_track.notices import Inbox
from server_track.printer import Printer, PrinterLoginError
from server_track.source import SmbSource
from server_track.store import Store
from server_track.tracker import Tracker
from server_track.watcher import ShareWatcher
from server_track.web import create_app
from server_track.worker import Worker


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    for noisy in ("smbprotocol", "SMB"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    settings = Settings.from_env()
    login = (settings.smb_host, settings.smb_user, settings.smb_password)
    store = Store(settings.data_dir)
    inbox = Inbox()

    def watch(share: str) -> ShareWatcher:
        watcher = ShareWatcher(*login, share, inbox)
        watcher.start()
        return watcher

    worker = Worker(
        Tracker(SmbSource(*login), store, settings.min_free_bytes),
        store, inbox, watch,
        scan_seconds=settings.scan_seconds, idle_scan_seconds=settings.idle_scan_seconds,
    )
    worker.start()
    if settings.printer_url:
        printer = Printer(
            settings.printer_url, settings.printer_user, settings.printer_password,
            settings.timezone)
        JobReader(JobLog(store), store, printer.jobs, PrinterLoginError).start()
    try:
        uvicorn.run(create_app(settings, store), host="0.0.0.0", port=8000, access_log=False)
    finally:
        worker.stop()


if __name__ == "__main__":
    main()
