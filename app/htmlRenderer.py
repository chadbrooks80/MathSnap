"""View-model helpers for the persistent page.

The page itself is a fixed Jinja2 template. Lesson content is never rendered
as HTML on the server or the client: the frontend inserts model text with
textContent, and MathJax typesets the LaTeX. This module only prepares the
small amount of static context the template needs (all auto-escaped by Jinja2).
"""
from __future__ import annotations

from typing import Any

from app.config import Settings
from app.hotkeys import parse_hotkey


def page_context(settings: Settings) -> dict[str, Any]:
    hotkey = parse_hotkey(settings.hotkey)
    return {
        "app_name": settings.appName,
        "hotkey_label": hotkey.label(settings.platform),
        "url": settings.url,
        "dev": settings.dev,
        "dev_reload": settings.dev and settings.enableFrontendDevReload,
        "retain_minutes": settings.retainScreenshotMinutes,
        "region": settings.captureMode == "region",
    }
