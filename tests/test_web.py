import pytest
from fastapi.testclient import TestClient

from server_track.auth import LOCK_SECONDS, MAX_FAILURES, Throttle, check_password, hash_password
from server_track.config import Settings
from server_track.render import file_family, health_problem, preview_kind
from server_track.web import create_app

ODD = "users/PC01/100%_báo cáo #1 見積.pdf"
PAGES = [
    "/", "/machines", "/browse", "/browse?path=users", "/file/1", "/file/1?partial=1",
    "/search?q=pc", "/status", "/api/pulse",
]
CONTENT = ["/version/1/view", "/version/1/download"]


@pytest.fixture
def client(store, source, settle):
    source.put(ODD, b"%PDF-old")
    source.put("users/PC01/evil.html", b"<script>alert(1)</script>")
    settle()
    settings = Settings("h", "u", "p", "admin", hash_password("đúng"), "k" * 32)
    return TestClient(create_app(settings, store), follow_redirects=False)


@pytest.fixture
def signed_in(client):
    response = client.post("/login", data={"user": "admin", "password": "đúng"})
    assert response.status_code == 303
    return client


@pytest.mark.parametrize("url", PAGES + CONTENT)
def test_everything_needs_a_login(client, url):
    response = client.get(url)
    assert (response.status_code, response.headers["location"]) == (303, "/login")


def test_forged_session_cookie_is_rejected(client):
    client.cookies.set("server_track", "eyJ1c2VyIjogImFkbWluIn0=.aaaa.bbbb")
    assert client.get("/version/1/download").status_code == 303


@pytest.mark.parametrize("url", PAGES)
def test_pages_render(signed_in, url):
    assert signed_in.get(url).status_code == 200


def test_deleted_file_can_still_be_opened(signed_in, source, settle):
    del source.files[ODD]
    settle()
    assert "Đã xóa" in signed_in.get("/browse?path=users/PC01&deleted=1").text
    assert "Xóa" in signed_in.get("/?kind=deleted").text
    response = signed_in.get("/version/1/view")
    assert response.content == b"%PDF-old"
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["content-disposition"].startswith("inline")


def test_html_is_download_only(signed_in):
    assert signed_in.get("/version/2/view").status_code == 415
    response = signed_in.get("/version/2/download")
    assert response.headers["content-type"] == "application/octet-stream"
    assert response.headers["content-disposition"].startswith("attachment")
    assert response.headers["x-content-type-options"] == "nosniff"


def test_file_names_are_escaped(signed_in, source, settle):
    source.put("users/PC01/<img src=x>.pdf", b"x")
    settle()
    assert "<img src=x>" not in signed_in.get("/").text


def test_file_page_opens_the_requested_version(signed_in, source, settle):
    source.put(ODD, b"%PDF-new", 2)
    settle()
    assert 'href="/version/1/download"' in signed_in.get("/file/1?v=1&partial=1").text
    assert 'href="/version/3/download"' in signed_in.get("/file/1?partial=1").text
    assert 'href="/version/3/download"' in signed_in.get("/file/1?v=999&partial=1").text


def test_search_finds_accents_and_deleted_files(signed_in, source, settle):
    del source.files[ODD]
    settle()
    assert "/file/1?v=1" in signed_in.get("/search", params={"q": "BÁO CÁO #1"}).text


def test_pulse_counts_only_changes_the_page_has_not_shown(signed_in, source, settle):
    assert signed_in.get("/api/pulse?after=2").json()["changes"] == 0
    source.put("users/PC01/new.pdf", b"x")
    settle()
    assert signed_in.get("/api/pulse?after=2").json()["changes"] == 1
    assert signed_in.get("/api/pulse?after=3").json()["changes"] == 0


def test_documents_are_drawn_without_access_to_the_session(client):
    policy = client.get("/viewer").headers["content-security-policy"]
    assert "default-src 'none'" in policy
    assert "connect-src" not in policy
    page = client.get("/login").headers["content-security-policy"]
    assert "default-src 'self'" in page and "unsafe" not in page


def test_static_files_are_cached_by_content(client):
    login = client.get("/login").text
    url = login.split('rel="stylesheet" href="')[1].split('"')[0]
    assert "?v=" in url
    assert client.get(url).headers["cache-control"] == "max-age=31536000"


@pytest.mark.parametrize("name,kind,family", [
    ("a.PDF", "pdf", "pdf"), ("a.docx", "docx", "word"), ("a.doc", "none", "word"),
    ("a.xls", "sheet", "sheet"), ("a.html", "none", "other"), ("a.svg", "none", "other"),
    ("no_extension", "none", "other"),
])
def test_preview_kinds(name, kind, family):
    assert (preview_kind(name), file_family(name)) == (kind, family)


def test_file_whose_content_was_not_saved_is_explained(signed_in, store):
    store.add_vanished("users/PC01/lost.pdf", "", 0, 1.0, 1.0, 2.0)
    assert "Không kịp lưu" in signed_in.get("/").text
    page = signed_in.get("/file/3?partial=1").text
    assert 'data-kind="lost"' in page
    assert signed_in.get("/version/3/view").status_code == 410
    assert signed_in.get("/version/3/download").status_code == 410
    assert "/version/3/download" not in signed_in.get("/search?q=lost").text


@pytest.mark.parametrize("url", ["/file/999", "/version/999/view", "/version/999/download"])
def test_unknown_ids(signed_in, url):
    assert signed_in.get(url).status_code == 404


@pytest.mark.parametrize("query", ["since=abc", "until=9999-12-31", "page=-4", "since=0001-01-01"])
def test_odd_filters_do_not_break_the_timeline(signed_in, query):
    assert signed_in.get(f"/?{query}").status_code == 200


def test_logout(signed_in):
    signed_in.post("/logout")
    assert signed_in.get("/").status_code == 303


def test_repeated_failures_block_even_the_right_password(client):
    for _ in range(MAX_FAILURES):
        assert client.post("/login", data={"user": "admin", "password": "x"}).status_code == 401
    assert client.post("/login", data={"user": "admin", "password": "đúng"}).status_code == 429


def test_block_expires():
    now = [0.0]
    throttle = Throttle(lambda: now[0])
    for _ in range(MAX_FAILURES):
        throttle.failed("ip")
    assert throttle.blocked("ip")
    assert not throttle.blocked("other")
    now[0] = LOCK_SECONDS + 1
    assert not throttle.blocked("ip")


def test_password_hash_round_trip():
    stored = hash_password("a$b")
    assert "$" not in stored
    assert check_password("a$b", stored)
    assert not check_password("a$c", stored)


def test_health_problem():
    assert "lần đầu" in health_problem({}, 0)
    assert "cũ" in health_problem({"scan_at": "0"}, 901)
    assert "hỏng" in health_problem({"scan_at": "0", "scan_error": "hỏng"}, 1)
    assert health_problem({"scan_at": "0", "scan_error": ""}, 60) == ""


def test_settings_do_not_print_secrets():
    settings = Settings("h", "u", "smb-secret", "admin", "hash-secret", "key-secret")
    assert "secret" not in repr(settings).replace("secret_key", "")


def test_missing_settings_are_named(monkeypatch):
    monkeypatch.delenv("SMB_PASSWORD", raising=False)
    with pytest.raises(SystemExit, match="SMB_PASSWORD"):
        Settings.from_env()
