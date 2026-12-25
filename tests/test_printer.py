import base64
import threading
import time
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs
from zoneinfo import ZoneInfo

import pytest
from cryptography.hazmat.primitives.asymmetric.padding import PKCS1v15
from cryptography.hazmat.primitives.asymmetric.rsa import generate_private_key
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from server_track.jobs import (
    LOGIN_RETRY_SECONDS,
    READ_SECONDS,
    Job,
    JobFilter,
    JobLog,
    JobReader,
)
from server_track.printer import Printer, PrinterError, PrinterLoginError, copies, read_log

ZONE = ZoneInfo("Asia/Ho_Chi_Minh")
AHEAD = 200
PRINTS = (
    '"Job No. ","Result ","Start Time ","End Time ","Department ID ","Job Type","File Name ",'
    '"User Name ","Original Pages ","Output Pages ","Sheets x Copies ","End Code "\r\n'
    '12,"OK","25/12 2026 9:33:41","25/12 2026 9:33:53",11,"Printer Print ","báo cáo, 見積.pdf",'
    '"PC11",9,18,"9 X 2","OK"\r\n'
    '11,"Error","24/12 2026 8:00:00","24/12 2026 8:00:01",11,"Printer Print ","b",'
    '"PC12",1,0,"0 X 1","#751"\r\n')
COPIES = (
    '"Job No. ","Result ","Start Time ","End Time ","Department ID ","User Name ",'
    '"Original Pages ","Output Pages ","Sheets x Copies ","End Code "\r\n'
    '12,"OK","25/12 2026 9:33:41","25/12 2026 9:33:53",11,"PC11",1,1,"1 x 1","OK"\r\n')
SCANS = (
    '"Job No. ","Result ","Start Time ","End Time ","User Name ","Stored File Name",'
    '"Stored Pages ","End Code "\r\n'
    '5,"OK","25/12 2026 9:00:00","25/12 2026 9:00:05","PC11","20261225090000",3,"OK"\r\n')


class FakePrinter(BaseHTTPRequestHandler):
    key = generate_private_key(65537, 2048)
    sessions = 0

    def reply(self, text, cookie=None):
        self.send_response_only(200)
        self.send_header("Date", formatdate(time.time() + AHEAD, usegmt=True))
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(text.encode("utf-8-sig"))

    def do_GET(self):  # noqa: N802 - the name is set by the standard library
        signed_in = "sid=1" in (self.headers["Cookie"] or "")
        if self.path == "/rps/":
            pem = self.key.public_key().public_bytes(
                Encoding.PEM, PublicFormat.SubjectPublicKeyInfo).decode()
            self.reply(
                '<input type = "hidden" name = "CHALLENGE" id = "CHALLENGE" value = "abc">'
                f'<input type = "hidden" name = "PK" id = "PK" value="{pem}"/>'
                '<select name="domainname"><option value ="localhost">x</option></select>')
        elif self.path == "/logout":
            FakePrinter.sessions -= 1
            self.reply("bye")
        else:
            found = [t for name, t in (("pprint", PRINTS), ("pcopy", COPIES), ("store", SCANS))
                     if f"/{name}.csv" in self.path]
            self.reply(found[0] if signed_in and found else "<html>")

    def do_POST(self):  # noqa: N802
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        form = {k: v[0] for k, v in parse_qs(body).items()}
        secret = self.key.decrypt(base64.b64decode(form["PASSWORD"]), PKCS1v15()).decode()
        if (form["USERNAME"], secret, form["DOMAIN"]) == ("admin", "đúngabc", "localhost"):
            FakePrinter.sessions += 1
            self.reply('<a href="/logout">', "sid=1; path=/")
        else:
            self.reply("try again")

    def log_message(self, *args):
        pass


@pytest.fixture
def url():
    server = HTTPServer(("127.0.0.1", 0), FakePrinter)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


@pytest.fixture
def jobs(store):
    return JobLog(store)


