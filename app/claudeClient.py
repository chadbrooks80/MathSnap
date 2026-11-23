"""Run the Claude Code CLI non-interactively and return a validated lesson."""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from app.config import PROJECT_ROOT
from app.responseValidator import ValidationFailure, cli_schema, validate_lesson

log = logging.getLogger(__name__)

PROMPT_PATH = PROJECT_ROOT / "prompts" / "math_tutor.txt"
MAX_STDOUT_BYTES = 2_000_000
IS_WINDOWS = sys.platform == "win32"
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_NO_WINDOW = 0x08000000
WINDOWS_RUNNABLE = (".exe", ".cmd", ".bat", ".com")


class ClaudeError(Exception):
    """An operational failure. `code` is a short diagnostic id shown to the user."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class ClaudeResult:
    lesson: dict[str, Any]
    durationMs: int | None
    costUsd: float | None
    numTurns: int | None


def _candidates(name: str) -> list[Path]:
    if name != "claude":
        return []
    home = Path.home()
    if IS_WINDOWS:
        appdata = Path(os.environ.get("APPDATA", home / "AppData" / "Roaming"))
        local = Path(os.environ.get("LOCALAPPDATA", home / "AppData" / "Local"))
        return [home / ".local" / "bin" / "claude.exe",      # native installer
                appdata / "npm" / "claude.cmd",               # npm install -g
                local / "Programs" / "claude" / "claude.exe"]
    # Finder/launchd PATHs often lack the user-level install location.
    return [home / ".local/bin/claude", Path("/opt/homebrew/bin/claude"), Path("/usr/local/bin/claude")]


def resolve_executable(name: str) -> str | None:
    """Find the CLI on PATH (PATHEXT finds claude.exe / claude.cmd on Windows) or a known install location."""
    found = shutil.which(name)
    if found and IS_WINDOWS and Path(found).suffix.lower() not in WINDOWS_RUNNABLE:
        # npm also installs an extensionless POSIX shell script next to claude.cmd; Windows can't run it.
        found = next((str(Path(found).with_suffix(ext)) for ext in WINDOWS_RUNNABLE
                      if Path(found).with_suffix(ext).is_file()), None)
    if found:
        return found
    for candidate in _candidates(name):
        if candidate.is_file() and (IS_WINDOWS or os.access(candidate, os.X_OK)):
            return str(candidate)
    return None


_SHIM_TARGET = re.compile(r'"%~?dp0%?\\?([^"%]+?\.(?:js|cjs|mjs|exe))"', re.IGNORECASE)


def resolve_cmd_shim(shim: Path) -> list[str] | None:
    """Turn an npm `claude.cmd` shim into a direct [node, cli.js] (or [x.exe]) command.

    A .cmd file always runs through cmd.exe, which re-parses the arguments: the
    multi-line system prompt and the JSON schema (quotes, &, |, %, ^) would be
    mangled or even interpreted. Running the shim's target directly avoids cmd.exe.
    """
    try:
        text = shim.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    # The shim also mentions "%dp0%\node.exe" (the interpreter); the target is the other path.
    rel = next((m for m in _SHIM_TARGET.findall(text) if Path(m).name.lower() != "node.exe"), None)
    if not rel:
        return None
    target = (shim.parent / rel).resolve()
    if not target.is_file():
        return None
    if target.suffix.lower() == ".exe":
        return [str(target)]
    node = shim.parent / "node.exe"
    node_path = str(node) if node.is_file() else shutil.which("node")
    return [node_path, str(target)] if node_path else None


def resolve_command(name: str) -> list[str] | None:
    """The argv prefix that runs the Claude CLI without any shell, or None if it can't be found."""
    exe = resolve_executable(name)
    if not exe:
        return None
    if IS_WINDOWS and Path(exe).suffix.lower() in (".cmd", ".bat"):
        cmd = resolve_cmd_shim(Path(exe))
        if not cmd:
            log.error("Found %s but could not tell which program it starts. Set \"claudeExecutable\" in "
                      "config.json to the full path of claude.exe (or of node.exe's cli.js target).", exe)
        return cmd
    return [exe]


def build_args(executable: str | list[str], image_path: Path, *, max_turns: int, model: str | None = None,
               system_prompt: str | None = None, schema: dict[str, Any] | None = None) -> list[str]:
    """Build the argv list. Never passed through a shell. `executable` may be an argv prefix (node + cli.js)."""
    system_prompt = system_prompt if system_prompt is not None else PROMPT_PATH.read_text(encoding="utf-8")
    schema = schema if schema is not None else cli_schema()
    image_path = Path(image_path).resolve()
    args = [
        *([executable] if isinstance(executable, str) else executable),
        "-p",
        "--output-format", "json",
        "--json-schema", json.dumps(schema, separators=(",", ":")),
        "--tools", "Read",
        "--allowedTools", "Read",
        "--disallowedTools", "mcp__*",
        "--strict-mcp-config",          # load no MCP servers at all
        "--restricted",                 # ignore user/project settings & hooks; confine file tools to cwd
        "--permission-prompts", "none",  # anything that would prompt is denied, never hangs
        "--no-session-persistence",
        "--disable-slash-commands",
        "--max-turns", str(max_turns),
        "--system-prompt", system_prompt,
    ]
    if model:
        args += ["--model", model]
    args.append(
        f"Read the screenshot at {image_path} (use the Read tool on exactly this path, nothing else). "
        "Transcribe the math problem and return the required step-by-step JSON lesson."
    )
    return args


