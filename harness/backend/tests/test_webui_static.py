"""webui.serve_site 的静态托管与 /sessions/ 访问边界"""

from types import SimpleNamespace

import pytest

from ms_harness import webui


def _get(path: str, headers: dict | None = None):
    return webui.serve_site(None, SimpleNamespace(path=path, headers=headers or {}))


@pytest.fixture
def webdist(tmp_path, monkeypatch):
    root = (tmp_path / "webdist").resolve()
    monkeypatch.setattr(webui, "WEBDIST_DIR", root)
    return root


@pytest.fixture
def session_dir(tmp_path, monkeypatch):
    sessions = tmp_path / "sessions"
    session = sessions / "s1"
    (session / "assets").mkdir(parents=True)
    (session / "http_logs").mkdir()
    (session / "shell_outputs").mkdir()
    (session / "pwsh_outputs").mkdir()
    for name in (
        "meta.json",
        "api_messages.json",
        "http_logs/00001.json",
        "shell_outputs/00001.txt",
        "pwsh_outputs/00001.txt",
    ):
        (session / name).write_text("secret", encoding="utf-8")
    (session / "assets" / "图 1.png").write_bytes(b"\x89PNG\r\n\x1a\nfake-png-body")
    monkeypatch.setattr(webui, "get_sessions_dir", lambda: sessions)
    return session


@pytest.mark.parametrize("path", ["/", "/?v=1", "/index.html"])
def test_serves_index(webdist, path):
    webdist.mkdir()
    (webdist / "index.html").write_bytes(b"<p>app</p>")
    response = _get(path)
    assert response.status_code == 200
    assert response.headers["Content-Type"] == "text/html; charset=utf-8"
    assert response.body == b"<p>app</p>"


@pytest.mark.parametrize("name, content_type", [
    ("a.js", "text/javascript; charset=utf-8"),
    ("a.mjs", "text/javascript; charset=utf-8"),
    ("a.css", "text/css; charset=utf-8"),
    ("mathjax/font.woff2", "font/woff2"),
])
def test_content_type_ignores_query(webdist, name, content_type):
    (webdist / name).parent.mkdir(parents=True, exist_ok=True)
    (webdist / name).write_bytes(b"x")
    response = _get(f"/{name}?v=abc")
    assert response.status_code == 200
    assert response.headers["Content-Type"] == content_type


def test_missing_build_shows_guide(webdist):
    response = _get("/")
    assert response.status_code == 200
    assert response.headers["Content-Type"] == "text/html; charset=utf-8"
    assert "npm run build" in response.body.decode("utf-8")
    assert _get("/assets/missing.js").status_code == 404


@pytest.mark.parametrize("path", ["/../secret.txt", "/%2e%2e/secret.txt", "/..%5Csecret.txt"])
def test_static_traversal_blocked(webdist, path):
    webdist.mkdir()
    (webdist.parent / "secret.txt").write_text("secret")
    assert _get(path).status_code == 404


def test_session_asset_allowed(session_dir):
    response = _get("/sessions/s1/assets/%E5%9B%BE%201.png?t=1")
    assert response.status_code == 200
    assert response.body == b"\x89PNG\r\n\x1a\nfake-png-body"
    assert response.headers["Content-Type"] == "image/png"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert "Content-Security-Policy" not in response.headers


@pytest.mark.parametrize("path", [
    "/sessions/s1/meta.json",
    "/sessions/s1/api_messages.json",
    "/sessions/s1/http_logs/00001.json",
    "/sessions/s1/shell_outputs/00001.txt",
    "/sessions/s1/pwsh_outputs/00001.txt",
    "/sessions/s1/assets/../meta.json",
    "/sessions/s1/assets/%2e%2e%2fmeta.json",
    "/sessions/s1/assets/..%5Cmeta.json",
    "/sessions/%2e%2e/assets/x",
    "/sessions/s1/assets/",
])
def test_session_archives_blocked(session_dir, path):
    response = _get(path)
    assert response.status_code in (403, 404)
    assert b"secret" not in response.body


@pytest.mark.parametrize("path", ["/", "/ws"])
def test_websocket_upgrade_passthrough(path):
    assert _get(path, {"Upgrade": "websocket"}) is None
    assert _get(path, {"Upgrade": "websocket", "Origin": "http://evil.example"}).status_code == 403
