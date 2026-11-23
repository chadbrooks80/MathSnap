"""Static checks on the page, frontend script, and the no-browser-launch policy."""
import re
import socket
import subprocess
import webbrowser
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import PROJECT_ROOT, parse_config
from app.events import EventBroker
from app.server import create_app

APP_JS_RAW = (PROJECT_ROOT / "static" / "app.js").read_text()
APP_JS = re.sub(r"^\s*//.*$", "", APP_JS_RAW, flags=re.M)  # code only, no comments
INDEX = (PROJECT_ROOT / "templates" / "index.html").read_text()


def test_frontend_never_uses_innerhtml_or_eval():
    for bad in ["innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"]:
        assert bad not in APP_JS


def test_frontend_never_navigates_or_opens_windows():
    for bad in ["window.open", "location.href =", "location.assign", "location.replace", ".focus()"]:
        assert bad not in APP_JS
    # the only reload is the dev-mode same-tab reload on frontend file changes
    assert APP_JS.count("location.reload") == 1 and "dev_reload" in APP_JS


def test_no_inline_scripts_so_csp_holds():
    scripts = re.findall(r"<script[^>]*>(.*?)</script>", INDEX, flags=re.S)
    assert all(s.strip() == "" for s in scripts)
    assert "on" + "click=" not in INDEX


def test_template_escapes_config_values(tmp_path, make_manager):
    s = parse_config({"appName": "<script>alert(1)</script>"}, data_dir=tmp_path)
    with TestClient(create_app(s, make_manager(), EventBroker()), base_url="http://127.0.0.1") as c:
        html = c.get("/").text
    assert "<script>alert(1)</script>" not in html and "&lt;script&gt;" in html


def test_page_has_accessible_structure():
    assert 'role="status"' in INDEX and 'aria-live="polite"' in INDEX
    assert "<h1>" in INDEX and 'lang="en"' in INDEX
    assert "Final answer" in INDEX and "Original problem" in INDEX


def test_mathjax_pinned_and_safe():
    assert re.search(r"mathjax@\d+\.\d+\.\d+/", INDEX)
    cfg = (PROJECT_ROOT / "static" / "mathjax-config.js").read_text()
    assert "ui/safe" in cfg and "typeset: false" in cfg


PY_SOURCES = [p for p in (PROJECT_ROOT / "app").glob("*.py")] + [PROJECT_ROOT / "main.py",
                                                                  PROJECT_ROOT / "platforms" / "macos.py",
                                                                  PROJECT_ROOT / "platforms" / "windows.py",
                                                                  PROJECT_ROOT / "platforms" / "win_region_select.py"]


@pytest.mark.parametrize("path", PY_SOURCES, ids=lambda p: p.name)
def test_python_never_launches_a_browser(path):
    src = path.read_text(encoding="utf-8")
    assert "webbrowser" not in src
    # Windows ways of opening a URL: os.startfile, `start`, explorer, rundll32 url.dll, Start-Process
    assert "startfile" not in src and "explorer" not in src.lower() and "url.dll" not in src.lower()
    assert not re.search(r"""["']/c["']\s*,\s*["']start["']|Start-Process""", src, re.IGNORECASE)
    assert not re.search(r"""["']/usr/bin/open["']|\[\s*["']open["']""", src)
    assert not re.search(r"\bactivate\b", src)  # no AppleScript `activate`
    assert "tell application" not in src


def test_full_flow_never_calls_browser_apis(monkeypatch, settings, make_manager):
    """Run startup + capture + success + failure with browser-launch calls trapped."""
    calls = []
    monkeypatch.setattr(webbrowser, "open", lambda *a, **k: calls.append(("webbrowser.open", a)))
    monkeypatch.setattr(webbrowser, "open_new_tab", lambda *a, **k: calls.append(("open_new_tab", a)))
    real_popen = subprocess.Popen

    class SpyPopen(real_popen):
        def __init__(self, args, *a, **k):
            calls.append(("popen", list(args) if not isinstance(args, str) else args))
            super().__init__(args, *a, **k)

    monkeypatch.setattr(subprocess, "Popen", SpyPopen)
    from app.claudeClient import ClaudeError
    from tests.conftest import FakeAnalyzer, lesson
    mgr = make_manager(analyzer=FakeAnalyzer(lesson(), ClaudeError("cli_error", "x")))
    with TestClient(create_app(settings, mgr, EventBroker()), base_url="http://127.0.0.1") as c:
        c.get("/")
        mgr.trigger()
        mgr.trigger()
    assert not [c for c in calls if c[0] != "popen"]
    for _, args in calls:
        flat = " ".join(map(str, args))
        assert "open" not in Path(str(args[0])).name and "activate" not in flat
