"""MathSnap entrypoint.

    python main.py --dev      # http://localhost:3000
    python main.py            # production default http://127.0.0.1:54827

MathSnap never opens or focuses a browser. Open the printed URL yourself and
leave that tab open; it updates live after each ⌘⌥A capture.
"""
from __future__ import annotations

import argparse
import errno
import json
import logging
import logging.handlers
import socket
import subprocess
import sys

import uvicorn

from app.claudeClient import ClaudeClient, resolve_executable
from app.config import ConfigError, Settings, ensure_private_dir, load_config
from app.events import EventBroker
from app.hotkeys import HotkeyError, HotkeyListener, parse_hotkey
from app.jobManager import JobManager
from app.notifications import make_notifier
from app.screenshots import cleanup_expired
from app.server import create_app

log = logging.getLogger("mathsnap")


class PortInUseError(RuntimeError):
    pass


def setup_logging(settings: Settings, verbose: bool) -> None:
    ensure_private_dir(settings.logsDir)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s", "%H:%M:%S")
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    console = logging.StreamHandler()
    console.setFormatter(fmt)
    root.addHandler(console)
    fileh = logging.handlers.RotatingFileHandler(settings.logsDir / "mathsnap.log", maxBytes=1_000_000, backupCount=3)
    fileh.setFormatter(fmt)
    root.addHandler(fileh)


def _something_listening(host: str, port: int, family: int) -> bool:
    try:
        with socket.socket(family, socket.SOCK_STREAM) as s:
            s.settimeout(0.3)
            return s.connect_ex((host, port)) == 0
    except OSError:
        return False


def bind_socket(host: str, port: int) -> socket.socket:
    """Bind the server socket up front so a busy port fails loudly (no fallback port)."""
    # A server on ::1 or 127.0.0.1 would capture browser traffic to localhost:<port>.
    if _something_listening("127.0.0.1", port, socket.AF_INET) or (
            socket.has_ipv6 and _something_listening("::1", port, socket.AF_INET6)):
        raise PortInUseError(port)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind((host, port))
    except OSError as exc:
        sock.close()
        if exc.errno in (errno.EADDRINUSE, errno.EACCES):
            raise PortInUseError(port) from exc
        raise
    sock.listen(64)
    sock.set_inheritable(True)
    return sock


def claude_preflight(settings: Settings) -> dict:
    info = {"found": False, "version": None, "loggedIn": None}
    exe = resolve_executable(settings.claudeExecutable)
    if not exe:
        log.error("Claude Code CLI not found. Install it, then run `claude` once to sign in.")
        return info
    info["found"] = True
    try:
        info["version"] = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=15).stdout.strip()
        auth = subprocess.run([exe, "auth", "status"], capture_output=True, text=True, timeout=15)
        info["loggedIn"] = bool(json.loads(auth.stdout or "{}").get("loggedIn"))
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError) as exc:
        log.warning("Could not check Claude CLI status: %s", exc)
    if info["loggedIn"] is False:
        log.error("Claude CLI is not signed in. Run `claude` in a terminal and log in.")
    else:
        log.info("Claude CLI %s (signed in: %s)", info["version"], info["loggedIn"])
    return info


def build(settings: Settings, capturer=None, analyzer=None):
    ensure_private_dir(settings.dataDir)
    ensure_private_dir(settings.capturesDir)
    broker = EventBroker(stale_seconds=settings.clientStaleSeconds)
    if capturer is None:
        if settings.platform != "macos" or sys.platform != "darwin":
            raise SystemExit("This build only supports macOS. Windows support is deferred.")
        from platforms.macos import MacScreenCapture
        capturer = MacScreenCapture(mode=settings.captureMode)
    analyzer = analyzer or ClaudeClient(settings.claudeExecutable, timeout=settings.claudeTimeoutSeconds,
                                        max_turns=settings.claudeMaxTurns, model=settings.claudeModel)
    manager = JobManager(broker=broker, capturer=capturer, analyzer=analyzer, captures_dir=settings.capturesDir,
                         notifier=make_notifier(settings.enableNotifications), url=settings.url,
                         snapshot_path=settings.dataDir / "last_lesson.json")
    return broker, manager


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="MathSnap local math tutor")
    parser.add_argument("--dev", action="store_true", help="development mode (port 3000)")
    parser.add_argument("--port", type=int, help="explicit port override")
    parser.add_argument("--config", help="path to config.json")
    parser.add_argument("--no-hotkey", action="store_true", help="run the web UI without the global shortcut")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)

    try:
        from pathlib import Path
        settings = load_config(Path(args.config) if args.config else None,
                               mode="development" if args.dev else "production", port_override=args.port)
        hotkey = parse_hotkey(settings.hotkey)
    except (ConfigError, HotkeyError) as exc:
        print(f"MathSnap configuration error: {exc}", file=sys.stderr)
        return 2

    setup_logging(settings, args.verbose)
    try:
        sock = bind_socket(settings.host, settings.port)
    except PortInUseError:
        log.error("Port %d is already in use, so MathSnap cannot start at %s.\n"
                  "  • Stop the other program:   lsof -nP -iTCP:%d -sTCP:LISTEN   then  kill <PID>\n"
                  "  • or choose another port:   python main.py %s--port <PORT>  (and open that URL instead)",
                  settings.port, settings.url, settings.port, "--dev " if settings.dev else "")
        return 3

    cleanup_expired(settings.capturesDir, settings.retainScreenshotMinutes)
    preflight = claude_preflight(settings)
    broker, manager = build(settings)
    app = create_app(settings, manager, broker, preflight=preflight)

    listener = None
    if not args.no_hotkey:
        from platforms.macos import MAC_VK_TO_CHAR
        listener = HotkeyListener(hotkey, manager.trigger, MAC_VK_TO_CHAR)
        try:
            listener.start()
        except Exception as exc:  # keep the UI usable even if keyboard monitoring fails
            log.error("Global shortcut could not start: %s", exc)
            listener = None

    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", workers=1, reload=False,
                                           timeout_graceful_shutdown=2))
    label = hotkey.label(settings.platform)
    log.info("MathSnap (%s) is ready.", settings.mode)
    log.info("  1. Open %s in your browser yourself and leave the tab open (MathSnap never opens it).", settings.url)
    log.info("  2. Show a math problem on your main screen and press %s.", label)
    log.info("  Screenshots are kept for %d min in %s", settings.retainScreenshotMinutes, settings.capturesDir)
    log.info("  Press Ctrl+C here to quit.")
    try:
        server.run(sockets=[sock])
    finally:
        log.info("Shutting down…")
        if listener:
            listener.stop()
        manager.shutdown()
        sock.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
