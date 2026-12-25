"""Reads the job logs of a Canon printer from its web page (Remote UI)."""
import base64
import csv
import html
import io
import re
import time
from datetime import datetime
from email.utils import parsedate_to_datetime
from http.cookiejar import CookieJar
from urllib.parse import urlencode
from urllib.request import HTTPCookieProcessor, OpenerDirector, build_opener
from zoneinfo import ZoneInfo

from cryptography.hazmat.primitives.asymmetric.padding import PKCS1v15
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
from cryptography.hazmat.primitives.serialization import load_pem_public_key

from server_track.jobs import Job

TIMEOUT = 20
# The printer keeps only the latest 100 jobs of each kind.
LOGS = {
    "print": ("jlp.cgi?Flag=Html_Data&LogType=0", "pprint.csv?LogType=0&Flag=Csv_Data"),
    "copy": ("jlp.cgi?Flag=Html_Data&LogType=5", "pcopy.csv?LogType=5&Flag=Csv_Data"),
    "scan": ("jlsv.cgi?Flag=Html_Data", "store.csv?Flag=Csv_Data"),
}
HIDDEN = re.compile(r'<input type\s*=\s*"hidden" name\s*=\s*"(\w+)"[^>]*?value\s*=\s*"([^"]*)"')
DOMAIN = re.compile(r'<select[^>]*domainname.*?<option[^>]*value\s*=\s*"([^"]*)"', re.S)


class PrinterError(Exception):
    """The printer answered with something unexpected."""


class PrinterLoginError(PrinterError):
    """The printer rejected the account."""


class Printer:
    def __init__(self, url: str, user: str, password: str, zone: str):
        self._url = url.rstrip("/")
        self._user, self._password = user, password
        self._zone = ZoneInfo(zone)

    def jobs(self) -> list[Job]:
        """Every job the printer still remembers, with times corrected to this server's clock."""
        web = build_opener(HTTPCookieProcessor(CookieJar()))
        ahead = self._login(web)
        try:
            self._get(web, "/sysmonitor")
            found = []
            for kind, (page, download) in LOGS.items():
                self._get(web, f"/rps/{page}")  # The download is prepared by this page.
                text = self._get(web, f"/rps/{download}&Dummy={int(time.time() * 1000)}")
                found += read_log(kind, text, self._zone, ahead)
            return found
        finally:
            self._get(web, "/logout")

    def _get(self, web: OpenerDirector, path: str, form: dict[str, str] | None = None) -> str:
        data = urlencode(form).encode() if form else None
        with web.open(self._url + path, data, TIMEOUT) as response:
            text: str = response.read().decode("utf-8-sig", "replace")
            self._date = response.headers.get("Date")
            return text

    def _login(self, web: OpenerDirector) -> float:
        """Sign in, and return how many seconds the printer's clock is ahead."""
        page = self._get(web, "/rps/")
        form = {name: html.unescape(value) for name, value in HIDDEN.findall(page)}
        domain = DOMAIN.search(page)
        if not domain or not {"CHALLENGE", "PK"} <= form.keys():
            raise PrinterError("Trang đăng nhập của máy in khác với dự kiến")
        key = load_pem_public_key(form["PK"].replace("\r", "").encode())
        assert isinstance(key, RSAPublicKey)
        secret = key.encrypt((self._password + form["CHALLENGE"]).encode(), PKCS1v15())
        form |= {
            "USERNAME": self._user, "PASSWORD": base64.b64encode(secret).decode(),
            "PASSWORD_T": "", "DOMAIN": domain[1], "domainname": domain[1],
        }
        if "/logout" not in self._get(web, "/login", form):
            raise PrinterLoginError(f"Máy in từ chối tài khoản {self._user}")
        return parsedate_to_datetime(self._date).timestamp() - time.time() if self._date else 0


def read_log(kind: str, text: str, zone: ZoneInfo, ahead: float = 0) -> list[Job]:
    rows = csv.reader(io.StringIO(text))
    columns = [name.strip() for name in next(rows, [])]
    jobs = []
    try:
        for values in rows:
            if not values:
                continue
            row = dict(zip(columns, (v.strip() for v in values), strict=False))
            started = datetime.strptime(row["Start Time"], "%d/%m %Y %H:%M:%S")
            jobs.append(Job(
                kind=kind, number=int(row["Job No."]), printer_time=row["Start Time"],
                at=started.replace(tzinfo=zone).timestamp() - ahead,
                machine=row["User Name"],
                name=row.get("Stored File Name" if kind == "scan" else "File Name", ""),
                pages=int(row["Stored Pages" if kind == "scan" else "Output Pages"] or 0),
                copies=copies(row.get("Sheets x Copies", "")),
                error="" if row["Result"] == "OK" else row["End Code"] or row["Result"],
            ))
    except (KeyError, ValueError) as exc:
        raise PrinterError(f"Nhật ký {kind} của máy in khác với dự kiến: {exc!r}") from exc
    if "Start Time" not in columns:
        raise PrinterError(f"Máy in không trả về nhật ký {kind}")
    return jobs


def copies(text: str) -> int:
    """From "sheets x copies", such as "9 x 2"."""
    last = text.lower().rpartition("x")[2].strip()
    return int(last) if last.isdigit() else 1
