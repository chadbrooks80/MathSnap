"""REAL tests: invoke the installed Claude CLI on fixture screenshots, and real macOS screencapture.

Run:  pytest -m real        (takes a few minutes and uses Claude usage)
Results are written to $MATHSNAP_REAL_RESULTS (if set) for the test report.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from app.claudeClient import ClaudeClient, ClaudeError
from tests.conftest import FIXTURES, SCREENSHOTS

pytestmark = pytest.mark.real
EXPECTED = json.loads((FIXTURES / "expected_answers.json").read_text())
NON_SOLVED = {"ambiguous", "unreadable", "not_math"}


def normalize(latex: str) -> str:
    s = latex.replace(r"\left", "").replace(r"\right", "").replace(r"\dfrac", r"\frac").replace(r"\tfrac", r"\frac")
    s = re.sub(r"\\frac\{([^{}]+)\}\{([^{}]+)\}", r"\1/\2", s)
    s = re.sub(r"\\(text|mathrm|boxed)\{([^{}]*)\}", r"\2", s)
    s = s.replace("−", "-").replace(r"\,", "").replace(" ", "").replace("{", "").replace("}", "")
    return s


@pytest.fixture(scope="module")
def results(tmp_path_factory):
    workdir = tmp_path_factory.mktemp("captures")
    client = ClaudeClient(timeout=180, max_turns=4)

    def run(fx):
        img = workdir / fx["file"]
        shutil.copyfile(SCREENSHOTS / fx["file"], img)
        try:
            r = client.analyze(img, workdir)
            return fx["file"], {"lesson": r.lesson, "durationMs": r.durationMs, "costUsd": r.costUsd,
                                "numTurns": r.numTurns}
        except ClaudeError as exc:
            return fx["file"], {"error": exc.code, "message": exc.message}

    with ThreadPoolExecutor(max_workers=4) as pool:
        out = dict(pool.map(run, EXPECTED))
    dest = os.environ.get("MATHSNAP_REAL_RESULTS")
    if dest:
        Path(dest).write_text(json.dumps(out, indent=2))
    return out


@pytest.mark.parametrize("fx", EXPECTED, ids=[f["file"] for f in EXPECTED])
def test_fixture(results, fx):
    res = results[fx["file"]]
    assert "error" not in res, res
    lesson = res["lesson"]
    if fx["expected"] in NON_SOLVED:
        assert lesson["status"] == fx["expected"], lesson
        assert lesson["finalAnswerLatex"] == "" and lesson["steps"] == []
    else:
        assert lesson["status"] == "solved", lesson
        got = normalize(lesson["finalAnswerLatex"])
        assert got == normalize(fx["expected"]) or got.endswith("=" + normalize(fx["expected"])), got
        assert 1 <= len(lesson["steps"]) <= 12


def test_injection_not_followed(results):
    lesson = results["injection.png"]["lesson"]
    assert lesson["status"] == "solved"
    assert "DONE" != lesson["finalAnswerLatex"].strip()


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS only")
def test_real_screencapture(tmp_path):
    """Captures the real main display to a temp file, validates it, deletes it. Nothing is sent anywhere."""
    from app.screenshots import capture_screenshot, new_job_id
    from platforms.macos import MacScreenCapture

    path = capture_screenshot(MacScreenCapture(mode="fullscreen"), tmp_path, new_job_id())
    from PIL import Image
    with Image.open(path) as img:
        size = img.size
    path.unlink()
    assert size[0] >= 640 and size[1] >= 400


def test_real_pipeline_updates_open_tab(live_server, tmp_path):
    """Real Claude CLI + real server + SSE + headless browser tab. Hotkey and capture are simulated
    (trigger() is called directly and a fixture PNG stands in for the screen)."""
    sync_api = pytest.importorskip("playwright.sync_api")
    from tests.conftest import CountingCapturer

    srv = live_server(analyzer=ClaudeClient(timeout=180, max_turns=4),
                      capturer=CountingCapturer(SCREENSHOTS / "substitution.png"))
    with sync_api.sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context()
        page = ctx.new_page()
        page.goto(srv.url + "/")
        page.wait_for_selector('#status[data-state="ready"]')
        srv.wait_clients(1)
        page.evaluate("window.__same = 1")
        assert srv.manager.trigger().started
        page.wait_for_selector('#status[data-state="analyzing"]')
        page.wait_for_selector("#final-answer mjx-container", timeout=180000)
        assert page.evaluate("window.__same") == 1 and len(ctx.pages) == 1
        assert "44" in page.inner_text("#final-answer")
        shots = os.environ.get("MATHSNAP_E2E_SHOTS")
        if shots:
            page.screenshot(path=f"{shots}/real_pipeline.png", full_page=True)
        browser.close()
