"""Headless-browser tests of the persistent page (Playwright + real uvicorn + real MathJax CDN).

Run:  pytest -m e2e
The browser here is launched by the *test harness*, never by MathSnap itself.
"""
import os
import sys

import pytest

from app.claudeClient import ClaudeError
from tests.conftest import FakeAnalyzer, lesson

pytestmark = pytest.mark.e2e
pw = pytest.importorskip("playwright.sync_api")

SHOT_DIR = os.environ.get("MATHSNAP_E2E_SHOTS")
CSP_ERRORS: list[str] = []


@pytest.fixture(autouse=True)
def no_csp_violations():
    CSP_ERRORS.clear()
    yield
    assert CSP_ERRORS == []


@pytest.fixture
def browser():
    with pw.sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


def open_page(browser, srv, **kw):
    ctx = browser.new_context(**kw)
    pages = []
    ctx.on("page", lambda pg: pages.append(pg))
    page = ctx.new_page()
    page.on("console", lambda m: m.type == "error" and "Content Security Policy" in m.text
            and CSP_ERRORS.append(m.text))
    page.goto(srv.url + "/")
    page.wait_for_selector('#status[data-state="ready"]', timeout=10000)
    srv.wait_clients(1)
    page.evaluate("window.__sameDocument = 'yes'")  # disappears if the page ever reloads/navigates
    return ctx, page, pages


def assert_same_document(page, url):
    assert page.evaluate("window.__sameDocument") == "yes"
    assert page.url == url + "/"


def test_lesson_appears_in_same_tab_with_mathjax(browser, live_server):
    srv = live_server()
    ctx, page, pages = open_page(browser, srv)
    assert page.is_visible("#empty") and not page.is_visible("#lesson")

    srv.manager.trigger()
    page.wait_for_selector("#lesson:not([hidden])")
    page.wait_for_selector("#final-answer mjx-container", timeout=20000)
    assert page.locator("#steps > li").count() == 3
    titles = page.locator("#steps h3").all_inner_texts()
    assert titles == ["Distribute", "Add 12", "Divide by 6"]
    assert page.locator(".step-num").all_inner_texts() == ["Step 1", "Step 2", "Step 3"]
    assert page.locator("#problem-latex mjx-container").count() == 1
    assert page.locator("#steps mjx-container").count() == 3
    assert page.locator("#tip").is_visible()
    assert_same_document(page, srv.url)
    assert len(pages) == 1 and len(ctx.pages) == 1  # no extra tab/window
    if SHOT_DIR:
        page.screenshot(path=f"{SHOT_DIR}/lesson_light.png", full_page=True)
    ctx.close()


def test_previous_lesson_stays_visible_while_analyzing(browser, live_server):
    second = lesson(problemText="Add.", problemLatex=r"\frac{3}{4}+\frac{1}{8}", finalAnswerLatex=r"\frac{7}{8}",
                    steps=[{"title": "Common denominator", "explanation": "Use eighths.",
                            "latex": r"\frac{6}{8}+\frac{1}{8}"},
                           {"title": "Add numerators", "explanation": "6 + 1 = 7.", "latex": r"\frac{7}{8}"}])
    srv = live_server(analyzer=FakeAnalyzer(lesson(), second))
    ctx, page, pages = open_page(browser, srv)
    srv.manager.trigger()
    srv.manager.wait_idle()
    page.wait_for_selector("#final-answer mjx-container", timeout=20000)

    srv.analyzer.release.clear()
    srv.manager.trigger()
    page.wait_for_selector('#status[data-state="analyzing"]')
    assert page.is_visible("#progress")
    assert page.locator("#steps h3").first.inner_text() == "Distribute"  # old lesson still shown
    assert page.title() == "MathSnap · Analyzing…"

    srv.analyzer.release.set()
    page.wait_for_selector('#steps h3:text("Common denominator")', timeout=10000)
    page.wait_for_selector('#status[data-state="ready"]')
    assert page.locator("#steps > li").count() == 2
    page.wait_for_selector("#final-answer mjx-container", timeout=20000)
    assert page.locator("#final-answer mjx-container").count() == 1
    assert_same_document(page, srv.url)
    assert len(ctx.pages) == 1
    ctx.close()


def test_error_keeps_last_lesson_and_shows_no_answer(browser, live_server):
    srv = live_server(analyzer=FakeAnalyzer(lesson(), ClaudeError("cli_usage_limit", "Claude's usage limit was reached.")))
    ctx, page, _ = open_page(browser, srv)
    srv.manager.trigger()
    page.wait_for_selector("#final-answer mjx-container", timeout=20000)
    srv.manager.trigger()
    page.wait_for_selector("#outcome:not([hidden])")
    assert "usage limit" in page.inner_text("#outcome")
    assert "cli_usage_limit" in page.inner_text("#outcome-code")
    assert page.is_visible("#previous-label") and page.is_visible("#lesson")
    assert page.locator("#steps h3").first.inner_text() == "Distribute"
    ctx.close()


def test_ambiguous_notice(browser, live_server):
    srv = live_server(analyzer=FakeAnalyzer(lesson(status="ambiguous", message="I can see more than one problem.")))
    ctx, page, _ = open_page(browser, srv)
    srv.manager.trigger()
    page.wait_for_selector("#outcome:not([hidden])")
    assert page.inner_text("#outcome-title") == "More than one problem"
    assert not page.is_visible("#lesson") and not page.is_visible("#outcome-code")
    ctx.close()


