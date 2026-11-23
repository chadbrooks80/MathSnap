#!/bin/zsh
# Development: http://localhost:3000  (open it yourself; MathSnap never opens a browser)
set -euo pipefail
cd "$(dirname "$0")/.."
exec .venv/bin/python main.py --dev "$@"
