#!/usr/bin/env bash
# Install the Mneme Browser Extension (Tier 1: agent-browser CLI + Chrome;
# optional Tier 2: Python browser-use sub-agent worker).
#
# Usage:
#   ./install.sh                     # Tier 1 only (recommended)
#   ./install.sh --with-deps         # Also install Linux system libs for Chrome
#   ./install.sh --with-browser-use  # Also install Tier 2 Python browser-use
#
# Every prerequisite is checked BEFORE any work starts, and every failure
# prints a copy-pasteable fix. The shared helpers live in scripts/lib/deps.sh
# so other extensions get the same behaviour instead of re-inventing it.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
# shellcheck source=../../scripts/lib/deps.sh
. "$REPO_ROOT/scripts/lib/deps.sh"

WITH_DEPS=0
WITH_BROWSER_USE=0

for arg in "$@"; do
  case "$arg" in
    --with-deps) WITH_DEPS=1 ;;
    --with-browser-use) WITH_BROWSER_USE=1 ;;
    -h|--help)
      sed -n '2,9p' "$0" | sed 's/^# \?//'
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 2
      ;;
  esac
done

# ── Pre-flight: fail fast, with the fix, before touching anything ───────────
echo "== Pre-flight =="
mneme_require node npm || exit 1

NODE_MAJOR="$(node -p 'process.versions.node.split(".")[0]' 2>/dev/null || echo 0)"
if [ "${NODE_MAJOR:-0}" -lt 18 ] 2>/dev/null; then
  mneme_fail "Node.js $(node --version 2>/dev/null || echo 'not found') is older than 18; agent-browser needs 18+."
  printf '        Upgrade Node.js, then re-run this action.\n' >&2
  exit 1
fi
mneme_ok "node $(node --version) / npm $(npm --version)"

if [ "$WITH_DEPS" -eq 1 ]; then
  mneme_require apt-get || exit 1
fi

# ── [1/4] agent-browser CLI ────────────────────────────────────────────────
echo "[1/4] Installing agent-browser CLI (npm -g)..."
NPM_PREFIX="$(npm config get prefix 2>/dev/null || true)"
if [ -n "$NPM_PREFIX" ] && [ ! -w "$NPM_PREFIX" ] && [ ! -w "$NPM_PREFIX/lib" ]; then
  # Global prefix is root-owned: needs sudo. mneme_sudo fails cleanly instead of
  # hanging when no password is available.
  if ! mneme_sudo npm install -g agent-browser; then
    mneme_fail "Could not install agent-browser globally (npm prefix $NPM_PREFIX is not writable)."
    printf '        Either re-run with the sudo password prompt, or set a user prefix:\n' >&2
    printf '          npm config set prefix ~/.local && npm install -g agent-browser\n' >&2
    exit 1
  fi
else
  npm install -g agent-browser
fi
mneme_augment_path
mneme_have agent-browser || {
  mneme_fail "agent-browser installed but is not on PATH."
  printf '        Add npm'"'"'s global bin dir to PATH, then re-run:\n' >&2
  printf '          export PATH="%s/bin:$PATH"\n' "$NPM_PREFIX" >&2
  exit 1
}
mneme_ok "agent-browser $(agent-browser --version 2>/dev/null || echo installed)"

# ── [2/4] Chrome for Testing ───────────────────────────────────────────────
echo "[2/4] Installing Chrome for Testing (this downloads ~150MB)..."
if [ "$WITH_DEPS" -eq 1 ]; then
  # `agent-browser install --with-deps` shells out to apt for the shared
  # libraries Chromium needs. Under the proxy there is no TTY, so it must go
  # through mneme_sudo (which uses SUDO_ASKPASS when the UI supplied a password).
  if ! agent-browser install --with-deps; then
    mneme_warn "agent-browser install --with-deps failed; retrying the system libs directly..."
    mneme_apt_install \
      libnss3 libnspr4 libatk1.0-0 libatk-bridge2.0-0 libcups2 libdrm2 \
      libxkbcommon0 libxcomposite1 libxdamage1 libxfixes3 libxrandr2 \
      libgbm1 libasound2 libpango-1.0-0 libcairo2 || {
        mneme_fail "Could not install Chromium's Linux shared libraries."
        printf '        On a headless host, run this once as root and retry:\n' >&2
        printf '          sudo apt-get update && sudo apt-get install -y libnss3 libgbm1 libasound2\n' >&2
        exit 1
      }
    agent-browser install
  fi
else
  agent-browser install
fi
mneme_ok "Chrome ready"

# ── [3/4] optional Tier 2 ──────────────────────────────────────────────────
if [ "$WITH_BROWSER_USE" -eq 1 ]; then
  echo "[3/4] Installing optional Tier 2 (browser-use + langchain-openai)..."
  # mneme_pip_install handles the pip-less-venv (uv) case, PEP 668, and verifies
  # the import instead of trusting pip's exit code.
  MNEME_REPO_ROOT="$REPO_ROOT" MNEME_VERIFY_IMPORT=browser_use \
    mneme_pip_install browser-use langchain-openai || exit 1
else
  echo "[3/4] Skipping Tier 2 (pass --with-browser-use to install it)"
fi

# ── [4/4] smoke test ───────────────────────────────────────────────────────
echo "[4/4] Smoke test (launching headless Chromium)..."
SESSION="mneme-install-check-$$"
if ! agent-browser --session "$SESSION" open https://example.com >/dev/null 2>&1; then
  agent-browser --session "$SESSION" close >/dev/null 2>&1 || true
  mneme_fail "Chromium could not launch."
  printf '        On Linux this is almost always missing shared libraries:\n' >&2
  printf '          sudo apt-get install -y libnss3 libgbm1 libasound2 libxkbcommon0\n' >&2
  printf '        Or re-run this action as "Install + Linux Deps".\n' >&2
  exit 1
fi
agent-browser --session "$SESSION" snapshot -i 2>/dev/null | head -n 5 || true
agent-browser --session "$SESSION" close >/dev/null 2>&1 || true

echo
mneme_ok "Mneme browser extension ready ($(agent-browser --version 2>/dev/null || echo 'agent-browser installed'))."
echo '      Browser automation is available in chat now (browser-use skill auto-injects).'
