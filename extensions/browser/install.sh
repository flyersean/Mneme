#!/usr/bin/env bash
# Install the Mneme Browser Extension (Tier 1: agent-browser CLI + Chrome;
# optional Tier 2: Python browser-use sub-agent worker).
#
# Usage:
#   ./install.sh                  # Tier 1 only (recommended)
#   ./install.sh --with-deps      # Also install Linux system libs for Chrome
#   ./install.sh --with-browser-use  # Also install Tier 2 Python browser-use
set -euo pipefail

WITH_DEPS=0
WITH_BROWSER_USE=0

for arg in "$@"; do
  case "$arg" in
    --with-deps) WITH_DEPS=1 ;;
    --with-browser-use) WITH_BROWSER_USE=1 ;;
    -h|--help)
      sed -n '2,8p' "$0" | sed 's/^# \?//'
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 2
      ;;
  esac
done

if ! command -v npm >/dev/null 2>&1; then
  echo "Error: npm is required to install agent-browser (install Node.js 18+ first)." >&2
  exit 1
fi

echo "==> Installing agent-browser CLI..."
npm install -g agent-browser

echo "==> Installing Chrome for Testing..."
if [ "$WITH_DEPS" -eq 1 ]; then
  agent-browser install --with-deps
else
  agent-browser install
fi

if [ "$WITH_BROWSER_USE" -eq 1 ]; then
  echo "==> Installing optional Tier 2 (browser-use + langchain-openai)..."
  python3 -m pip install --upgrade browser-use langchain-openai
fi

echo "==> Smoke test..."
SESSION="mneme-install-check-$$"
agent-browser --session "$SESSION" open https://example.com >/dev/null
agent-browser --session "$SESSION" snapshot -i | head -n 5
agent-browser --session "$SESSION" close >/dev/null

echo "✓ Mneme browser extension ready ($(agent-browser --version))."
