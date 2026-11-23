"""Run the Claude Code CLI non-interactively and return a validated lesson."""
from __future__ import annotations

import json
import logging
import os
import shutil
import signal
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from app.config import PROJECT_ROOT
from app.responseValidator import ValidationFailure, cli_schema, validate_lesson

log = logging.getLogger(__name__)

PROMPT_PATH = PROJECT_ROOT / "prompts" / "math_tutor.txt"
MAX_STDOUT_BYTES = 2_000_000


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


def resolve_executable(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    # Finder/launchd PATHs often lack the user-level install location.
    for candidate in (Path.home() / ".local/bin/claude", Path("/opt/homebrew/bin/claude"), Path("/usr/local/bin/claude")):
        if name == "claude" and candidate.exists() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def build_args(executable: str, image_path: Path, *, max_turns: int, model: str | None = None,
               system_prompt: str | None = None, schema: dict[str, Any] | None = None) -> list[str]:
    """Build the argv list. Never passed through a shell."""
    system_prompt = system_prompt if system_prompt is not None else PROMPT_PATH.read_text(encoding="utf-8")
    schema = schema if schema is not None else cli_schema()
    image_path = Path(image_path).resolve()
    args = [
        executable,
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
        exe = resolve_executable(self.executable_name)
        if not exe:
            raise ClaudeError("cli_missing", "The Claude Code CLI (`claude`) was not found. Install it and make sure it is on PATH.")
        args = build_args(exe, image_path, max_turns=self.max_turns, model=self.model)
        log.info("Starting Claude CLI for %s", Path(image_path).name)
        env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDECODE")}
        try:
            proc = self._popen(args, cwd=str(workdir), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True, shell=False, start_new_session=True, env=env)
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

    def cancel(self) -> None:
        """Terminate the running CLI process (used on shutdown)."""
        with self._lock:
            proc = self._proc
        if proc and proc.poll() is None:
            self._kill(proc)
