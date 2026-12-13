#!/usr/bin/env bash
# ============================================================================
#  Mneme shared dependency helpers — sourced by extension installers
# ============================================================================
#  WHY THIS EXISTS
#  Extension installers kept rediscovering the same host facts the hard way:
#  "npm: not found", "No module named pip", "externally-managed-environment",
#  "sudo: no tty present". Each extension then grew its own half-working
#  fallback chain, and a user found out by watching an install fail.
#
#  This library makes those facts a first-class, reusable thing:
#
#    mneme_have <cmd>                 is a command on PATH (with nvm shims)
#    mneme_require <cmd>...           fail EARLY, with the exact fix, if missing
#    mneme_python                     the interpreter that will run Mneme code
#    mneme_pip <args>...              pip that WORKS for that interpreter
#    mneme_pip_install <pkg>...       install into it (bootstraps pip if needed)
#    mneme_sudo <cmd>...              sudo that works with or without a password
#    mneme_note / mneme_ok / mneme_warn / mneme_fail   consistent output
#
#  Design rules:
#   - NEVER assume an interpreter has pip. `uv venv` and `python -m venv
#     --without-pip` both produce pip-less venvs; that is normal, not broken.
#   - NEVER assume sudo can prompt. Under the proxy there is no TTY; the proxy
#     supplies SUDO_ASKPASS. Detect and report instead of hanging.
#   - Every failure prints a copy-pasteable command. A user should never have
#     to read the installer's source to recover.
#
#  Usage from an extension installer:
#      . "$(cd "$(dirname "$0")/../.." && pwd)/scripts/lib/deps.sh"
#      mneme_require node npm
#      mneme_pip_install browser-use langchain-openai
# ============================================================================

# ── output helpers (consistent, greppable) ──────────────────────────────────
mneme_note() { printf '      %s\n' "$*"; }
mneme_ok()   { printf '      \xe2\x9c\x93 %s\n' "$*"; }
mneme_warn() { printf '      \xe2\x9a\xa0 %s\n' "$*" >&2; }
mneme_fail() { printf '      \xe2\x9c\x97 %s\n' "$*" >&2; }

