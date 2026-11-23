#!/bin/zsh
# One-time setup: Python 3.12 venv + dependencies. Safe to re-run.
set -euo pipefail
cd "$(dirname "$0")/.."

UV="$(command -v uv || true)"
if [[ -z "$UV" ]]; then
  if [[ -x "$HOME/Library/Python/3.9/bin/uv" ]]; then
    UV="$HOME/Library/Python/3.9/bin/uv"
  else
    echo "Installing uv (Python installer) into your user account…"
    /usr/bin/python3 -m pip install --user --quiet uv
    UV="$(/usr/bin/python3 -c 'import site,os;print(os.path.join(site.USER_BASE,"bin","uv"))')"
  fi
fi

"$UV" python install 3.12
[[ -d .venv ]] || "$UV" venv --python 3.12 .venv
"$UV" pip install --python .venv/bin/python -r requirements.txt
echo
echo "Checking Claude Code CLI…"
if command -v claude >/dev/null || [[ -x "$HOME/.local/bin/claude" ]]; then
  CLAUDE="$(command -v claude || echo "$HOME/.local/bin/claude")"
  "$CLAUDE" --version
  "$CLAUDE" auth status | grep -E '"loggedIn"' || true
else
  echo "Claude Code CLI not found. Install it from https://code.claude.com and run 'claude' once to sign in."
fi
echo
echo "Setup done. Start MathSnap with:  scripts/run_mac.sh   (or scripts/run_mac_dev.sh for development)"
