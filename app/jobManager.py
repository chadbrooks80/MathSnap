"""Owns the single active job, the last completed lesson, and the state machine.

ready -> capturing -> analyzing -> completed | notice | error -> ready
"""
from __future__ import annotations

import json
import logging
import os
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from app.claudeClient import ClaudeError
from app.events import EventBroker
from app.screenshots import CaptureCancelled, CaptureError, Capturer, capture_path, capture_screenshot, is_valid_job_id, new_job_id

log = logging.getLogger(__name__)

RUNNING = ("capturing", "analyzing")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Job:
    jobId: str
    status: str
    createdAt: str = field(default_factory=_now_iso)
    finishedAt: str | None = None
    message: str | None = None
    errorCode: str | None = None
    lesson: dict | None = None  # set for completed and notice outcomes


@dataclass
class TriggerResult:
    started: bool
    reason: str  # started | busy | no_client | debounced
    jobId: str | None = None


class JobManager:
    def __init__(self, *, broker: EventBroker, capturer: Capturer, analyzer, captures_dir: Path,
                 notifier: Callable[[str, str], None] | None = None, url: str = "",
                 snapshot_path: Path | None = None, run_async: bool = True):
        self.broker = broker
        self.capturer = capturer
        self.analyzer = analyzer  # object with analyze(image_path, workdir) -> ClaudeResult
        self.captures_dir = Path(captures_dir)
        self.notifier = notifier or (lambda title, msg: None)
        self.url = url
        self.snapshot_path = snapshot_path
        self.run_async = run_async
        self._lock = threading.Lock()
        self._current: Job | None = None
        self._last_outcome: Job | None = None
        self._last_lesson: Job | None = None
        self._screenshots: dict[str, Path] = {}
        self._thread: threading.Thread | None = None
        self._shutting_down = False
        self._load_snapshot()

    # ---- public API -------------------------------------------------
    def trigger(self) -> TriggerResult:
        """Called by the hotkey listener. Never opens or focuses a browser."""
        with self._lock:
            if self._shutting_down:
                return TriggerResult(False, "shutting_down")
            if self._current is not None:
                busy = self._current.jobId
            else:
                busy = None
                clients = self.broker.connected_clients()
                if clients == 0:
                    job = None
                else:
                    job = Job(jobId=new_job_id(), status="capturing")
                    self._current = job
        if busy:
            log.info("Hotkey ignored: job %s still running", busy)
            self.notifier("MathSnap is busy", "Still working on the last problem. Please wait.")
            return TriggerResult(False, "busy", busy)
        if job is None:
            log.warning("Hotkey ignored: no MathSnap page is connected (open %s)", self.url)
            self.notifier("Open MathSnap first", f"Open {self.url} in your browser, then press the shortcut again.")
            return TriggerResult(False, "no_client")

        self._publish("status_changed", job)
        if self.run_async:
            self._thread = threading.Thread(target=self._run, args=(job,), name=f"job-{job.jobId}", daemon=True)
            self._thread.start()
        else:
            self._run(job)
        return TriggerResult(True, "started", job.jobId)

    def state(self) -> dict[str, Any]:
        with self._lock:
            current = self._current
            return {
                "status": current.status if current else "ready",
                "currentJob": self._job_public(current),
                "lastOutcome": self._job_public(self._last_outcome),
                "lastLesson": self._job_public(self._last_lesson),
                "connectedClients": self.broker.connected_clients(),
            }

    def screenshot_for(self, job_id: str) -> Path | None:
        if not is_valid_job_id(job_id):
            return None
        with self._lock:
            path = self._screenshots.get(job_id)
        if path and path.exists():
            return path
        return None

    def wait_idle(self, timeout: float = 10) -> None:
        t = self._thread
        if t:
            t.join(timeout)

    def shutdown(self) -> None:
        with self._lock:
            self._shutting_down = True
        for part in (self.capturer, self.analyzer):  # close a selection overlay / stop a running CLI
            cancel = getattr(part, "cancel", None)
            if cancel:
                cancel()
        self.wait_idle(5)

    # ---- worker -----------------------------------------------------
    def _run(self, job: Job) -> None:
        try:
            try:
                path = capture_screenshot(self.capturer, self.captures_dir, job.jobId)
            except CaptureCancelled:
                self._cancel(job)
                return
            except CaptureError as exc:
                self._finish(job, "error", message=exc.message, code=exc.code)
                return
            with self._lock:
                self._screenshots[job.jobId] = path
            self._set_status(job, "analyzing")
            try:
                result = self.analyzer.analyze(path, self.captures_dir)
            except ClaudeError as exc:
                self._finish(job, "error", message=exc.message, code=exc.code)
                return
            lesson = result.lesson
            if lesson["status"] == "solved":
                self._finish(job, "completed", lesson=lesson)
            else:
                self._finish(job, "notice", lesson=lesson, message=lesson["message"], code=lesson["status"])
        except Exception:  # never leave the app stuck in "analyzing"
            log.exception("Unexpected failure in job %s", job.jobId)
            self._finish(job, "error", message="Something went wrong inside MathSnap.", code="internal")

    def _cancel(self, job: Job) -> None:
        """User pressed Esc: back to ready. No error, no Claude call, outcome/lesson untouched."""
        with self._lock:
            job.status = "cancelled"
            job.finishedAt = _now_iso()
            self._current = None
        log.info("Job %s cancelled by the user", job.jobId)
        self._publish("job_cancelled", job)

    def _set_status(self, job: Job, status: str) -> None:
        with self._lock:
            job.status = status
        self._publish("status_changed", job)

    def _finish(self, job: Job, status: str, *, lesson: dict | None = None, message: str | None = None,
                code: str | None = None) -> None:
        with self._lock:
            job.status = status
            job.lesson = lesson
            job.message = message
            job.errorCode = code
            job.finishedAt = _now_iso()
            self._last_outcome = job
            if status == "completed":
                self._last_lesson = job
            self._current = None
        if status == "completed":
            self._save_snapshot(job)
            self._publish("lesson_ready", job)
        else:
            log.info("Job %s ended as %s (%s)", job.jobId, status, code)
            self._publish("job_failed", job)

    # ---- helpers ----------------------------------------------------
    def _publish(self, event: str, job: Job) -> None:
        self.broker.publish(event, {"jobId": job.jobId, "status": job.status})

    def _job_public(self, job: Job | None) -> dict | None:
        if job is None:
            return None
        data = asdict(job)
        path = self._screenshots.get(job.jobId)
        data["hasScreenshot"] = bool(path and path.exists())
        return data

    def _save_snapshot(self, job: Job) -> None:
        if not self.snapshot_path:
            return
        try:
            tmp = self.snapshot_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(asdict(job)), encoding="utf-8")
            os.chmod(tmp, 0o600)
            tmp.replace(self.snapshot_path)
        except OSError as exc:
            log.warning("Could not save last lesson: %s", exc)

    def _load_snapshot(self) -> None:
        if not self.snapshot_path or not self.snapshot_path.exists():
            return
        try:
            data = json.loads(self.snapshot_path.read_text(encoding="utf-8"))
            job = Job(**data)
            if job.status == "completed" and job.lesson and is_valid_job_id(job.jobId):
                self._last_lesson = job
                path = capture_path(self.captures_dir, job.jobId)
                if path.exists():
                    self._screenshots[job.jobId] = path
        except (OSError, ValueError, TypeError) as exc:
            log.warning("Ignoring unreadable lesson snapshot: %s", exc)
