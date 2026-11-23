# MathSnap

A small, keyboard-driven math tutor for macOS. Press **⌘⌥A** (Command + Option + A), drag a box
around one math problem, and a step-by-step explanation appears in the MathSnap browser tab you
already have open.

- The app **never opens, focuses, or navigates a browser tab**. You open the page yourself, once.
- Screenshots go to the locally installed **Claude Code CLI**. Claude returns validated JSON, and
  the page renders it with MathJax.
- Everything runs on `127.0.0.1`. There are no accounts, no database, and no cloud backend of its own.

| Mode        | Start with                 | Open this URL yourself    |
|-------------|----------------------------|---------------------------|
| Development | `scripts/run_mac_dev.sh`   | http://localhost:3000     |
| Production  | `scripts/run_mac.sh`       | http://127.0.0.1:54827    |

---

## 1. First-time setup (per Mac)

You need macOS, the Claude Code CLI signed in to an account, and internet access (for Claude and for
the MathJax math fonts).

```bash
cd /path/to/MathSnap
scripts/setup_mac.sh          # installs Python 3.12 (via uv) into .venv and the dependencies
```

The script does the equivalent of the following, if you'd rather do it by hand:

```bash
python3 -m pip install --user uv              # macOS ships Python 3.9; uv fetches 3.12
~/Library/Python/3.9/bin/uv python install 3.12
~/Library/Python/3.9/bin/uv venv --python 3.12 .venv
~/Library/Python/3.9/bin/uv pip install --python .venv/bin/python -r requirements.txt
```

### Is the Claude CLI signed in?

```bash
claude --version
claude auth status        # look for "loggedIn": true
```

If it isn't signed in, run `claude` in Terminal and log in. Sign-in is **per Mac**: being signed in
on the development Mac does not sign in the daughter's laptop. Each analysis uses the signed-in
account's Claude usage. A typical problem takes about 7–11 seconds.

`/health` also reports what MathSnap detected at startup: `curl http://localhost:3000/health`.

## 2. Daily use

1. Start MathSnap in Terminal: `scripts/run_mac.sh` (or `scripts/run_mac_dev.sh` while developing).
2. **Open the URL yourself** in Chrome or Safari and leave that tab open. It can sit in the
   background.
3. Go to the math problem (website, PDF, app) and press **⌘⌥A**. Let go of the keys. The pointer
   turns into a crosshair: **drag a box around just the one problem** you want explained.
   - Press **Esc** to cancel. MathSnap quietly goes back to *Ready*: no error, and nothing is sent
     to Claude. It does the same if no box is drawn within 60 seconds.
   - While the crosshair is showing, pressing ⌘⌥A again is ignored.
4. The MathSnap tab updates by itself: *Drag around the problem → Analyzing → lesson*. While a new problem is
   being analyzed, the previous lesson stays on screen. When the tab is in the background, its
   title changes to "MathSnap · New lesson".

If no MathSnap tab is connected, pressing ⌘⌥A **does nothing except show a notification** asking you
to open the URL. Nothing is captured and Claude is not called. If you close the tab, the last lesson
is still there when you reopen the URL.

**Keep Terminal running.** The browser tab is only a display. The Terminal process does the
capturing and talks to Claude.

**To quit**, press `Ctrl+C` in the Terminal window. This stops the keyboard listener, any running
Claude process, and the web server.

## 3. macOS permissions

macOS grants these permissions to the **app that launches MathSnap**, which is your terminal
(Terminal, iTerm, VS Code…), not to Python itself.

| Needed for     | System Settings → Privacy & Security → |
|----------------|----------------------------------------|
| Screenshots    | **Screen & System Audio Recording** → enable your terminal app |
| ⌘⌥A detection  | **Accessibility** and **Input Monitoring** → enable your terminal app |

After changing a permission, **quit the terminal app completely (⌘Q) and reopen it**, then start
MathSnap again. To re-grant a permission, remove the terminal from the list with "–" and add it again.

Symptoms of missing permissions:

- The startup log says *"macOS has not granted keyboard monitoring"*, or ⌘⌥A does nothing at all
  → Accessibility / Input Monitoring.
- No crosshair appears, a selection always comes back as "cancelled", the page shows *"The
  screenshot failed…"*, or Claude says the picture shows only a desktop background → Screen
  Recording. When the permission is missing, macOS sometimes captures the
  wallpaper instead of returning an error.

## 4. Capture mode

`config.json` → `"captureMode"`:

| Value | What ⌘⌥A does | Command |
|---|---|---|
| `"region"` (default) | Crosshair; you drag around one problem; Esc cancels; 60 s limit | `screencapture -x -i -s <file>` |
| `"fullscreen"` | Instantly captures the whole main display, no selection | `screencapture -x -m <file>` |

Region mode works better on worksheets with several problems, and sends Claude only what you select.
Use `"fullscreen"` as the fallback if region selection misbehaves.

## 5. Changing the shortcut or port

Edit `config.json` and restart MathSnap:

