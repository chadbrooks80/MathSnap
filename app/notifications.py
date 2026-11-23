"""Optional local notifications. These never open, focus, or navigate a browser."""
from __future__ import annotations

import logging
import sys
import threading
from typing import Callable

log = logging.getLogger(__name__)


def make_notifier(enabled: bool) -> Callable[[str, str], None]:
    def notifier(title: str, message: str) -> None:
        log.info("%s: %s", title, message)
        if not enabled or sys.platform != "darwin":
            return
        from platforms.macos import notify

        # Fire-and-forget so the hotkey thread is never blocked.
        threading.Thread(target=notify, args=(title, message), daemon=True).start()

    return notifier