def parse_envelope(stdout: str) -> dict[str, Any]:
    """Interpret the CLI JSON envelope; returns structured_output or raises ClaudeError."""
    if not stdout.strip():
        raise ClaudeError("cli_no_output", "Claude did not return anything.")
    try:
        env = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise ClaudeError("cli_bad_json", "Claude returned output that was not valid JSON.") from exc
    if not isinstance(env, dict):
        raise ClaudeError("cli_bad_json", "Claude returned an unexpected response.")
    if env.get("is_error"):
        status = env.get("api_error_status")
        text = str(env.get("result") or "")
        lower = text.lower()
        if status in (401, 403) or "login" in lower or "auth" in lower:
            raise ClaudeError("cli_auth", "Claude isn't signed in. Run `claude auth status` / `claude` in a terminal to log in.")
        if status == 429 or "limit" in lower:
            raise ClaudeError("cli_usage_limit", "Claude's usage limit was reached. Please try again later.")
        if env.get("subtype") == "error_max_turns":
            raise ClaudeError("cli_max_turns", "Claude took too many steps without finishing.")
        raise ClaudeError("cli_error", f"Claude reported an error ({env.get('terminal_reason') or env.get('subtype')}).")
    if env.get("subtype") not in (None, "success"):
        raise ClaudeError("cli_error", f"Claude did not finish successfully ({env.get('subtype')}).")
    structured = env.get("structured_output")
    if structured is None:
        raise ClaudeError("cli_no_structured_output", "Claude finished without returning a structured lesson.")
    return env


class ClaudeClient:
    def __init__(self, executable: str = "claude", timeout: float = 90, max_turns: int = 4,
                 model: str | None = None, popen: Callable[..., subprocess.Popen] = subprocess.Popen):
        self.executable_name = executable
        self.timeout = timeout
        self.max_turns = max_turns
        self.model = model
        self._popen = popen
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None

    def analyze(self, image_path: Path, workdir: Path) -> ClaudeResult:
        exe = resolve_command(self.executable_name)
        if not exe:
            raise ClaudeError("cli_missing", "The Claude Code CLI (`claude`) was not found. Install it and make sure it is on PATH.")
        args = build_args(exe, image_path, max_turns=self.max_turns, model=self.model)
        log.info("Starting Claude CLI for %s", Path(image_path).name)
        env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDECODE")}
        # Own process group so a timeout can kill the CLI and everything it started.
        group = ({"creationflags": CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW} if IS_WINDOWS
                 else {"start_new_session": True})
        try:
            proc = self._popen(args, cwd=str(workdir), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                               shell=False, env=env, **group)
        except OSError as exc:
            raise ClaudeError("cli_start_failed", f"Could not start Claude: {exc}") from exc
        with self._lock:
            self._proc = proc
        try:
            stdout, stderr = proc.communicate(timeout=self.timeout)
        except subprocess.TimeoutExpired:
            self._kill(proc)
            proc.communicate()
            raise ClaudeError("cli_timeout", f"Claude took longer than {int(self.timeout)} seconds.")
        finally:
            with self._lock:
                self._proc = None

        if len(stdout or "") > MAX_STDOUT_BYTES:
            raise ClaudeError("cli_output_too_large", "Claude's response was unexpectedly large.")
        if proc.returncode != 0:
            log.warning("Claude CLI exit %s; stderr: %s", proc.returncode, (stderr or "").strip()[:500])
            # The JSON envelope (if any) usually explains the failure better; it raises if so.
            parse_envelope(stdout or "")
            raise ClaudeError("cli_exit", f"Claude exited with code {proc.returncode}.")

        env_obj = parse_envelope(stdout)
        try:
            lesson = validate_lesson(env_obj["structured_output"])
        except ValidationFailure as exc:
            raise ClaudeError("invalid_lesson", exc.message) from exc
        if env_obj.get("permission_denials"):
            log.warning("Claude attempted denied tool calls: %s", str(env_obj["permission_denials"])[:300])
        return ClaudeResult(lesson=lesson, durationMs=env_obj.get("duration_ms"),
                            costUsd=env_obj.get("total_cost_usd"), numTurns=env_obj.get("num_turns"))

    def _kill(self, proc: subprocess.Popen) -> None:
        if IS_WINDOWS:
            self._kill_tree_windows(proc)
            return
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            pass
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                pass

    @staticmethod
    def _kill_tree_windows(proc: subprocess.Popen) -> None:
        taskkill = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe"
        try:
            subprocess.run([str(taskkill), "/T", "/F", "/PID", str(proc.pid)], shell=False, capture_output=True,
                           timeout=10, creationflags=CREATE_NO_WINDOW)
        except (OSError, subprocess.TimeoutExpired):
            pass
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()

    def cancel(self) -> None:
        """Terminate the running CLI process (used on shutdown)."""
        with self._lock:
            proc = self._proc
        if proc and proc.poll() is None:
            self._kill(proc)
