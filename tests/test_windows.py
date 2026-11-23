"""Windows platform layer: hotkey/AltGr handling, region-capture helper contract, CLI shim resolution.

Most tests fake the OS and run anywhere; the ones that touch real Windows APIs are skipped elsewhere.
"""
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image

from app import claudeClient
from app.hotkeys import Debouncer, HotkeyMatcher, feed, make_key_namer, parse_hotkey
from app.screenshots import CaptureCancelled, CaptureError, capture_screenshot, new_job_id
from platforms import windows
from platforms.windows import RC_CANCELLED, RC_ERROR, RC_OK, WIN_VK_TO_CHAR, WindowsScreenCapture

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
HELPER = Path(windows.__file__).resolve().parent / "win_region_select.py"


def matcher(spec="<ctrl>+<alt>+a", modifier_state=None):
    fired = []
    return HotkeyMatcher(parse_hotkey(spec), lambda: fired.append(1), Debouncer(0), modifier_state), fired


# ---- hotkey -----------------------------------------------------------------
def test_ctrl_alt_a_fires_with_left_alt():
    m, fired = matcher()
    feed(m, [("press", "ctrl"), ("press", "alt"), ("press", "a"), ("release", "a")])
    assert fired == [1]


def test_altgr_never_counts_as_ctrl_alt():
    """AltGr arrives as a fake Left-Ctrl plus Right-Alt. AltGr+A types "ą" on Polish keyboards."""
    m, fired = matcher()
    feed(m, [("press", "ctrl"), ("press", "altgr"), ("press", "a"), ("release", "a")])
    feed(m, [("press", "alt"), ("press", "a"), ("release", "a")])  # left Alt added while AltGr is still held
    assert fired == []
    feed(m, [("release", "altgr"), ("release", "alt"), ("release", "ctrl")])
    feed(m, [("press", "ctrl"), ("press", "alt"), ("press", "a")])
    assert fired == [1]


def test_windows_namer_reports_right_alt_as_altgr():
    from pynput.keyboard import Key, KeyCode

    win = make_key_namer(WIN_VK_TO_CHAR, distinguish_altgr=True)
    assert win(Key.alt_gr) == win(Key.alt_r) == "altgr"
    assert win(Key.alt_l) == win(Key.alt) == "alt"
    assert win(Key.ctrl_l) == win(Key.ctrl_r) == "ctrl"
    # With Ctrl+Alt held Windows reports no printable char; the virtual key still identifies "a".
    assert win(KeyCode(vk=0x41, char=None)) == "a"
    assert win(KeyCode(vk=0x4D)) == "m" and win(KeyCode(vk=0x37)) == "7"
    mac = make_key_namer({}, distinguish_altgr=False)  # the macOS behaviour is unchanged
    assert mac(Key.alt_r) == "alt"


def test_real_keyboard_state_overrides_stuck_modifiers():
    """After Ctrl+Alt+Del the hook never sees the releases; plain "a" must not then fire."""
    real = {"mods": set()}
    m, fired = matcher(modifier_state=lambda: real["mods"])
    feed(m, [("press", "ctrl"), ("press", "alt")])  # releases lost on the secure desktop
    feed(m, [("press", "a"), ("release", "a")])
    assert fired == []
    real["mods"] = {"ctrl", "alt"}
    feed(m, [("press", "a"), ("release", "a")])
    assert fired == [1]
    real["mods"] = {"ctrl", "altgr"}  # physically AltGr
    feed(m, [("press", "a"), ("release", "a")])
    assert fired == [1]


def test_label():
    assert parse_hotkey("<ctrl>+<alt>+a").label("windows") == "Ctrl+Alt+A"


@windows_only
def test_modifier_state_reads_keyboard():
    assert windows.modifier_state() <= {"ctrl", "alt", "altgr", "shift", "cmd"}


# ---- region capture ---------------------------------------------------------
class FakePopen:
    def __init__(self, rc=RC_OK, write=None, stderr="", hang=False):
        self.rc, self.write, self.stderr, self.hang = rc, write, stderr, hang
        self.cmd = self.kw = None
        self.killed = False

    def __call__(self, cmd, **kw):
        self.cmd, self.kw = cmd, kw
        self.returncode = None
        return self

    def communicate(self, timeout=None):
        if self.hang and not self.killed:
            raise subprocess.TimeoutExpired(self.cmd, timeout)
        if self.write is not None:
            Path(self.cmd[self.cmd.index("--out") + 1]).write_bytes(self.write)
        self.returncode = self.rc
        return "", self.stderr

    def poll(self):
        return self.returncode

    def kill(self):
        self.killed = True


def png_bytes():
    import io
    buf = io.BytesIO()
    Image.new("RGB", (300, 80), "white").save(buf, format="PNG")
    return buf.getvalue()


def test_region_command(monkeypatch, tmp_path):
    fake = FakePopen(write=png_bytes())
    monkeypatch.setattr(subprocess, "Popen", fake)
    cap = WindowsScreenCapture()
    assert cap.mode == "region" and cap.timeout == 60
    cap.capture(tmp_path / "a.png")
    assert fake.cmd[:3] == [sys.executable, "-I", str(HELPER)]
    assert fake.cmd[3:9] == ["--mode", "region", "--out", str((tmp_path / "a.png").resolve()), "--timeout", "60"]
    assert fake.kw["shell"] is False and fake.kw["creationflags"] == windows.CREATE_NO_WINDOW