# ── PATH: make nvm / user-local installs visible ────────────────────────────
# The proxy is started from a non-interactive shell, so ~/.nvm and ~/.local/bin
# are usually NOT on PATH even though the user installed Node there.
mneme_augment_path() {
  local d
  for d in "$HOME"/.nvm/versions/node/*/bin "$HOME/.local/bin" /usr/local/bin; do
    [ -d "$d" ] && case ":$PATH:" in *":$d:"*) ;; *) PATH="$d:$PATH" ;; esac
  done
  export PATH
}
mneme_augment_path

# ── mneme_have <cmd> ────────────────────────────────────────────────────────
mneme_have() { command -v "$1" >/dev/null 2>&1; }

# ── mneme_require <cmd>... ──────────────────────────────────────────────────
# Fail before doing any work if a prerequisite is missing, naming the fix.
mneme_require() {
  local missing=() c
  for c in "$@"; do mneme_have "$c" || missing+=("$c"); done
  [ ${#missing[@]} -eq 0 ] && return 0
  mneme_fail "Missing prerequisite: ${missing[*]}"
  for c in "${missing[@]}"; do
    case "$c" in
      node|npm)
        printf '        Node.js 18+ / npm:\n' >&2
        printf '          sudo apt-get update && sudo apt-get install -y nodejs npm\n' >&2
        printf '          (or nvm: curl -o- https://raw.githubusercontent.com/nvm-sh/nvm/v0.40.1/install.sh | bash)\n' >&2 ;;
      git)    printf '        git:    sudo apt-get install -y git\n' >&2 ;;
      curl)   printf '        curl:   sudo apt-get install -y curl\n' >&2 ;;
      python3)
        printf '        Python: sudo apt-get install -y python3 python3-venv\n' >&2 ;;
      *)      printf '        %s: install it with your package manager, then re-run.\n' "$c" >&2 ;;
    esac
  done
  return 1
}

# ── mneme_python ────────────────────────────────────────────────────────────
# The interpreter that will actually run Mneme code. Prefer a venv (Mneme's
# own, then a repo-local one) so installed packages land where the proxy looks.
mneme_python() {
  local repo_root="${1:-$(pwd)}" cand
  for cand in "$HOME/mneme/venv/bin/python" "$repo_root/venv/bin/python" \
              "$repo_root/.venv/bin/python" "$(command -v python3 || true)"; do
    if [ -n "$cand" ] && [ -x "$cand" ]; then printf '%s\n' "$cand"; return 0; fi
  done
  return 1
}

# ── mneme_pip_bootstrap <python> ────────────────────────────────────────────
# Give a pip-less interpreter a working pip. `uv venv` is the common cause.
mneme_pip_bootstrap() {
  local py="$1"
  "$py" -m pip --version >/dev/null 2>&1 && return 0
  mneme_note "pip not present in $py - bootstrapping..."
  if "$py" -m ensurepip --upgrade >/dev/null 2>&1 && "$py" -m pip --version >/dev/null 2>&1; then
    mneme_ok "pip bootstrapped with ensurepip"
    return 0
  fi
  local tmp getpip
  tmp="$(mktemp -d)"
  getpip="$tmp/get-pip.py"
  if mneme_have curl; then
    curl -fsSL https://bootstrap.pypa.io/get-pip.py -o "$getpip" 2>/dev/null || true
  elif mneme_have wget; then
    wget -qO "$getpip" https://bootstrap.pypa.io/get-pip.py 2>/dev/null || true
  fi
  if [ -s "$getpip" ] && "$py" "$getpip" >/dev/null 2>&1 && "$py" -m pip --version >/dev/null 2>&1; then
    mneme_ok "pip bootstrapped with get-pip.py"
    rm -rf "$tmp"
    return 0
  fi
  rm -rf "$tmp"
  return 1
}

# ── mneme_pip_install <pkg>... ──────────────────────────────────────────────
# Install into mneme_python, handling every host we have actually seen:
#   pip-less venv (uv)  -> bootstrap
#   PEP 668 system py   -> --break-system-packages
#   no write permission -> --user
# Then VERIFY the import, because pip exiting 0 is not proof.
mneme_pip_install() {
  local repo_root="${MNEME_REPO_ROOT:-$(pwd)}"
  local py pkgs=("$@") import_name="${MNEME_VERIFY_IMPORT:-}"
  py="$(mneme_python "$repo_root")" || {
    mneme_fail "No python3 interpreter found."
    printf '        sudo apt-get install -y python3 python3-venv\n' >&2
    return 1
  }
  mneme_note "using interpreter: $py"

  if ! mneme_pip_bootstrap "$py"; then
    mneme_fail "pip is missing for $py and could not be bootstrapped."
    printf '        sudo apt-get install -y python3-pip\n' >&2
    printf '        %s -m ensurepip --upgrade\n' "$py" >&2
    printf '        (or create a venv WITH pip: python3 -m venv <dir>)\n' >&2
    return 1
  fi

  if "$py" -m pip install --upgrade "${pkgs[@]}" >/dev/null 2>&1; then
    mneme_ok "pip install OK"
  elif "$py" -m pip install --upgrade --break-system-packages "${pkgs[@]}" >/dev/null 2>&1; then
    mneme_ok "pip install OK (--break-system-packages)"
  elif "$py" -m pip install --upgrade --user --break-system-packages "${pkgs[@]}" >/dev/null 2>&1; then
    mneme_ok "pip install OK (--user --break-system-packages)"
  else
    mneme_fail "pip install failed for: ${pkgs[*]}"
    printf '        Retry verbosely to see the real error:\n' >&2
    printf '          %s -m pip install --upgrade %s\n' "$py" "${pkgs[*]}" >&2
    return 1
  fi

  if [ -n "$import_name" ]; then
    if "$py" -c "import $import_name" >/dev/null 2>&1; then
      mneme_ok "verified: import $import_name works"
    else
      mneme_fail "pip reported success but 'import $import_name' fails in $py"
      printf '        Try:  %s -m pip install --force-reinstall %s\n' "$py" "${pkgs[*]}" >&2
      return 1
    fi
  fi
  return 0
}

# ── mneme_sudo <cmd>... ─────────────────────────────────────────────────────
# Run a privileged command without ever hanging on a password prompt.
#   1. no sudo binary        -> run the command directly (already root?)
#   2. passwordless sudo     -> use it
#   3. SUDO_ASKPASS set      -> use it (the proxy's password modal path)
#   4. otherwise             -> FAIL with the exact reason, do not hang
mneme_sudo() {
  if ! mneme_have sudo; then
    if [ "$(id -u)" -eq 0 ]; then "$@"; return $?; fi
    mneme_fail "sudo is not installed and this step needs root."
    printf '        Re-run this action as root, or install sudo.\n' >&2
    return 1
  fi
  if sudo -n true 2>/dev/null; then sudo "$@"; return $?; fi
  if [ -n "${SUDO_ASKPASS:-}" ] && [ -x "${SUDO_ASKPASS}" ]; then
    sudo -A "$@"; return $?
  fi
  mneme_fail "sudo needs a password and no password was supplied."
  printf '        Re-run this action and enter the host sudo password in the prompt.\n' >&2
  printf '        If no prompt appeared, the proxy predates sudo support - restart the proxy.\n' >&2
  return 1
}

# ── mneme_apt_resolve <pkg>... ──────────────────────────────────────────────
# Map a package name to one this distro actually HAS a candidate for.
#
# WHY: Ubuntu 24.04+ (and Debian trixie+) renamed the 32-bit-time_t ABI
# packages with a `t64` suffix — `libasound2` became `libasound2t64`. Passing
# the old name to apt-get on those releases fails the WHOLE transaction with
# "Package 'libasound2' has no installation candidate", which looks like a
# missing-library problem but is really a name problem. Resolving here means an
# extension can list the familiar names and still work on every release.
#
# Prints the resolved names, one per line, on stdout (nothing else — the caller
# captures it). Names that already have a candidate pass through untouched.
mneme_apt_resolve() {
  local pkg cand
  for pkg in "$@"; do
    if ! mneme_have apt-cache; then
      printf '%s\n' "$pkg"
      continue
    fi
    cand="$(apt-cache policy "$pkg" 2>/dev/null | awk '/Candidate:/ {print $2; exit}')"
    if [ -n "$cand" ] && [ "$cand" != "(none)" ]; then
      printf '%s\n' "$pkg"
      continue
    fi
    # No candidate under this name: try the t64 rename, then a bare suffix match.
    local alt
    for alt in "${pkg}t64" "${pkg}-t64"; do
      cand="$(apt-cache policy "$alt" 2>/dev/null | awk '/Candidate:/ {print $2; exit}')"
      if [ -n "$cand" ] && [ "$cand" != "(none)" ]; then
        printf '%s\n' "$alt"
        continue 2
      fi
    done
    # Nothing matched: pass the original through so apt reports the real error.
    printf '%s\n' "$pkg"
  done
}

# ── mneme_apt_install <pkg>... ──────────────────────────────────────────────
# apt-get install with the failure modes that actually happen handled:
# a stale package index, a lock held by another apt process, and the t64
# package renames on Ubuntu 24.04+ / Debian trixie+.
mneme_apt_install() {
  mneme_have apt-get || {
    mneme_fail "apt-get not found - install these with your distro's package manager: $*"
    return 1
  }
  # NOTE: no `2>/dev/null` here. apt's own error line ("Unable to locate
  # package", "Could not get lock") is what the proxy's diagnosis engine keys
  # on, so swallowing it would turn a precise mitigation into a generic one.
  if ! mneme_sudo apt-get update -qq; then
    mneme_warn "apt-get update failed - trying the install anyway (index may be stale)"
  fi
  local resolved
  resolved="$(mneme_apt_resolve "$@" | tr '\n' ' ')"
  resolved="${resolved% }"
  if [ "$resolved" != "$*" ]; then
    mneme_note "resolved package names for this distro: $resolved"
  fi
  # shellcheck disable=SC2086  # word splitting of the resolved list is intended
  if mneme_sudo apt-get install -y -qq $resolved; then
    mneme_ok "apt installed: $resolved"
    return 0
  fi
  mneme_fail "apt-get install failed for: $resolved"
  printf '        Common causes: another apt/dpkg process is running, or the package\n' >&2
  printf '        name differs on this distro. Retry verbosely:\n' >&2
  printf '          sudo apt-get install -y %s\n' "$resolved" >&2
  return 1
}