def job(number=1, at=1000.0, kind="print", machine="PC01", name="a", pages=2, error=""):
    return Job(kind, number, str(at), at, machine, name, pages, 1, error)


def test_reads_all_logs_and_signs_out(url):
    found = Printer(url, "admin", "đúng", "Asia/Ho_Chi_Minh").jobs()
    assert [(j.kind, j.number, j.machine, j.name, j.pages, j.copies, j.error) for j in found] == [
        ("print", 12, "PC11", "báo cáo, 見積.pdf", 18, 2, ""),
        ("print", 11, "PC12", "b", 0, 1, "#751"),
        ("copy", 12, "PC11", "", 1, 1, ""),
        ("scan", 5, "PC11", "20261225090000", 3, 1, ""),
    ]
    shown = read_log("print", PRINTS, ZONE)[0].at
    assert shown - found[0].at == pytest.approx(AHEAD, abs=2)
    assert FakePrinter.sessions == 0


def test_wrong_password_is_told_apart(url):
    with pytest.raises(PrinterLoginError):
        Printer(url, "admin", "sai", "Asia/Ho_Chi_Minh").jobs()


@pytest.mark.parametrize("text", [
    "", "<html>login</html>", PRINTS.replace("25/12 2026", "2026/12/25"),
    PRINTS.replace("Output Pages", "Seiten")])
def test_unexpected_log_is_an_error_not_an_empty_list(text):
    with pytest.raises(PrinterError):
        read_log("print", text, ZONE)


def test_empty_log_is_fine():
    assert read_log("print", PRINTS.splitlines()[0], ZONE) == []


@pytest.mark.parametrize("text,count", [("9 X 2", 2), ("1 x 10", 10), ("", 1), ("-", 1)])
def test_copies(text, count):
    assert copies(text) == count


def test_jobs_are_kept_once_even_when_the_clock_correction_varies(jobs):
    first = job(at=1000.0)
    again = Job(**{**first.__dict__, "at": 1001.0})
    assert jobs.add([first]) == 1
    assert jobs.add([again, job(kind="copy"), job(number=2, at=1000.0)]) == 2


def test_totals_and_filters_leave_scans_out(jobs):
    jobs.add([job(1, 10.0), job(2, 20.0, machine="PC02", pages=5), job(3, 30.0, "copy"),
              job(4, 40.0, "scan")])
    assert {k: (t.jobs, t.pages) for k, t in jobs.totals(JobFilter()).items()} == {
        "print": (2, 7), "copy": (1, 2)}
    assert [r["number"] for r in jobs.jobs(JobFilter())[0]] == [3, 2, 1]
    assert [r["number"] for r in jobs.jobs(JobFilter(machine="PC02"))[0]] == [2]
    assert [r["number"] for r in jobs.jobs(JobFilter(since=10, until=20))[0]] == [1]
    assert jobs.period(JobFilter()) == (10.0, 30.0)
    assert jobs.period(JobFilter(machine="x")) == (None, None)
    assert jobs.machines() == ["PC01", "PC02"]


def test_scanned_file_is_traced_by_any_name_it_had(jobs):
    jobs.add([job(1, 10.0, "scan", "PC07", "20261225090000"), job(2, 10.0, name="report")])
    paths = ["users/PC09/hop dong.pdf", "users/PC07/20261225090000.pdf"]
    assert jobs.scanned_by(paths) == "PC07"
    assert jobs.scanned_by(["users/PC01/report.pdf"]) == ""
    assert jobs.scanned_by([]) == ""


def test_reader_reports_failures_and_recovers(jobs, store):
    answers = [OSError("down"), PrinterLoginError("no"), [job()]]

    def read():
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    reader = JobReader(jobs, store, read, PrinterLoginError)
    assert reader.step() == READ_SECONDS
    assert "down" in store.meta()["print_error"]
    assert reader.step() == LOGIN_RETRY_SECONDS
    assert reader.step() == READ_SECONDS
    assert store.meta()["print_error"] == ""
    assert jobs.machines() == ["PC01"]