def test_model_text_is_never_html(browser, live_server):
    evil = lesson(problemText='<img src=x onerror="window.__pwned=1">',
                  steps=[{"title": "<b>bold?</b>", "explanation": "<script>window.__pwned=1</script>",
                          "latex": r"\href{javascript:window.__pwned=1}{x}"}])
    srv = live_server(analyzer=FakeAnalyzer(evil))
    ctx, page, _ = open_page(browser, srv)
    srv.manager.trigger()
    page.wait_for_selector("#lesson:not([hidden])")
    page.wait_for_timeout(1500)
    assert page.inner_text("#problem-text") == '<img src=x onerror="window.__pwned=1">'
    assert page.locator("#steps h3").inner_text() == "<b>bold?</b>"
    assert page.locator("#lesson img").count() == 0 or not page.locator("#lesson img").first.get_attribute("onerror")
    assert page.locator('a[href^="javascript"]').count() == 0
    assert page.evaluate("window.__pwned") is None
    ctx.close()


def test_bad_latex_does_not_break_page(browser, live_server):
    srv = live_server(analyzer=FakeAnalyzer(lesson(problemLatex=r"\frac{1}{", finalAnswerLatex=r"\badmacro{5}")))
    ctx, page, _ = open_page(browser, srv)
    srv.manager.trigger()
    page.wait_for_selector("#final-answer mjx-container", timeout=20000)
    assert page.locator("#steps > li").count() == 3  # rest of the lesson still rendered
    ctx.close()


def test_mathjax_unavailable_falls_back_to_raw_latex(browser, live_server):
    srv = live_server()
    ctx = browser.new_context()
    ctx.route("https://cdn.jsdelivr.net/**", lambda route: route.abort())
    page = ctx.new_page()
    page.goto(srv.url + "/")
    page.wait_for_selector('#status[data-state="ready"]')
    srv.wait_clients(1)
    srv.manager.trigger()
    page.wait_for_selector("#mathjax-warning:not([hidden])", timeout=15000)
    assert "x=5" in page.inner_text("#final-answer")
    ctx.close()


def test_reload_mid_analysis_restores_state(browser, live_server):
    srv = live_server()
    ctx, page, _ = open_page(browser, srv)
    srv.analyzer.release.clear()
    srv.manager.trigger()
    page.wait_for_selector('#status[data-state="analyzing"]')
    page.reload()
    page.wait_for_selector('#status[data-state="analyzing"]')
    srv.analyzer.release.set()
    page.wait_for_selector("#lesson:not([hidden])", timeout=10000)
    ctx.close()


def test_background_tab_still_updates(browser, live_server):
    srv = live_server()
    ctx, page, _ = open_page(browser, srv)
    other = ctx.new_page()
    other.goto("about:blank")
    other.bring_to_front()
    srv.manager.trigger()
    page.wait_for_selector("#lesson:not([hidden])", timeout=10000)
    assert_same_document(page, srv.url)
    ctx.close()


def test_closed_tab_then_manual_reopen_shows_lesson(browser, live_server):
    srv = live_server()
    ctx, page, _ = open_page(browser, srv)
    srv.manager.trigger()
    page.wait_for_selector("#lesson:not([hidden])")
    page.close()
    srv.wait_clients(0)
    assert srv.manager.trigger().reason == "no_client"
    page = ctx.new_page()
    page.goto(srv.url + "/")
    page.wait_for_selector("#final-answer mjx-container", timeout=20000)
    ctx.close()


def test_dark_mode_and_narrow_screen(browser, live_server):
    srv = live_server()
    ctx, page, _ = open_page(browser, srv, color_scheme="dark", viewport={"width": 390, "height": 844})
    srv.manager.trigger()
    page.wait_for_selector("#final-answer mjx-container", timeout=20000)
    bg = page.evaluate("getComputedStyle(document.body).backgroundColor")
    assert bg == "rgb(18, 21, 29)"
    overflow = page.evaluate("document.documentElement.scrollWidth > window.innerWidth")
    assert not overflow
    if SHOT_DIR:
        page.screenshot(path=f"{SHOT_DIR}/lesson_dark_mobile.png", full_page=True)
    ctx.close()


def test_cancelled_selection_returns_to_ready_and_keeps_lesson(browser, live_server):
    from app.screenshots import CaptureCancelled

    srv = live_server()
    ctx, page, _ = open_page(browser, srv)
    label = "Ctrl+Alt+A" if sys.platform == "win32" else "⌘⌥A"
    assert f"Press {label}, then drag around the problem." in page.inner_text("#idle-hint")
    srv.manager.trigger()
    page.wait_for_selector("#final-answer mjx-container", timeout=20000)

    class Escaped:
        def capture(self, dest):
            raise CaptureCancelled()

    srv.manager.capturer = Escaped()
    srv.manager.trigger()
    srv.manager.wait_idle()
    page.wait_for_selector('#status[data-state="ready"]')
    page.wait_for_timeout(500)
    assert page.is_hidden("#outcome")            # no error card
    assert page.locator("#steps h3").first.inner_text() == "Distribute"
    assert_same_document(page, srv.url)
    ctx.close()
