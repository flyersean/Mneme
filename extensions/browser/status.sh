#!/usr/bin/env bash
# Report whether the Mneme Browser Extension is installed and ready.
set -euo pipefail

# Include common nvm / local npm bin paths in case the proxy was started
# from a non-interactive shell without nvm loaded.
if ! command -v agent-browser >/dev/null 2>&1; then
  for d in "$HOME"/.nvm/versions/node/*/bin "$HOME/.local/bin" /usr/local/bin; do
    if [ -x "$d/agent-browser" ]; then
      export PATH="$d:$PATH"
      break
    fi
  done
fi

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
SKILL_FILE="$REPO_ROOT/skills/browser-use/SKILL.md"

echo "=== Mneme Browser Extension Status ==="

if command -v agent-browser >/dev/null 2>&1; then
  VER="$(agent-browser --version 2>/dev/null || echo 'unknown')"
  echo "Tier 1 (agent-browser CLI): INSTALLED ($VER) at $(command -v agent-browser)"
  TIER1_OK=1
else
  echo "Tier 1 (agent-browser CLI): NOT INSTALLED — click 'Install (Tier 1)' or run ./install.sh"
  TIER1_OK=0
fi

if [ -f "$SKILL_FILE" ]; then
  echo "Auto-inject skill (browser-use): ACTIVE ($SKILL_FILE)"
else
  echo "Auto-inject skill (browser-use): MISSING ($SKILL_FILE)"
fi

if python3 -c "import browser_use" >/dev/null 2>&1; then
  echo "Tier 2 (Python browser-use): INSTALLED"
else
  echo "Tier 2 (Python browser-use): not installed (optional)"
fi

if [ "$TIER1_OK" -eq 1 ]; then
  echo ""
  echo "Status: READY (available automatically in chat via the browser-use skill — no daemon required)."
else
  echo ""
  echo "Status: NOT READY (install agent-browser to enable browser automation)."
  exit 1
fi
