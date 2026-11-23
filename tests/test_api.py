import sys

import pytest
from fastapi.testclient import TestClient

from app.events import EventBroker
from app.server import create_app
from tests.conftest import FakeAnalyzer


@pytest.fixture
def client(settings, make_manager):
    mgr = make_manager()
    app = create_app(settings, mgr, EventBroker())
    with TestClient(app, base_url="http://127.0.0.1:3000") as c:
        c.manager = mgr
        yield c


def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200 and r.json()["ok"] is True and r.json()["port"] == 3000


def test_index_served_with_security_headers(client):
    r = client.get("/")
    assert r.status_code == 200
    label = "Ctrl+Alt+A" if sys.platform == "win32" else "⌘⌥A"
    assert label in r.text and "Ready to capture a math problem" in r.text
    assert "then drag around the problem." in r.text and 'data-capture-mode="region"' in r.text
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert r.headers["x-frame-options"] == "DENY"


def test_state_idle_then_completed(client):
    s = client.get("/api/state").json()
    assert s["status"] == "ready" and s["lastLesson"] is None
    client.manager.trigger()
    s = client.get("/api/state").json()
    assert s["lastLesson"]["lesson"]["status"] == "solved"
    assert client.get("/api/state").headers["cache-control"] == "no-store"


def test_state_error(settings, make_manager):
    from app.claudeClient import ClaudeError
    mgr = make_manager(analyzer=FakeAnalyzer(ClaudeError("cli_auth", "not signed in")))
    with TestClient(create_app(settings, mgr, EventBroker()), base_url="http://localhost:3000") as c:
        mgr.trigger()
        s = c.get("/api/state").json()
        assert s["lastOutcome"]["status"] == "error" and s["lastOutcome"]["errorCode"] == "cli_auth"


def test_screenshot_route(client):
    job = client.manager.trigger()
    r = client.get(f"/api/jobs/{job.jobId}/screenshot")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    for bad in ["20260101-000000-deadbeef", "..%2F..%2Fetc%2Fpasswd", "nope"]:
        assert client.get(f"/api/jobs/{bad}/screenshot").status_code == 404


def test_rejects_foreign_host_header(settings, make_manager):
    """DNS-rebinding style requests with a foreign Host are refused."""
    with TestClient(create_app(settings, make_manager(), EventBroker()), base_url="http://evil.example") as c:
        assert c.get("/api/state").status_code == 400


def test_no_cors_and_no_mutation_routes(client):
    r = client.get("/api/state", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in r.headers
    for path in ["/api/state", "/api/events", "/"]:
        assert client.post(path).status_code == 405
    assert client.get("/docs").status_code == 404 and client.get("/openapi.json").status_code == 404


def test_static_assets(client):
    for p in ["/static/app.js", "/static/styles.css", "/static/mathjax-config.js"]:
        assert client.get(p).status_code == 200


def test_fullscreen_mode_idle_text(tmp_path, make_manager):
    from app.config import parse_config
    s = parse_config({"captureMode": "fullscreen"}, data_dir=tmp_path)
    with TestClient(create_app(s, make_manager(), EventBroker()), base_url="http://127.0.0.1") as c:
        html = c.get("/").text
    assert "drag around" not in html and "your main screen" in html
