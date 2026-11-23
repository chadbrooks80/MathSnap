"""Optional local notifications (macOS banners, Windows toasts). These never open, focus, or navigate a browser."""
from __future__ import annotations

import logging
import sys
import threading
from typing import Callable

log = logging.getLogger(__name__)


def make_notifier(enabled: bool) -> Callable[[str, str], None]:
    def notifier(title: str, message: str) -> None:
        log.info("%s: %s", title, message)
        if not enabled:
            return
        if sys.platform == "darwin":
            from platforms.macos import notify
        elif sys.platform == "win32":
            from platforms.windows import notify
        else:
            return

        # Fire-and-forget so the hotkey thread is never blocked.
        threading.Thread(target=notify, args=(title, message), daemon=True).start()

    return notifier
