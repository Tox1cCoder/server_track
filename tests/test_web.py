import pytest
from fastapi.testclient import TestClient

from server_track.auth import LOCK_SECONDS, MAX_FAILURES, Throttle, check_password, hash_password
from server_track.config import Settings
from server_track.web import create_app, health_problem

ODD = "users/PC01/100%_báo cáo #1 見積.pdf"
PAGES = ["/", "/browse", "/browse?path=users", "/file/1", "/status"]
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
    assert "đã xóa" in signed_in.get("/browse?path=users/PC01&deleted=1").text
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
    assert "cũ" in health_problem({"scan_at": "0"}, 601)
    assert "hỏng" in health_problem({"scan_at": "0", "scan_error": "hỏng"}, 1)
    assert health_problem({"scan_at": "0", "scan_error": ""}, 60) == ""


def test_settings_do_not_print_secrets():
    settings = Settings("h", "u", "smb-secret", "admin", "hash-secret", "key-secret")
    assert "secret" not in repr(settings).replace("secret_key", "")


def test_missing_settings_are_named(monkeypatch):
    monkeypatch.delenv("SMB_PASSWORD", raising=False)
    with pytest.raises(SystemExit, match="SMB_PASSWORD"):
        Settings.from_env()
