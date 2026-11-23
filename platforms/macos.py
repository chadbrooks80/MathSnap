"""macOS-specific capture, key mapping, and notifications."""
from __future__ import annotations

import logging
import subprocess
from pathlib import Path

from app.screenshots import CaptureCancelled, CaptureError

log = logging.getLogger(__name__)

SCREENCAPTURE = "/usr/sbin/screencapture"

# Physical (ANSI layout) virtual key codes -> character. Used so that a
# hotkey such as Cmd+Option+A still matches when Option turns "a" into "å".
MAC_VK_TO_CHAR = {
    0x00: "a", 0x01: "s", 0x02: "d", 0x03: "f", 0x04: "h", 0x05: "g", 0x06: "z", 0x07: "x",
    0x08: "c", 0x09: "v", 0x0B: "b", 0x0C: "q", 0x0D: "w", 0x0E: "e", 0x0F: "r", 0x10: "y",
    0x11: "t", 0x12: "1", 0x13: "2", 0x14: "3", 0x15: "4", 0x16: "6", 0x17: "5", 0x19: "9",
    0x1A: "7", 0x1C: "8", 0x1D: "0", 0x1F: "o", 0x20: "u", 0x22: "i", 0x23: "p", 0x25: "l",
    0x26: "j", 0x28: "k", 0x2D: "n", 0x2E: "m",
}


REGION_TIMEOUT = 60.0      # the student is dragging a box by hand
FULLSCREEN_TIMEOUT = 15.0


class MacScreenCapture:
    """mode="region": crosshair, the user drags a box around one problem (Esc cancels).
    mode="fullscreen": silent capture of the whole main display."""

    def __init__(self, mode: str = "region", timeout: float | None = None):
        if mode not in ("region", "fullscreen"):
            raise ValueError(f"unknown capture mode {mode!r}")
        self.mode = mode
        self.timeout = timeout if timeout is not None else (REGION_TIMEOUT if mode == "region" else FULLSCREEN_TIMEOUT)

    def command(self, dest: Path) -> list[str]:
        # -x: no sound. Region: -i interactive + -s mouse-selection only (no window/space toggle).
        # Fullscreen: -m main monitor only. Absolute path, no shell.
        flags = ["-x", "-i", "-s"] if self.mode == "region" else ["-x", "-m"]
        return [SCREENCAPTURE, *flags, str(Path(dest).resolve())]

    def capture(self, dest: Path) -> None:
        dest = Path(dest)
        try:
            proc = subprocess.run(self.command(dest), shell=False, capture_output=True, text=True,
                                  timeout=self.timeout)
        except FileNotFoundError as exc:
            raise CaptureError("capture_unavailable", "macOS screencapture tool was not found.") from exc
        except subprocess.TimeoutExpired as exc:
            if self.mode == "region":
                # Nobody finished a selection in time (subprocess.run already killed screencapture).
                raise CaptureCancelled("No area was selected in time.") from exc
            raise CaptureError("capture_timeout", "Taking the screenshot took too long.") from exc

        if self.mode == "region":
            # Esc exits without writing a file (exit code may be 0 or non-zero). Treat any
            # missing/empty result as a cancel, never as an error.
            if proc.returncode != 0 or not dest.exists() or dest.stat().st_size == 0:
                log.info("Region selection cancelled (rc=%s)", proc.returncode)
                raise CaptureCancelled()
            return

        if proc.returncode != 0:
            detail = (proc.stderr or "").strip()[:200]
            log.warning("screencapture failed rc=%s: %s", proc.returncode, detail)
            if "permission" in detail.lower() or "not authorized" in detail.lower():
                raise CaptureError("screen_permission",
                                   "MathSnap needs Screen Recording permission. Open System Settings → "
                                   "Privacy & Security → Screen & System Audio Recording and enable your "
                                   "terminal app, then restart MathSnap.")
            raise CaptureError("capture_failed",
                               "The screenshot failed. Check Screen Recording permission for your terminal "
                               "in System Settings → Privacy & Security.")


def notify(title: str, message: str) -> None:
    """Post a macOS Notification Center banner. Never opens or focuses any app.

    Text is passed via argv (not interpolated into the script) so it cannot
    inject AppleScript.
    """
    script = [
        "on run argv",
        "display notification (item 2 of argv) with title (item 1 of argv)",
        "end run",
    ]
    cmd = ["/usr/bin/osascript"]
    for line in script:
        cmd += ["-e", line]
    cmd += [title[:100], message[:300]]
    try:
        subprocess.run(cmd, shell=False, capture_output=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.debug("notification failed: %s", exc)
