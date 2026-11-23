"""Screenshot capture abstraction, safe file naming, validation and retention."""
from __future__ import annotations

import logging
import os
import re
import secrets
import shutil
import time
from datetime import datetime
from pathlib import Path
from typing import Protocol

from PIL import Image, UnidentifiedImageError

log = logging.getLogger(__name__)

JOB_ID_RE = re.compile(r"^[0-9]{8}-[0-9]{6}-[0-9a-f]{8}$")


class CaptureError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class CaptureCancelled(CaptureError):
    """The user dismissed the region selector (Esc). Not an error: go quietly back to ready."""

    def __init__(self, message: str = "Capture cancelled."):
        super().__init__("capture_cancelled", message)


class Capturer(Protocol):
    def capture(self, dest: Path) -> None:
        """Write a PNG to dest, or raise CaptureError / CaptureCancelled."""


def new_job_id(now: datetime | None = None) -> str:
    now = now or datetime.now()
    return f"{now:%Y%m%d-%H%M%S}-{secrets.token_hex(4)}"


def is_valid_job_id(job_id: str) -> bool:
    return bool(JOB_ID_RE.match(job_id or ""))


def capture_path(captures_dir: Path, job_id: str) -> Path:
    if not is_valid_job_id(job_id):
        raise ValueError(f"invalid job id {job_id!r}")
    path = (captures_dir / f"{job_id}.png").resolve()
    if path.parent != captures_dir.resolve():
        raise ValueError("capture path escaped the captures directory")
    return path


def validate_png(path: Path, min_size: int = 8) -> tuple[int, int]:
    """Ensure the capture exists, is non-empty and decodes as a real image."""
    if not path.exists():
        raise CaptureError("capture_missing", "The screenshot file was not created.")
    if path.stat().st_size == 0:
        raise CaptureError("capture_empty", "The screenshot file is empty.")
    try:
        with Image.open(path) as img:
            img.verify()
        with Image.open(path) as img:
            width, height = img.size
            fmt = img.format
    except (UnidentifiedImageError, OSError) as exc:
        raise CaptureError("capture_unreadable", f"The screenshot could not be read as an image: {exc}") from exc
    if fmt != "PNG":
        raise CaptureError("capture_unreadable", f"Expected a PNG screenshot, got {fmt}.")
    if width < min_size or height < min_size:
        raise CaptureError("capture_too_small", "The screenshot is too small to contain a problem.")
    return width, height


def capture_screenshot(capturer: Capturer, captures_dir: Path, job_id: str) -> Path:
    dest = capture_path(captures_dir, job_id)
    if dest.exists():
        raise CaptureError("capture_exists", "A screenshot for this job already exists.")
    try:
        capturer.capture(dest)
        validate_png(dest)
    except CaptureError:
        dest.unlink(missing_ok=True)  # never leave a partial/invalid capture behind
        raise
    os.chmod(dest, 0o600)
    return dest


def cleanup_expired(captures_dir: Path, retain_minutes: int, now: float | None = None) -> list[Path]:
    """Delete capture PNGs older than the retention window. Returns removed files."""
    now = now if now is not None else time.time()
    cutoff = now - retain_minutes * 60
    removed: list[Path] = []
    if not captures_dir.exists():
        return removed
    for path in captures_dir.glob("*.png"):
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
                removed.append(path)
        except FileNotFoundError:
            continue
    if removed:
        log.info("Deleted %d expired screenshot(s)", len(removed))
    return removed


class FileCapturer:
    """Test/demo capturer that copies an existing PNG instead of grabbing the screen."""

    def __init__(self, source: Path):
        self.source = Path(source)

    def capture(self, dest: Path) -> None:
        shutil.copyfile(self.source, dest)
