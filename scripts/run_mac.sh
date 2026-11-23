#!/bin/zsh
# Production: http://127.0.0.1:54827  (open it yourself; MathSnap never opens a browser)
set -euo pipefail
cd "$(dirname "$0")/.."
exec .venv/bin/python main.py "$@"
