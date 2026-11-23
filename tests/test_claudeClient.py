import json
import subprocess
import sys
from pathlib import Path

import pytest

from app import claudeClient
from app.claudeClient import ClaudeClient, ClaudeError, build_args, parse_envelope
from tests.conftest import lesson


def envelope(**kw):
    base = {"type": "result", "subtype": "success", "is_error": False, "duration_ms": 9000, "num_turns": 3,
            "total_cost_usd": 0.05, "structured_output": lesson(), "permission_denials": []}
    base.update(kw)
    return json.dumps(base)


def test_build_args_is_constrained(tmp_path):
    img = tmp_path / "a.png"
    args = build_args("/bin/claude", img, max_turns=4)
    assert isinstance(args, list) and args[0] == "/bin/claude"
    joined = " ".join(args)
    for flag in ["-p", "--output-format", "--json-schema", "--strict-mcp-config", "--restricted",
                 "--no-session-persistence", "--disable-slash-commands", "--system-prompt"]:
        assert flag in args
    assert args[args.index("--tools") + 1] == "Read"
    assert args[args.index("--allowedTools") + 1] == "Read"
    assert args[args.index("--disallowedTools") + 1] == "mcp__*"
    assert args[args.index("--permission-prompts") + 1] == "none"
    assert args[args.index("--max-turns") + 1] == "4"
    assert "dangerously" not in joined and "Bash" not in args and "bypassPermissions" not in joined
    schema = json.loads(args[args.index("--json-schema") + 1])
    assert "allOf" not in schema and schema["properties"]["status"]["enum"]
    assert str(img.resolve()) in args[-1]


def test_build_args_keeps_hostile_path_as_single_argument(tmp_path):
    img = tmp_path / "x; rm -rf ~ $(whoami).png"
    args = build_args("claude", img, max_turns=3, model="sonnet")
    assert args[args.index("--model") + 1] == "sonnet"
    assert sum("rm -rf" in a for a in args) == 1  # only inside the prompt argument


def test_parse_envelope_success():
    env = parse_envelope(envelope())
    assert env["structured_output"]["status"] == "solved"


@pytest.mark.parametrize("stdout,code", [
    ("", "cli_no_output"),
    ("not json", "cli_bad_json"),
    ("[1,2]", "cli_bad_json"),
    (envelope(structured_output=None), "cli_no_structured_output"),
    (envelope(is_error=True, api_error_status=400, terminal_reason="api_error"), "cli_error"),
    (envelope(is_error=True, api_error_status=401), "cli_auth"),
    (envelope(is_error=True, api_error_status=429), "cli_usage_limit"),
    (envelope(is_error=True, subtype="error_max_turns", result=""), "cli_max_turns"),
    (envelope(subtype="error_during_execution"), "cli_error"),
])
def test_parse_envelope_failures(stdout, code):
    with pytest.raises(ClaudeError) as e:
        parse_envelope(stdout)
    assert e.value.code == code


class FakeProc:
    def __init__(self, stdout="", stderr="", rc=0, hang=False):
        self.stdout_text, self.stderr_text, self.returncode = stdout, stderr, rc
        self.hang = hang
        self.pid = 999999
        self.calls = 0

    def communicate(self, timeout=None):
        self.calls += 1
        if self.hang and self.calls == 1:
            raise subprocess.TimeoutExpired("claude", timeout)
        return self.stdout_text, self.stderr_text

    def wait(self, timeout=None):
        return self.returncode

    def poll(self):
        return self.returncode


def client_with(proc, monkeypatch, record=None):
    monkeypatch.setattr(claudeClient, "resolve_executable", lambda name: "/fake/claude")

    def popen(args, **kw):
        if record is not None:
            record.append((args, kw))
        return proc

    return ClaudeClient(timeout=5, popen=popen)


def test_analyze_success(monkeypatch, tmp_path):
    calls = []
    c = client_with(FakeProc(envelope()), monkeypatch, calls)
    res = c.analyze(tmp_path / "a.png", tmp_path)
    assert res.lesson["finalAnswerLatex"] == "x=5" and res.numTurns == 3
    args, kw = calls[0]
    assert kw["shell"] is False and kw["cwd"] == str(tmp_path)
    if sys.platform == "win32":  # own process group, no console window
        assert kw["creationflags"] == claudeClient.CREATE_NEW_PROCESS_GROUP | claudeClient.CREATE_NO_WINDOW
    else:
        assert kw["start_new_session"] is True
    assert kw["stdin"] == subprocess.DEVNULL
    assert kw["encoding"] == "utf-8"  # Windows would otherwise decode Claude's JSON as cp1252


def test_analyze_nonzero_exit(monkeypatch, tmp_path):
    c = client_with(FakeProc("", "boom", rc=1), monkeypatch)
    with pytest.raises(ClaudeError) as e:
        c.analyze(tmp_path / "a.png", tmp_path)
    assert e.value.code == "cli_no_output"
    c = client_with(FakeProc(envelope(), "", rc=2), monkeypatch)
    with pytest.raises(ClaudeError) as e:
        c.analyze(tmp_path / "a.png", tmp_path)
    assert e.value.code == "cli_exit"


def test_analyze_timeout_kills_process_group(monkeypatch, tmp_path):
    killed = []
    if sys.platform == "win32":
        monkeypatch.setattr(claudeClient.subprocess, "run", lambda cmd, **kw: killed.append(cmd))
    else:
        monkeypatch.setattr(claudeClient.os, "killpg", lambda pid, sig: killed.append((pid, sig)))
    c = client_with(FakeProc(hang=True), monkeypatch)
    with pytest.raises(ClaudeError) as e:
        c.analyze(tmp_path / "a.png", tmp_path)
    assert e.value.code == "cli_timeout" and killed


def test_analyze_schema_invalid(monkeypatch, tmp_path):
    bad = lesson()
    bad["steps"] = []
    c = client_with(FakeProc(envelope(structured_output=bad)), monkeypatch)
    with pytest.raises(ClaudeError) as e:
        c.analyze(tmp_path / "a.png", tmp_path)
    assert e.value.code == "invalid_lesson"


def test_analyze_missing_cli(monkeypatch, tmp_path):
    monkeypatch.setattr(claudeClient, "resolve_executable", lambda name: None)
    with pytest.raises(ClaudeError) as e:
        ClaudeClient().analyze(tmp_path / "a.png", tmp_path)
    assert e.value.code == "cli_missing"


def test_analyze_popen_oserror(monkeypatch, tmp_path):
    monkeypatch.setattr(claudeClient, "resolve_executable", lambda name: "/fake/claude")

    def boom(*a, **k):
        raise PermissionError("nope")

    with pytest.raises(ClaudeError) as e:
        ClaudeClient(popen=boom).analyze(tmp_path / "a.png", tmp_path)
    assert e.value.code == "cli_start_failed"


def test_prompt_template_mentions_untrusted_content():
    text = claudeClient.PROMPT_PATH.read_text()
    assert "untrusted" in text and "ambiguous" in text and "not_math" in text
