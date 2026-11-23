"""Windows-specific capture, key mapping, keyboard state, and notifications.

Mirrors platforms/macos.py. Region capture runs platforms/win_region_select.py
in a child process: it is the Windows counterpart of `screencapture -i -s`
(crosshair, drag a box, Esc cancels) so the app process never hosts a GUI
toolkit or changes its own DPI awareness.
"""
from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
from pathlib import Path

from app.screenshots import CaptureCancelled, CaptureError

log = logging.getLogger(__name__)

HELPER = Path(__file__).resolve().parent / "win_region_select.py"
CREATE_NO_WINDOW = 0x08000000

# Helper exit codes (keep in sync with win_region_select.py).
RC_OK, RC_ERROR, RC_CANCELLED = 0, 1, 2

# Windows virtual-key codes for letters and digits. VK_A..VK_Z follow the key's
# *label* on the active layout, which is what a user means by "Ctrl+Alt+A".
WIN_VK_TO_CHAR = {**{0x41 + i: chr(ord("a") + i) for i in range(26)},
                  **{0x30 + i: str(i) for i in range(10)}}

REGION_TIMEOUT = 60.0      # the student is dragging a box by hand
FULLSCREEN_TIMEOUT = 15.0

_VK_MODIFIERS = {  # virtual key -> matcher modifier name
    0xA0: "shift", 0xA1: "shift",   # VK_LSHIFT, VK_RSHIFT
    0xA2: "ctrl", 0xA3: "ctrl",     # VK_LCONTROL, VK_RCONTROL
    0xA4: "alt",                    # VK_LMENU
    0xA5: "altgr",                  # VK_RMENU (AltGr on international layouts)
    0x5B: "cmd", 0x5C: "cmd",       # VK_LWIN, VK_RWIN
}


def modifier_state() -> set[str]:
    """Modifiers physically held right now, read with GetAsyncKeyState.

    Called from inside the keyboard hook when the main key goes down, so it
    is immune to releases the hook never saw (secure desktop, lock screen).
    """
    import ctypes

    get = ctypes.windll.user32.GetAsyncKeyState
    return {name for vk, name in _VK_MODIFIERS.items() if get(vk) & 0x8000}


def helper_python() -> str:
    """The interpreter that runs the selection overlay (the venv's python.exe; CREATE_NO_WINDOW hides its console)."""
    return sys.executable


class WindowsScreenCapture:
    """mode="region": crosshair overlay, the user drags a box around one problem (Esc cancels).
    mode="fullscreen": silent capture of the whole primary display."""

    def __init__(self, mode: str = "region", timeout: float | None = None):
        if mode not in ("region", "fullscreen"):
            raise ValueError(f"unknown capture mode {mode!r}")
        self.mode = mode
        self.timeout = timeout if timeout is not None else (REGION_TIMEOUT if mode == "region" else FULLSCREEN_TIMEOUT)
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None

    def command(self, dest: Path) -> list[str]:
        # -I: isolated mode (no user site, no PYTHON* env vars, script dir not on sys.path).
        return [helper_python(), "-I", str(HELPER), "--mode", self.mode, "--out", str(Path(dest).resolve()),
                "--timeout", str(int(self.timeout)), "--parent-pid", str(os.getpid())]

    def capture(self, dest: Path) -> None:
        dest = Path(dest)
        try:
            proc = subprocess.Popen(self.command(dest), shell=False, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                    encoding="utf-8", errors="replace", creationflags=CREATE_NO_WINDOW)
        except OSError as exc:
            raise CaptureError("capture_unavailable", f"The screenshot tool could not start: {exc}") from exc
        with self._lock:
            self._proc = proc
        try:
            # The helper enforces its own timeout; this is only a backstop.
            _, stderr = proc.communicate(timeout=self.timeout + 10)
        except subprocess.TimeoutExpired as exc:
            proc.kill()
            proc.communicate()
            if self.mode == "region":
                raise CaptureCancelled("No area was selected in time.") from exc
            raise CaptureError("capture_timeout", "Taking the screenshot took too long.") from exc
        finally:
            with self._lock:
                self._proc = None
        rc = proc.returncode
        detail = (stderr or "").strip()[-300:]
        log.debug("Screenshot helper rc=%s: %s", rc, detail)

        if rc == RC_CANCELLED or (rc == RC_OK and self.mode == "region"
                                  and (not dest.exists() or dest.stat().st_size == 0)):
            log.info("Region selection cancelled (rc=%s%s)", rc, f": {detail}" if detail else "")
            dest.unlink(missing_ok=True)
            raise CaptureCancelled()
        if rc != RC_OK:
            log.warning("Screenshot helper failed rc=%s: %s", rc, detail)
            dest.unlink(missing_ok=True)
            raise CaptureError("capture_failed", "The screenshot failed. Restart MathSnap and try again; "
                                                 "the log file has details.")

    def cancel(self) -> None:
        """Close the selection overlay (used on shutdown)."""
        with self._lock:
            proc = self._proc
        if proc and proc.poll() is None:
            proc.kill()


_TOAST_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$null = [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
$xml = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$texts = $xml.GetElementsByTagName('text')
$null = $texts.Item(0).AppendChild($xml.CreateTextNode($env:MATHSNAP_TOAST_TITLE))
$null = $texts.Item(1).AppendChild($xml.CreateTextNode($env:MATHSNAP_TOAST_MESSAGE))
$toast = [Windows.UI.Notifications.ToastNotification]::new($xml)
$appId = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($appId).Show($toast)
"""


def notify(title: str, message: str) -> None:
    """Show a Windows toast notification. Never opens or focuses any app.

    The text is passed in environment variables and inserted with
    CreateTextNode, so it can't inject PowerShell or toast XML.
    """
    powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    env = {**os.environ, "MATHSNAP_TOAST_TITLE": title[:100], "MATHSNAP_TOAST_MESSAGE": message[:300]}
    cmd = [str(powershell), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", _TOAST_SCRIPT]
    try:
        proc = subprocess.run(cmd, shell=False, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=15, env=env, creationflags=CREATE_NO_WINDOW)
        if proc.returncode != 0:
            log.debug("toast failed: %s", (proc.stderr or "").strip()[:200])
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.debug("notification failed: %s", exc)