```json
"hotkeyMac": "<cmd>+<alt>+a"
```

Modifiers are `<cmd>`, `<alt>` (Option), `<ctrl>`, and `<shift>`, and the main key is a single
letter or digit. Example: `"<ctrl>+<alt>+m"`. MathSnap matches the physical key, so Option
combinations still work even though Option+A types "å".

A busy port is never swapped for a random one. MathSnap stops and tells you which program to stop,
because you have to know the URL to open. To use another port anyway:
`scripts/run_mac.sh --port 50555`, then open `http://127.0.0.1:50555`.

Other settings: `claudeTimeoutSeconds` (90), `claudeMaxTurns` (4), `claudeModel` (null = the CLI's
default), `retainScreenshotMinutes` (30), and `enableNotifications`. There is deliberately **no
setting that opens a browser**; config keys like `openBrowser` are rejected.

## 6. Where data goes

| What | Where | Lifetime |
|---|---|---|
| Screenshots | `~/Library/Application Support/MathSnap/captures/` (folder `0700`, files `0600`) | Deleted after `retainScreenshotMinutes` (30 min), checked every minute and at startup |
| Last lesson | `~/Library/Application Support/MathSnap/last_lesson.json` | Replaced by each new lesson, so it survives a restart |
| Logs | `~/Library/Application Support/MathSnap/logs/mathsnap.log` | Rotated at 1 MB × 3; no screenshots, lesson text, or credentials |

Nothing is stored in the project folder.

**Privacy:** in region mode, only the box you drag is captured and sent to Claude. In fullscreen
mode, ⌘⌥A captures *everything* on the main display, including open emails, names, and
notifications. Nothing is captured until the shortcut is pressed, and
there is no background recording.

## 7. How Claude is called

Each screenshot starts one non-interactive CLI process (see `app/claudeClient.py`):

```text
claude -p --output-format json --json-schema <schema>
       --tools Read --allowedTools Read --disallowedTools "mcp__*"
       --strict-mcp-config --restricted --permission-prompts none
       --no-session-persistence --disable-slash-commands --max-turns 4
       --system-prompt <prompts/math_tutor.txt>  "Read the screenshot at <path>…"
```

- Argument list only (no shell); the working directory is the private captures folder.
- Read is the only tool. `--restricted` ignores user/project settings and hooks and confines
  file access to that folder. MCP servers are not loaded. Nothing can stop at a permission prompt.
- `--dangerously-skip-permissions` and `--bare` are **not** used. `--bare` would require an API key
  instead of the normal subscription sign-in.
- The result's `structured_output` is validated against `schemas/math_solution.schema.json` in
  Python, including rules the CLI can't enforce (the API rejects `if/then` schemas). Only a valid
  `solved` result is shown as a lesson. `ambiguous` / `unreadable` / `not_math` show a friendly
  notice without an answer, and CLI failures show an error with a short diagnostic code. Neither
  replaces the last good lesson.

## 8. Tests

```bash
.venv/bin/python -m pytest                 # unit + mocked integration + SSE over real sockets (~15 s)

~/Library/Python/3.9/bin/uv pip install --python .venv/bin/python -r requirements-dev.txt
.venv/bin/python -m playwright install chromium
.venv/bin/python -m pytest -m e2e          # headless-browser tests of the page (~35 s, needs internet for MathJax)

.venv/bin/python -m pytest -m real         # REAL Claude CLI on fixture screenshots + real full-screen screencapture (~1 min, uses Claude usage)
```

The fixture screenshots in `tests/fixtures/screenshots/` are generated by
`tests/fixtures/make_fixtures.py`. Expected answers are in `tests/fixtures/expected_answers.json`.

None of these can press ⌘⌥A on a real keyboard, drag a real selection, or confirm which app was in
front. The region-capture tests fake `screencapture`'s result (a file, no file, a non-zero exit, a timeout). The manual checklist
in `TEST_REPORT.md` covers that.

## 9. Project layout

```text
main.py                 entrypoint: config, port binding, one hotkey listener, uvicorn
app/config.py           config.json loading and validation
app/server.py           FastAPI routes, SSE, security headers, retention cleanup
app/jobManager.py       one active job, state machine, last lesson
app/events.py           SSE fan-out and connected-page tracking (readiness guard)
app/hotkeys.py          shortcut parsing, exact-modifier matching, debounce, pynput listener
app/screenshots.py      capture abstraction, safe paths, PNG validation, retention
app/claudeClient.py     constrained CLI subprocess, timeout, envelope parsing
app/responseValidator.py JSON-schema validation of lessons
app/notifications.py    macOS notification banners (never open a browser)
platforms/macos.py      screencapture, key-code table, notifications
platforms/windows.py    placeholder; Windows is deferred until the Mac version passes
templates/, static/     the single persistent page (vanilla JS + MathJax 4.1.0)
```

Windows support, packaging (`.app`), hints, similar-problem generation, and lesson history are
intentionally **not** built yet.
