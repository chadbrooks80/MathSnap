from __future__ import annotations

import socket
import threading
import time
from pathlib import Path

import pytest
import uvicorn

from app.claudeClient import ClaudeResult
from app.config import parse_config
from app.events import EventBroker
from app.jobManager import JobManager
from app.screenshots import FileCapturer
from app.server import create_app

FIXTURES = Path(__file__).parent / "fixtures"
SCREENSHOTS = FIXTURES / "screenshots"

SOLVED = {
    "status": "solved",
    "message": "",
    "problemText": "Solve for x.",
    "problemLatex": "3(2x-4)=18",
    "steps": [
        {"title": "Distribute", "explanation": "Multiply 3 by each term inside.", "latex": "6x-12=18"},
        {"title": "Add 12", "explanation": "Undo the subtraction.", "latex": "6x=30"},
        {"title": "Divide by 6", "explanation": "Undo the multiplication.", "latex": "x=5"},
    ],
    "finalAnswerLatex": "x=5",
    "commonMistake": "Remember to multiply the 3 by both terms.",
}


def lesson(**overrides):
    data = {**SOLVED, **overrides}
    return data


class FakeAnalyzer:
    """Stands in for ClaudeClient. Returns queued results or raises queued errors."""

    def __init__(self, *results, delay: float = 0.0):
        self.results = list(results) or [lesson()]
        self.calls: list[Path] = []
        self.delay = delay
        self.release = threading.Event()
        self.release.set()

    def analyze(self, image_path, workdir):
        self.calls.append(Path(image_path))
        self.release.wait(5)
        if self.delay:
            time.sleep(self.delay)
        item = self.results.pop(0) if len(self.results) > 1 else self.results[0]
        if isinstance(item, Exception):
            raise item
        from app.responseValidator import validate_lesson
        return ClaudeResult(lesson=validate_lesson(item), durationMs=1, costUsd=0.0, numTurns=1)


class CountingCapturer(FileCapturer):
    def __init__(self, source=SCREENSHOTS / "linear.png"):
        super().__init__(source)
        self.calls = 0

    def capture(self, dest):
        self.calls += 1
        super().capture(dest)


class FakeBroker(EventBroker):
    """Broker whose client count can be forced, for JobManager unit tests."""

    def __init__(self, clients: int = 1):
        super().__init__()
        self.forced = clients

    def connected_clients(self):
        return self.forced


@pytest.fixture
def settings(tmp_path):
    s = parse_config({}, mode="development", data_dir=tmp_path / "data")
    s.capturesDir.mkdir(parents=True)
    return s


@pytest.fixture
def make_manager(settings):
    def _make(analyzer=None, capturer=None, clients=1, broker=None, notifier=None, run_async=False):
        broker = broker or FakeBroker(clients)
        mgr = JobManager(broker=broker, capturer=capturer or CountingCapturer(), analyzer=analyzer or FakeAnalyzer(),
                         captures_dir=settings.capturesDir, notifier=notifier, url=settings.url,
                         snapshot_path=settings.dataDir / "last_lesson.json", run_async=run_async)
        return mgr
    return _make


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class LiveServer:
    def __init__(self, settings, analyzer=None, capturer=None):
        self.settings = settings
        self.broker = EventBroker(stale_seconds=settings.clientStaleSeconds)
        self.analyzer = analyzer or FakeAnalyzer()
        self.capturer = capturer or CountingCapturer()
        self.manager = JobManager(broker=self.broker, capturer=self.capturer, analyzer=self.analyzer,
                                  captures_dir=settings.capturesDir, url=settings.url,
                                  snapshot_path=settings.dataDir / "last_lesson.json")
        self.app = create_app(settings, self.manager, self.broker)
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="warning"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self):
        self.thread.start()
        for _ in range(100):
            if self.server.started:
                return self
            time.sleep(0.05)
        raise RuntimeError("server did not start")

    def __exit__(self, *exc):
        self.manager.shutdown()
        self.server.should_exit = True
        self.thread.join(5)

    def wait_clients(self, n: int, timeout: float = 5) -> None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.broker.connected_clients() == n:
                return
            time.sleep(0.02)
        raise AssertionError(f"expected {n} clients, have {self.broker.connected_clients()}")


@pytest.fixture
def live_server(settings):
    servers = []

    def _make(**kw):
        srv = LiveServer(settings, **kw).__enter__()
        servers.append(srv)
        return srv

    yield _make
    for srv in servers:
        srv.__exit__(None, None, None)
