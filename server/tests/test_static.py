import pytest
from websockets.datastructures import Headers
from websockets.http11 import Request

from linkONE.static import make_process_request


@pytest.fixture
def handler(tmp_path):
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text("<h1>hi</h1>")
    (web / "app.js").write_text("export {}")
    (web / "package.json").write_text("{}")
    (web / "notes.txt").write_text("no")
    (tmp_path / "secret.html").write_text("outside the web root")
    return make_process_request(web)


def get(handler, path, headers=None):
    return handler(None, Request(path, Headers(headers or {})))


def test_root_serves_index(handler):
    r = get(handler, "/")
    assert r.status_code == 200 and r.body == b"<h1>hi</h1>"
    assert r.headers["Content-Type"].startswith("text/html")


def test_js_has_javascript_type(handler):
    assert get(handler, "/app.js").headers["Content-Type"].startswith("text/javascript")


def test_security_headers_present(handler):
    h = get(handler, "/").headers
    assert "script-src 'self'" in h["Content-Security-Policy"]
    assert h["X-Content-Type-Options"] == "nosniff"
    assert h["Cache-Control"] == "no-store"


@pytest.mark.parametrize("path", [
    "/../secret.html",
    "/%2e%2e/secret.html",
    "/..%2fsecret.html",
    "/a/../../secret.html",
    "//etc/passwd",
    "/package.json",     # file type not on the allowlist
    "/notes.txt",
    "/missing.js",
    "/",                 # (control: this one is valid; replaced below)
][:-1])
def test_blocked_or_missing_paths_are_404(handler, path):
    assert get(handler, path).status_code == 404


def test_query_string_is_ignored(handler):
    assert get(handler, "/app.js?v=3").status_code == 200


def test_websocket_upgrade_is_left_to_websockets(handler):
    assert get(handler, "/", {"Upgrade": "websocket"}) is None
