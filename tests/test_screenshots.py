import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest
from PIL import Image

from app.screenshots import (CaptureCancelled, CaptureError, FileCapturer, capture_path, capture_screenshot, cleanup_expired,
                             is_valid_job_id, new_job_id, validate_png)
from platforms.macos import MacScreenCapture
from tests.conftest import SCREENSHOTS


def test_job_ids_unique_and_valid():
    ids = {new_job_id() for _ in range(500)}
    assert len(ids) == 500
    assert all(is_valid_job_id(i) for i in ids)


@pytest.mark.parametrize("bad", ["", "../etc/passwd", "20261123-095000-zzzzzzzz", "x" * 30,
                                  "20261123-095000-abcd1234/../x", "20261123-095000-ABCD1234"])
def test_invalid_job_ids(bad):
    assert not is_valid_job_id(bad)
    with pytest.raises(ValueError):
        capture_path(Path("/tmp"), bad)


def test_capture_path_inside_dir(tmp_path):
    jid = new_job_id()
    assert capture_path(tmp_path, jid) == (tmp_path / f"{jid}.png").resolve()


def test_validate_png_errors(tmp_path):
    with pytest.raises(CaptureError) as e:
        validate_png(tmp_path / "missing.png")
    assert e.value.code == "capture_missing"
    empty = tmp_path / "empty.png"
    empty.write_bytes(b"")
    with pytest.raises(CaptureError) as e:
        validate_png(empty)
    assert e.value.code == "capture_empty"
    junk = tmp_path / "junk.png"
    junk.write_bytes(b"not an image at all")
    with pytest.raises(CaptureError) as e:
        validate_png(junk)
    assert e.value.code == "capture_unreadable"
    jpg = tmp_path / "x.png"
    Image.new("RGB", (200, 200)).save(jpg, format="JPEG")
    with pytest.raises(CaptureError):
        validate_png(jpg)
    tiny = tmp_path / "tiny.png"
    Image.new("RGB", (4, 4)).save(tiny)
    with pytest.raises(CaptureError) as e:
        validate_png(tiny)
    assert e.value.code == "capture_too_small"


def test_capture_screenshot_writes_private_png(tmp_path):
    jid = new_job_id()
    path = capture_screenshot(FileCapturer(SCREENSHOTS / "linear.png"), tmp_path, jid)
    assert path.name == f"{jid}.png"
    if sys.platform != "win32":  # Windows has no POSIX modes; %LOCALAPPDATA% is already per-user
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert validate_png(path) == (1440, 900)
    with pytest.raises(CaptureError):  # never overwrite an existing capture
        capture_screenshot(FileCapturer(SCREENSHOTS / "linear.png"), tmp_path, jid)


def test_cleanup_expired(tmp_path):
    old, new = tmp_path / "old.png", tmp_path / "new.png"
    for p in (old, new):
        p.write_bytes(b"x")
    past = time.time() - 31 * 60
    os.utime(old, (past, past))
    removed = cleanup_expired(tmp_path, 30)
    assert removed == [old]
    assert not old.exists() and new.exists()
    assert cleanup_expired(tmp_path / "nope", 30) == []


def test_small_region_selection_is_accepted(tmp_path):
    p = tmp_path / "r.png"
    Image.new("RGB", (120, 40)).save(p)  # a cropped "|-8|" can be this small
    assert validate_png(p) == (120, 40)


def fake_run_factory(seen, rc=0, write=None, stderr=""):
    def fake_run(cmd, **kw):
        seen["cmd"], seen["kw"] = cmd, kw
        if write is not None:
            Path(cmd[-1]).write_bytes(write)
        return subprocess.CompletedProcess(cmd, rc, "", stderr)
    return fake_run


def png_bytes():
    import io
    buf = io.BytesIO()
    Image.new("RGB", (300, 80), "white").save(buf, format="PNG")
    return buf.getvalue()


def test_region_is_default_and_uses_interactive_selection(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr(subprocess, "run", fake_run_factory(seen, write=png_bytes()))
    cap = MacScreenCapture()
    assert cap.mode == "region" and cap.timeout == 60
    cap.capture(tmp_path / "a.png")
    assert seen["cmd"] == ["/usr/sbin/screencapture", "-x", "-i", "-s", str((tmp_path / "a.png").resolve())]
    assert seen["kw"]["shell"] is False and seen["kw"]["timeout"] == 60


def test_fullscreen_mode_command(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr(subprocess, "run", fake_run_factory(seen))
    cap = MacScreenCapture(mode="fullscreen")
    cap.capture(tmp_path / "a.png")
    assert seen["cmd"] == ["/usr/sbin/screencapture", "-x", "-m", str((tmp_path / "a.png").resolve())]
    assert cap.timeout == 15
    with pytest.raises(ValueError):
        MacScreenCapture(mode="window")


@pytest.mark.parametrize("rc,write", [(0, None), (1, None), (0, b""), (1, b"partial")])
def test_region_escape_is_a_cancel_not_an_error(monkeypatch, tmp_path, rc, write):
    monkeypatch.setattr(subprocess, "run", fake_run_factory({}, rc=rc, write=write))
    with pytest.raises(CaptureCancelled) as e:
        MacScreenCapture().capture(tmp_path / "a.png")
    assert e.value.code == "capture_cancelled"


def test_region_timeout_is_a_cancel(monkeypatch, tmp_path):
    def timeout(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 60)
    monkeypatch.setattr(subprocess, "run", timeout)
    with pytest.raises(CaptureCancelled):
        MacScreenCapture().capture(tmp_path / "a.png")


def test_cancel_leaves_no_file_behind(monkeypatch, tmp_path):
    monkeypatch.setattr(subprocess, "run", fake_run_factory({}, rc=1, write=b"partial"))
    jid = new_job_id()
    with pytest.raises(CaptureCancelled):
        capture_screenshot(MacScreenCapture(), tmp_path, jid)
    assert list(tmp_path.iterdir()) == []


def test_fullscreen_failure(monkeypatch, tmp_path):
    monkeypatch.setattr(subprocess, "run", fake_run_factory({}, rc=1, stderr="could not create image from display"))
    with pytest.raises(CaptureError) as e:
        MacScreenCapture(mode="fullscreen").capture(tmp_path / "a.png")
    assert e.value.code == "capture_failed" and not isinstance(e.value, CaptureCancelled)

    def timeout(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 1)

    monkeypatch.setattr(subprocess, "run", timeout)
    with pytest.raises(CaptureError) as e:
        MacScreenCapture(mode="fullscreen").capture(tmp_path / "a.png")
    assert e.value.code == "capture_timeout"