@pytest.mark.parametrize("rc,write", [(RC_CANCELLED, None), (RC_OK, None), (RC_OK, b""), (RC_CANCELLED, b"x")])
def test_escape_or_click_is_a_cancel(monkeypatch, tmp_path, rc, write):
    monkeypatch.setattr(subprocess, "Popen", FakePopen(rc=rc, write=write))
    with pytest.raises(CaptureCancelled):
        WindowsScreenCapture().capture(tmp_path / "a.png")
    assert not (tmp_path / "a.png").exists()


def test_helper_crash_is_an_error_not_a_cancel(monkeypatch, tmp_path):
    monkeypatch.setattr(subprocess, "Popen", FakePopen(rc=RC_ERROR, stderr="TclError: no display"))
    with pytest.raises(CaptureError) as e:
        WindowsScreenCapture().capture(tmp_path / "a.png")
    assert e.value.code == "capture_failed" and not isinstance(e.value, CaptureCancelled)


def test_timeouts(monkeypatch, tmp_path):
    fake = FakePopen(hang=True)
    monkeypatch.setattr(subprocess, "Popen", fake)
    with pytest.raises(CaptureCancelled):
        WindowsScreenCapture().capture(tmp_path / "a.png")
    assert fake.killed
    monkeypatch.setattr(subprocess, "Popen", FakePopen(hang=True))
    with pytest.raises(CaptureError) as e:
        WindowsScreenCapture(mode="fullscreen").capture(tmp_path / "b.png")
    assert e.value.code == "capture_timeout"


def test_cancel_through_job_pipeline_leaves_nothing(monkeypatch, tmp_path):
    monkeypatch.setattr(subprocess, "Popen", FakePopen(rc=RC_CANCELLED, write=b"partial"))
    with pytest.raises(CaptureCancelled):
        capture_screenshot(WindowsScreenCapture(), tmp_path, new_job_id())
    assert list(tmp_path.iterdir()) == []


def test_shutdown_closes_the_overlay():
    cap = WindowsScreenCapture()
    proc = FakePopen()
    proc.returncode = None
    cap._proc = proc
    cap.cancel()
    assert proc.killed


def test_helper_bad_arguments_are_an_error_not_a_cancel():
    rc = subprocess.run([sys.executable, "-I", str(HELPER), "--mode", "window", "--out", "x.png"],
                        capture_output=True).returncode
    assert rc == RC_ERROR


@windows_only
@pytest.mark.real
def test_real_fullscreen_helper(tmp_path):
    """Real GDI capture of the primary display through the helper. File deleted, contents not inspected."""
    path = capture_screenshot(WindowsScreenCapture(mode="fullscreen"), tmp_path, new_job_id())
    with Image.open(path) as img:
        size = img.size
    path.unlink()
    assert size[0] >= 640 and size[1] >= 400


# ---- Claude CLI on Windows --------------------------------------------------
NPM_SHIM = r"""@ECHO off
GOTO start
:find_dp0
SET dp0=%~dp0
EXIT /b
:start
SETLOCAL
CALL :find_dp0

IF EXIST "%dp0%\node.exe" (
  SET "_prog=%dp0%\node.exe"
) ELSE (
  SET "_prog=node"
  SET PATHEXT=%PATHEXT:;.JS;=;%
)

endLocal & goto #_undefined_# 2>NUL || title %COMSPEC% & "%_prog%"  "%dp0%\node_modules\@anthropic-ai\claude-code\cli.js" %*
"""


def test_npm_cmd_shim_runs_node_directly(tmp_path):
    """cmd.exe would mangle the multi-line system prompt, so the .cmd is bypassed."""
    cli = tmp_path / "node_modules" / "@anthropic-ai" / "claude-code" / "cli.js"
    cli.parent.mkdir(parents=True)
    cli.write_text("// cli")
    (tmp_path / "node.exe").write_bytes(b"")
    shim = tmp_path / "claude.cmd"
    shim.write_text(NPM_SHIM)
    assert claudeClient.resolve_cmd_shim(shim) == [str(tmp_path / "node.exe"), str(cli.resolve())]


def test_cmd_shim_pointing_at_exe(tmp_path):
    exe = tmp_path / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"")
    shim = tmp_path / "claude.cmd"
    shim.write_text('@"%~dp0\\node_modules\\@anthropic-ai\\claude-code\\bin\\claude.exe" %*\r\n')
    assert claudeClient.resolve_cmd_shim(shim) == [str(exe.resolve())]


def test_unknown_shim_is_refused(tmp_path):
    shim = tmp_path / "claude.cmd"
    shim.write_text("@echo off\r\nsomething else %*\r\n")
    assert claudeClient.resolve_cmd_shim(shim) is None


@windows_only
def test_resolve_command_prefers_shim_target(monkeypatch, tmp_path):
    cli = tmp_path / "node_modules" / "@anthropic-ai" / "claude-code" / "cli.js"
    cli.parent.mkdir(parents=True)
    cli.write_text("// cli")
    (tmp_path / "node.exe").write_bytes(b"")
    (tmp_path / "claude.cmd").write_text(NPM_SHIM)
    (tmp_path / "claude").write_text("#!/bin/sh\n")  # npm's POSIX script, not runnable on Windows
    monkeypatch.setenv("PATH", str(tmp_path))
    assert claudeClient.resolve_executable("claude").lower().endswith("claude.cmd")
    assert claudeClient.resolve_command("claude") == [str(tmp_path / "node.exe"), str(cli.resolve())]


def test_build_args_accepts_argv_prefix(tmp_path):
    args = claudeClient.build_args(["node.exe", "cli.js"], tmp_path / "a.png", max_turns=4)
    assert args[:3] == ["node.exe", "cli.js", "-p"]
