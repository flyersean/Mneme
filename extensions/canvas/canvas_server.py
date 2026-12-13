#!/usr/bin/env python3
"""Canvas Server — industry-standard file workspace with editor, preview, version history, and chat.

This extension serves a web-based code workspace matching the big-3 AI canvas UI:
  - Top toolbar: Open/Save/New/Run/Undo/Redo/Export/Writing shortcuts/Coding shortcuts/History/Settings
  - File tree sidebar with context menu (create, rename, delete)
  - Split center pane: Edit | Preview | Diff tabs with CodeMirror editor
  - Live preview pane (HTML/Markdown render, code output)
  - Console/output pane with Run button and ANSI color support
  - Chat pane with AI assistant integration
  - Version history with snapshots and diff view
  - Status bar with cursor position, encoding, language mode
  - Resizable panes with drag handles

Endpoints:
  GET   /                       — serves the canvas HTML page
  GET   /api/status             — server health + config summary
  GET   /api/files              — lists files in the workspace directory
  GET   /api/files/<path>       — returns file content
  PUT   /api/files/<path>       — saves file content (body = raw file content)
  POST  /api/files/<path>       — creates a new file/folder
  DELETE /api/files/<path>      — deletes a file/folder
  POST  /api/files/<path>/rename — renames a file/folder
  POST  /api/run                — runs a file via subprocess, returns stdout/stderr
  POST  /api/preview            — renders a file for preview (HTML/MD/code output)
  GET   /api/versions           — lists version history for a file
  GET   /api/versions/<id>      — gets a specific version content
  POST  /api/versions           — creates a version snapshot
  GET   /api/versions/<id>/diff — diffs two versions
  POST  /api/export             — exports a file in requested format
  POST  /api/action             — applies a writing/coding shortcut action
  POST  /api/chat               — sends conversation messages to the managing Mneme proxy

Usage:
  python3 canvas_server.py [--port PORT] [--workspace DIR]
"""

import html
import json
import mimetypes
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from http.server import HTTPServer, ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, unquote, parse_qs
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

# ──────────────────────────────────────────────────────────────────────────────
# Configuration
# ──────────────────────────────────────────────────────────────────────────────

DEFAULT_PORT = 9090
DEFAULT_WORKSPACE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "workspace")
VENDOR_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor")
VERSIONS_DIR = ".canvas_versions"
STATE_FILE = os.path.join(os.path.expanduser("~"), ".config", "mneme", "canvas_state.json")

SKIP_DIRS = {
    ".canvas_versions", ".git", "node_modules", "__pycache__", ".venv", "venv",
    ".mypy_cache", ".pytest_cache", ".next", ".nuxt", "dist", "build",
    ".cache", ".tox", "target", ".idea", ".vscode",
}
VISIBLE_DOTFILES = {
    ".gitignore", ".env", ".env.example", ".env.local", ".editorconfig",
    ".dockerignore", ".eslintrc", ".eslintrc.json", ".eslintrc.js",
    ".prettierrc", ".prettierrc.json", ".npmrc", ".python-version", ".github",
}
PROJECT_MARKERS = {
    ".git", "package.json", "pyproject.toml", "setup.py", "Cargo.toml",
    "go.mod", "Makefile", "index.html", "requirements.txt", "README.md",
}

PROJECT_TEMPLATES = {
    "web": {
        "index.html": """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Canvas Web App</title>
  <link rel="stylesheet" href="css/style.css">
</head>
<body>
  <main class="app">
    <h1>Hello from Canvas IDE</h1>
    <p id="status">Multi-file web project ready.</p>
    <button id="action-btn">Click me</button>
  </main>
  <script src="js/app.js"></script>
</body>
</html>
""",
        "css/style.css": """* { box-sizing: border-box; margin: 0; padding: 0; }
body {
  font-family: system-ui, -apple-system, sans-serif;
  background: #0e1016; color: #e6e9f2;
  min-height: 100vh; display: grid; place-items: center;
}
.app {
  background: #161b27; border: 1px solid #2e3548; border-radius: 14px;
  padding: 32px 40px; text-align: center; max-width: 460px;
}
h1 { font-size: 24px; margin-bottom: 10px; }
p { color: #8b93a8; margin-bottom: 20px; }
button {
  background: linear-gradient(135deg, #7c5cff, #22d3ee);
  color: #fff; border: none; border-radius: 8px;
  padding: 10px 20px; font-weight: 600; cursor: pointer;
}
button:hover { filter: brightness(1.1); }
""",
        "js/app.js": """const statusEl = document.getElementById('status');
const btn = document.getElementById('action-btn');
let clicks = 0;

btn.addEventListener('click', () => {
  clicks += 1;
  statusEl.textContent = `Button clicked ${clicks} time${clicks === 1 ? '' : 's'}.`;
});
""",
        "README.md": "# Web App\n\nCreated in Mneme Canvas IDE.\n",
    },
    "python": {
        "src/__init__.py": "",
        "src/main.py": """#!/usr/bin/env python3
\"\"\"Main entry point.\"\"\"


def greet(name: str = "world") -> str:
    return f"Hello, {name}!"


if __name__ == "__main__":
    print(greet("Canvas IDE"))
""",
        "tests/test_main.py": """import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from src.main import greet


def test_greet():
    assert greet("Mneme") == "Hello, Mneme!"


if __name__ == "__main__":
    test_greet()
    print("All tests passed.")
""",
        "requirements.txt": "# Add project dependencies here\n",
        "README.md": "# Python Project\n\nRun `src/main.py` or `tests/test_main.py` from the Canvas Run button.\n",
    },
    "fullstack": {
        "frontend/index.html": """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Full-Stack App</title>
  <link rel="stylesheet" href="css/style.css">
</head>
<body>
  <main class="card">
    <h1>Full-Stack Starter</h1>
    <p id="output">Frontend loaded.</p>
  </main>
  <script src="js/app.js"></script>
</body>
</html>
""",
        "frontend/css/style.css": """body {
  font-family: system-ui, sans-serif;
  background: #0e1016; color: #e6e9f2;
  display: grid; place-items: center; min-height: 100vh; margin: 0;
}
.card {
  background: #161b27; border: 1px solid #2e3548;
  border-radius: 12px; padding: 28px 36px;
}
""",
        "frontend/js/app.js": """console.log('Frontend initialized');
""",
        "backend/server.py": """#!/usr/bin/env python3
\"\"\"Minimal stdlib JSON API server.\"\"\"
import json
from http.server import BaseHTTPRequestHandler, HTTPServer


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps({"ok": True, "path": self.path}).encode("utf-8"))


if __name__ == "__main__":
    print("Starting API on http://127.0.0.1:8000")
    HTTPServer(("127.0.0.1", 8000), Handler).serve_forever()
""",
        "README.md": "# Full-Stack Project\n\n- `frontend/`: HTML/CSS/JS client\n- `backend/`: Python API server\n",
    },
}


# ──────────────────────────────────────────────────────────────────────────────
# Workspace & Project State helpers
# ──────────────────────────────────────────────────────────────────────────────

def load_canvas_state():
    """Load persisted canvas project state (last workspace + recent projects)."""
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            recent = [p for p in data.get("recent_projects", []) if isinstance(p, str)]
            return {
                "last_workspace": data.get("last_workspace") if isinstance(data.get("last_workspace"), str) else None,
                "recent_projects": recent[:15],
            }
    except (OSError, ValueError):
        pass
    return {"last_workspace": None, "recent_projects": []}


def save_canvas_state(last_workspace, recent_projects):
    """Persist active workspace and recent projects list atomically."""
    try:
        os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
        tmp = STATE_FILE + ".tmp"
        payload = {
            "last_workspace": last_workspace,
            "recent_projects": list(recent_projects)[:15],
        }
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
        os.replace(tmp, STATE_FILE)
    except OSError:
        pass


def validate_project_path(raw_path, base_dir=None):
    """Normalize and validate a project directory path. Raises ValueError if unsafe."""
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValueError("Project path is required")
    cleaned = raw_path.strip()
    if "\x00" in cleaned:
        raise ValueError("Invalid null byte in path")
    expanded = os.path.expanduser(cleaned)
    if not os.path.isabs(expanded):
        anchor = base_dir or os.path.expanduser("~")
        expanded = os.path.join(anchor, expanded)
    full = os.path.normpath(os.path.abspath(expanded))
    blocked = {"/", "/proc", "/sys", "/dev", "/boot", "/etc", "/bin", "/sbin", "/usr", "/lib"}
    if full in blocked or any(full.startswith(b + os.sep) for b in ("/proc", "/sys", "/dev")):
        raise ValueError(f"Refusing to use system directory as project root: {full}")
    return full


def resolve_workspace_path(workspace_dir, rel_path):
    """Resolve a relative path inside the workspace, preventing directory traversal."""
    if not isinstance(rel_path, str) or "\x00" in rel_path:
        return None
    rel_clean = rel_path.lstrip("/\\")
    base = os.path.normpath(os.path.abspath(workspace_dir))
    full = os.path.normpath(os.path.join(base, rel_clean))
    if not full.startswith(base + os.sep) and full != base:
        return None
    return full


def list_files(workspace_dir, prefix="", show_hidden=False, max_depth=10, max_entries=2000, _counter=None):
    """Recursively list files in the workspace as a tree structure (dirs first)."""
    if _counter is None:
        _counter = [0, False]  # [count, truncated]
    if max_depth < 0:
        _counter[1] = True
        return []
    entries = []
    try:
        names = os.listdir(workspace_dir)
    except OSError:
        return entries

    dirs = []
    files = []
    for name in names:
        if name == VERSIONS_DIR or name == ".DS_Store":
            continue
        full_path = os.path.join(workspace_dir, name)
        is_dir = os.path.isdir(full_path)
        if is_dir and name in SKIP_DIRS:
            continue
        if name.startswith(".") and not show_hidden and name not in VISIBLE_DOTFILES:
            continue
        if is_dir:
            dirs.append(name)
        else:
            files.append(name)

    dirs.sort(key=lambda s: s.lower())
    files.sort(key=lambda s: s.lower())

    for name in dirs:
        if _counter[0] >= max_entries:
            _counter[1] = True
            break
        _counter[0] += 1
        full_path = os.path.join(workspace_dir, name)
        rel_path = os.path.join(prefix, name) if prefix else name
        children = list_files(
            full_path, rel_path, show_hidden=show_hidden,
            max_depth=max_depth - 1, max_entries=max_entries, _counter=_counter
        )
        entries.append({
            "name": name,
            "path": rel_path,
            "type": "directory",
            "children": children,
        })

    for name in files:
        if _counter[0] >= max_entries:
            _counter[1] = True
            break
        _counter[0] += 1
        rel_path = os.path.join(prefix, name) if prefix else name
        entries.append({
            "name": name,
            "path": rel_path,
            "type": "file",
        })
    return entries


def flatten_file_paths(entries, limit=150):
    """Flatten a list_files tree into a list of relative paths (dirs end with /)."""
    out = []
    def _walk(nodes):
        for n in nodes:
            if len(out) >= limit:
                return
            if n.get("type") == "directory":
                out.append(n["path"] + "/")
                _walk(n.get("children") or [])
            else:
                out.append(n["path"])
    _walk(entries)
    return out


def browse_directory(raw_path, show_hidden=False):
    """Browse directories on the host so the user can pick or create a project root."""
    target = os.path.expanduser(raw_path.strip()) if isinstance(raw_path, str) and raw_path.strip() else os.path.expanduser("~")
    target = os.path.normpath(os.path.abspath(target))
    exists = os.path.isdir(target)
    parent = os.path.dirname(target) if target != "/" else "/"
    dirs = []
    if exists:
        try:
            for name in sorted(os.listdir(target), key=lambda s: s.lower()):
                if name.startswith(".") and not show_hidden:
                    continue
                full = os.path.join(target, name)
                if not os.path.isdir(full):
                    continue
                is_proj = False
                try:
                    sub_names = set(os.listdir(full))
                    is_proj = bool(sub_names & PROJECT_MARKERS)
                except OSError:
                    pass
                dirs.append({"name": name, "path": full, "is_project": is_proj})
        except OSError:
            pass
    return {
        "path": target,
        "parent": parent,
        "home": os.path.expanduser("~"),
        "default_workspace": DEFAULT_WORKSPACE,
        "exists": exists,
        "dirs": dirs,
    }


def apply_file_batch(workspace_dir, items, overwrite=True):
    """Safely create/update multiple files and directories inside workspace_dir."""
    if not isinstance(items, list):
        raise ValueError("'files' must be a list")
    validated = []
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("Each item must be an object with 'path'")
        raw_p = str(item.get("path", "")).strip().replace("\\", "/")
        if not raw_p:
            continue
        is_dir = (item.get("type") == "directory") or raw_p.endswith("/")
        rel_p = raw_p.strip("/")
        if not rel_p:
            continue
        full_p = resolve_workspace_path(workspace_dir, rel_p)
        if full_p is None or full_p == os.path.normpath(os.path.abspath(workspace_dir)):
            raise ValueError(f"Path outside workspace: {raw_p}")
        content = item.get("content", "")
        if content is None:
            content = ""
        validated.append((rel_p, full_p, is_dir, str(content)))

    created, updated, skipped = [], [], []
    for rel_p, full_p, is_dir, content in validated:
        if is_dir:
            if not os.path.exists(full_p):
                os.makedirs(full_p, exist_ok=True)
                created.append(rel_p + "/")
            else:
                skipped.append(rel_p + "/")
        else:
            existed = os.path.exists(full_p)
            if existed and not overwrite:
                skipped.append(rel_p)
                continue
            os.makedirs(os.path.dirname(full_p), exist_ok=True)
            with open(full_p, "w", encoding="utf-8") as f:
                f.write(content)
            if existed:
                updated.append(rel_p)
            else:
                created.append(rel_p)
    return {"created": created, "updated": updated, "skipped": skipped}


def parse_tree_spec(tree_text):
    """Parse a list of paths or an indented/ASCII tree into batch items."""
    items = []
    stack = []  # list of (indent_level, dir_name)
    for raw_line in (tree_text or "").splitlines():
        # Strip trailing comments like "  # description"
        line = re.sub(r"\s+#.*$", "", raw_line).rstrip()
        if not line.strip():
            continue
        # Convert ASCII tree chars (│, ├, └, ─) into equivalent spaces to measure depth
        m = re.match(r"^([\s│├└─|`+\-]*)(.+)$", line)
        if not m:
            continue
        prefix, name = m.group(1), m.group(2).strip()
        if not name or name in (".", "./"):
            continue
        # If the user entered an explicit slash path (e.g. "src/components/App.jsx")
        if "/" in name.rstrip("/") and not prefix:
            is_dir = name.endswith("/")
            items.append({"path": name.strip("/"), "type": "directory" if is_dir else "file", "content": ""})
            continue
        indent = len(prefix.replace("\t", "    "))
        is_dir = name.endswith("/")
        clean_name = name.strip("/")
        while stack and stack[-1][0] >= indent:
            stack.pop()
        rel = "/".join([s[1] for s in stack] + [clean_name])
        if is_dir:
            stack.append((indent, clean_name))
            items.append({"path": rel, "type": "directory", "content": ""})
        else:
            items.append({"path": rel, "type": "file", "content": ""})
    return items


def parse_ai_file_blocks(text):
    """Extract multi-file fenced blocks like ```file:src/app.js ... ``` from AI output."""
    if not isinstance(text, str):
        return []
    blocks = []
    # Match ```file:path, ```lang:path/with/ext, or ```lang path=path
    pattern = re.compile(
        r"```(?:file:([^\n`]+)|[a-zA-Z0-9_+-]+:([^\n`\s]+\.[a-zA-Z0-9_+-]+)|[a-zA-Z0-9_+-]+\s+(?:file|path)=([^\n`\s]+))\s*\n(.*?)```",
        re.DOTALL,
    )
    for m in pattern.finditer(text):
        raw_path = (m.group(1) or m.group(2) or m.group(3) or "").strip().strip("'\"")
        body = m.group(4)
        if not raw_path:
            continue
        blocks.append({"path": raw_path, "content": body, "type": "file"})
    return blocks


# ──────────────────────────────────────────────────────────────────────────────
# Version history helpers
# ──────────────────────────────────────────────────────────────────────────────

def get_versions_dir(workspace_dir):
    """Get the versions directory path, creating it if needed."""
    vdir = os.path.join(workspace_dir, VERSIONS_DIR)
    os.makedirs(vdir, exist_ok=True)
    return vdir


def list_versions(workspace_dir, file_path):
    """List version snapshots for a given file."""
    vdir = get_versions_dir(workspace_dir)
    versions = []
    if not os.path.isdir(vdir):
        return versions
    for fname in sorted(os.listdir(vdir), reverse=True):
        if fname.endswith(".json"):
            try:
                with open(os.path.join(vdir, fname), "r") as f:
                    meta = json.load(f)
                if meta.get("file_path") == file_path:
                    versions.append(meta)
            except (json.JSONDecodeError, OSError):
                pass
    return versions


def save_version(workspace_dir, file_path, content, label=""):
    """Create a version snapshot of a file."""
    vdir = get_versions_dir(workspace_dir)
    version_id = str(uuid.uuid4())[:8]
    timestamp = datetime.now(timezone.utc).isoformat()
    meta = {
        "id": version_id,
        "file_path": file_path,
        "timestamp": timestamp,
        "label": label,
    }
    # Save content
    content_path = os.path.join(vdir, f"{version_id}.content")
    with open(content_path, "w") as f:
        f.write(content)
    # Save metadata
    meta_path = os.path.join(vdir, f"{version_id}.json")
    with open(meta_path, "w") as f:
        json.dump(meta, f)
    return meta


def get_version_content(workspace_dir, version_id):
    """Get the content of a specific version."""
    vdir = get_versions_dir(workspace_dir)
    content_path = os.path.join(vdir, f"{version_id}.content")
    meta_path = os.path.join(vdir, f"{version_id}.json")
    if not os.path.isfile(content_path) or not os.path.isfile(meta_path):
        return None, None
    with open(content_path, "r") as f:
        content = f.read()
    with open(meta_path, "r") as f:
        meta = json.load(f)
    return content, meta


def diff_versions(content_a, content_b):
    """Simple line-based diff between two text contents."""
    lines_a = content_a.splitlines(keepends=True)
    lines_b = content_b.splitlines(keepends=True)
    # Use difflib for a proper unified diff
    import difflib
    diff = list(difflib.unified_diff(lines_a, lines_b, n=3))
    return "".join(diff)


def diff_side_by_side(content_a, content_b):
    """Structured side-by-side diff rows for the split diff view.

    Returns a list of {"type": "context"|"add"|"remove"|"change",
                       "left": str|None, "right": str|None,
                       "ln_left": int|None, "ln_right": int|None}
    """
    import difflib
    a = content_a.splitlines()
    b = content_b.splitlines()
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    rows = []
    ln_a = ln_b = 0
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                ln_a += 1
                ln_b += 1
                rows.append({"type": "context", "left": a[i1 + k], "right": b[j1 + k],
                             "ln_left": ln_a, "ln_right": ln_b})
        else:
            left = a[i1:i2]
            right = b[j1:j2]
            span = max(len(left), len(right))
            for k in range(span):
                l = left[k] if k < len(left) else None
                r = right[k] if k < len(right) else None
                if l is not None:
                    ln_a += 1
                if r is not None:
                    ln_b += 1
                rows.append({
                    "type": "change" if (l is not None and r is not None)
                            else ("remove" if l is not None else "add"),
                    "left": l, "right": r,
                    "ln_left": ln_a if l is not None else None,
                    "ln_right": ln_b if r is not None else None,
                })
    return rows


def strip_code_fences(text):
    """Remove a single wrapping ```lang ... ``` fence if the model added one."""
    if not isinstance(text, str):
        return text
    s = text.strip()
    if not s.startswith("```"):
        return s
    lines = s.split("\n")
    if len(lines) < 2:
        return s
    # drop the opening fence line
    lines = lines[1:]
    # drop a trailing fence line if present
    while lines and lines[-1].strip() == "":
        lines.pop()
    if lines and lines[-1].strip().startswith("```"):
        lines.pop()
    return "\n".join(lines).strip("\n")


def format_error_context(errors, max_items=25):
    """Turn captured console/runtime errors into a text block for the model."""
    if not errors:
        return ""
    out = []
    for e in errors[:max_items]:
        if not isinstance(e, dict):
            continue
        level = str(e.get("level", "error")).upper()
        msg = str(e.get("message", ""))[:1200]
        where = e.get("location") or ""
        line = e.get("line")
        loc = f" (line {line}{', ' + where if where else ''})" if line else (f" ({where})" if where else "")
        out.append(f"[{level}]{loc} {msg}")
    if not out:
        return ""
    return ("\n\nThe following runtime errors were captured from the live preview "
            "while this file was running. Fix these FIRST — they are real, observed "
            "failures, not guesses:\n" + "\n".join(out))


# Bridge script injected into previewed HTML so the parent editor can see
# console output and uncaught errors. Appended at the END of the document so
# reported line numbers still line up with the user's source file.
PREVIEW_BRIDGE_JS = r"""
<script>
(function () {
  var MAX = 200;
  var count = 0;
  function post(level, message, extra) {
    if (count++ > MAX) return;
    var payload = { source: 'canvas-preview', level: level, message: String(message) };
    if (extra) { for (var k in extra) payload[k] = extra[k]; }
    try { parent.postMessage(payload, '*'); } catch (e) {}
  }
  function locOf(stack) {
    if (!stack) return {};
    // Prefer a frame from the previewed document itself (about:srcdoc /
    // <anonymous>), and take the FIRST such frame — that is the user's code.
    var m = /(?:about:srcdoc|<anonymous>|blob:)[^\n]*?:(\d+):(\d+)/.exec(stack);
    if (!m) m = /:(\d+):(\d+)/.exec(stack);
    if (m) return { line: parseInt(m[1], 10), col: parseInt(m[2], 10) };
    return {};
  }
  ['error', 'warn', 'log'].forEach(function (level) {
    var orig = console[level];
    console[level] = function () {
      var parts = [];
      for (var i = 0; i < arguments.length; i++) {
        var a = arguments[i];
        if (a instanceof Error) parts.push(a.stack || (a.name + ': ' + a.message));
        else if (typeof a === 'object') { try { parts.push(JSON.stringify(a)); } catch (e) { parts.push(String(a)); } }
        else parts.push(String(a));
      }
      var msg = parts.join(' ');
      var extra = {};
      if (level === 'error') {
        var stack = (arguments[0] && arguments[0].stack) || '';
        extra = locOf(stack);
      }
      post(level, msg, extra);
      if (orig) orig.apply(console, arguments);
    };
  });
  window.addEventListener('error', function (ev) {
    post('error', (ev.message || 'Uncaught error') +
      (ev.filename ? ' @ ' + ev.filename : ''),
      { line: ev.lineno || null, col: ev.colno || null, location: ev.filename || '' });
  });
  window.addEventListener('unhandledrejection', function (ev) {
    var r = ev.reason;
    var msg = r && (r.stack || (r.name + ': ' + r.message)) || String(r);
    post('error', 'Unhandled promise rejection: ' + msg, locOf(r && r.stack));
  });
})();
</script>
"""


def inject_preview_bridge(html_content, base_href=None):
    """Install the console/error bridge (and optional <base href>) BEFORE any user script runs.

    Everything is collapsed onto a single line and inserted with no newline,
    so every line number in the user's document stays exactly as it was —
    that is what lets the editor highlight the right line.
    """
    if not isinstance(html_content, str):
        return html_content

    inject_parts = []
    if base_href and "<base " not in html_content.lower():
        inject_parts.append(f'<base href="{html.escape(base_href, quote=True)}">')

    if "canvas-preview" not in html_content:
        body = PREVIEW_BRIDGE_JS.replace("<script>", "").replace("</script>", "")
        parts = []
        for ln in body.split("\n"):
            s = ln.strip()
            if s.startswith("//"):
                s = "/* " + s[2:].strip() + " */"
            if s:
                parts.append(s)
        inject_parts.append("<script>" + re.sub(r"\s+", " ", " ".join(parts)) + "</script>")

    if not inject_parts:
        return html_content
    tag = "".join(inject_parts)

    lowered = html_content.lower()
    for name in ("<head>", "<head ", "<html>", "<html "):
        idx = lowered.find(name)
        if idx == -1:
            continue
        end = html_content.find(">", idx)
        if end == -1:
            continue
        return html_content[:end + 1] + tag + html_content[end + 1:]
    return tag + html_content


# ──────────────────────────────────────────────────────────────────────────────
# Export helpers
# ──────────────────────────────────────────────────────────────────────────────

def export_as_pdf(text_content, filename):
    """Export content as PDF. Requires reportlab or fpdf."""
    try:
        from fpdf import FPDF
        pdf = FPDF()
        pdf.add_page()
        pdf.set_auto_page_break(auto=True, margin=15)
        pdf.set_font("Courier", size=10)
        for line in text_content.split("\n"):
            try:
                pdf.cell(0, 5, line.encode("latin-1", "replace").decode("latin-1"), new_x="LMARGIN", new_y="NEXT")
            except Exception:
                pdf.cell(0, 5, "[encoding error]", new_x="LMARGIN", new_y="NEXT")
        return bytes(pdf.output())
    except ImportError:
        return None


def export_as_markdown(text_content, filename):
    """Wrap content in a markdown code fence if it looks like code."""
    ext = os.path.splitext(filename)[1].lower()
    code_exts = {".py", ".js", ".ts", ".java", ".c", ".cpp", ".h", ".html", ".css", ".json", ".xml", ".yaml", ".yml", ".sh", ".rb", ".go", ".rs"}
    if ext in code_exts:
        lang = ext.lstrip(".")
        return f"```{lang}\n{text_content}\n```"
    return text_content


def export_as_docx(text_content, filename):
    """Export content as DOCX. Requires python-docx."""
    try:
        from docx import Document
        doc = Document()
        doc.add_heading(filename, level=1)
        for line in text_content.split("\n"):
            doc.add_paragraph(line)
        buf = tempfile.BytesIO()
        doc.save(buf)
        return buf.getvalue()
    except ImportError:
        return None


# ──────────────────────────────────────────────────────────────────────────────
# Preview helpers
# ──────────────────────────────────────────────────────────────────────────────

def render_preview(file_path, content):
    """Render file content for preview. Returns (html_content, content_type)."""
    ext = os.path.splitext(file_path)[1].lower()

    if ext in (".html", ".htm"):
        # Serve HTML directly (sandboxed by iframe), with <base> for relative
        # project assets and the console/error bridge for runtime errors.
        rel_dir = os.path.dirname(file_path.replace("\\", "/")).strip("/")
        base_href = f"/preview-assets/{rel_dir}/" if rel_dir else "/preview-assets/"
        return inject_preview_bridge(content, base_href=base_href), "text/html"

    elif ext in (".md", ".markdown"):
        # Render Markdown to HTML
        try:
            import markdown
            html_body = markdown.markdown(content, extensions=["fenced_code", "codehilite", "tables"])
        except ImportError:
            html_body = f"<pre>{html.escape(content)}</pre>"
        return f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<style>body{{font-family:system-ui,sans-serif;padding:20px;line-height:1.6;color:#d4d4d4;background:#1e1e1e}}
pre{{background:#2d2d2d;padding:12px;border-radius:6px;overflow-x:auto}}
code{{background:#2d2d2d;padding:2px 6px;border-radius:3px}}
img{{max-width:100%}}</style></head><body>{html_body}</body></html>""", "text/html"

    elif ext in (".py", ".js", ".ts", ".java", ".c", ".cpp", ".rs", ".go", ".rb", ".sh"):
        # Syntax-highlighted code preview
        try:
            from pygments import highlight
            from pygments.lexers import get_lexer_for_filename
            from pygments.formatters import HtmlFormatter
            lexer = get_lexer_for_filename(file_path)
            formatter = HtmlFormatter(style="monokai", full=True, linenos=True)
            html_body = highlight(content, lexer, formatter)
        except ImportError:
            html_body = f"<pre>{html.escape(content)}</pre>"
        return html_body, "text/html"

    elif ext in (".json", ".xml", ".yaml", ".yml", ".toml", ".ini", ".cfg"):
        # Formatted data preview
        try:
            from pygments import highlight
            from pygments.lexers import get_lexer_for_filename
            from pygments.formatters import HtmlFormatter
            lexer = get_lexer_for_filename(file_path)
            formatter = HtmlFormatter(style="monokai", full=True, linenos=True)
            html_body = highlight(content, lexer, formatter)
        except ImportError:
            html_body = f"<pre>{html.escape(content)}</pre>"
        return html_body, "text/html"

    elif ext in (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp"):
        # Image preview — return None to signal binary/image serving
        return None, "image"

    else:
        # Plain text preview
        return f"<pre>{html.escape(content)}</pre>", "text/html"


# ──────────────────────────────────────────────────────────────────────────────
# HTML page (embedded — no external files needed at runtime)
# ──────────────────────────────────────────────────────────────────────────────

HTML_PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Canvas Workspace</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Cdefs%3E%3ClinearGradient id='g' x1='0' y1='0' x2='1' y2='1'%3E%3Cstop offset='0' stop-color='%237c5cff'/%3E%3Cstop offset='1' stop-color='%2322d3ee'/%3E%3C/linearGradient%3E%3C/defs%3E%3Crect width='32' height='32' rx='8' fill='url(%23g)'/%3E%3Cpath d='M13 11 8 16l5 5M19 11l5 5-5 5' fill='none' stroke='%23fff' stroke-width='2.4' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E">
<link rel="stylesheet" href="/vendor/codemirror.min.css">
<style>
  /* ═══════════════════════════════════════════════════════════════════════
     CSS Variables & Reset
     ═══════════════════════════════════════════════════════════════════════ */
  :root {
    /* surfaces */
    --bg: #0e1016;
    --bg-2: #12151d;
    --panel: #141824;
    --elev: #181d2a;
    --sidebar-bg: #11141c;
    --toolbar-bg: #131722;
    --header-bg: #161b27;
    --inset: #0a0c11;
    /* lines */
    --border: #222838;
    --border-light: #2e3548;
    /* type */
    --text: #e6e9f2;
    --text-dim: #8b93a8;
    --text-muted: #6c7489;
    /* brand */
    --accent: #7c5cff;
    --accent-2: #22d3ee;
    --accent-soft: rgba(124, 92, 255, 0.16);
    --grad: linear-gradient(135deg, #7c5cff 0%, #5b8cff 45%, #22d3ee 100%);
    --active-bg: #1f2536;
    --hover-bg: #1a1f2d;
    /* status */
    --error: #ff6b6b;
    --warning: #ffb84d;
    --success: #3ddc97;
    --unsaved: #ffb84d;
    --font-mono: 'JetBrains Mono', 'Fira Code', 'Cascadia Code', 'Consolas', monospace;
    --font-ui: 'Inter', system-ui, -apple-system, 'Segoe UI', sans-serif;
    --radius: 8px;
    --radius-sm: 6px;
    --shadow-1: 0 1px 2px rgba(0, 0, 0, 0.35);
    --shadow-2: 0 10px 30px rgba(0, 0, 0, 0.5);
    --toolbar-height: 46px;
    --statusbar-height: 26px;
  }

  html[data-theme="light"] {
    --bg: #ffffff;
    --bg-2: #f7f8fc;
    --panel: #f3f5fa;
    --elev: #ffffff;
    --sidebar-bg: #f6f7fb;
    --toolbar-bg: #ffffff;
    --header-bg: #f1f3f9;
    --inset: #f8f9fc;
    --border: #e2e6f0;
    --border-light: #cfd5e4;
    --text: #1b2030;
    --text-dim: #5a6379;
    --text-muted: #7b849a;
    --accent: #6a4dff;
    --accent-2: #0ea5c6;
    --accent-soft: rgba(106, 77, 255, 0.12);
    --active-bg: #e6e9f5;
    --hover-bg: #eef1f8;
    --shadow-1: 0 1px 2px rgba(20, 30, 60, 0.08);
    --shadow-2: 0 12px 32px rgba(20, 30, 60, 0.18);
  }

  *, *::before, *::after { box-sizing: border-box; margin: 0; padding: 0; }
  html, body { height: 100%; font-family: var(--font-ui); font-size: 14px; color: var(--text); background: var(--bg); }
  body { display: flex; flex-direction: column; overflow: hidden; }

  /* ═══════════════════════════════════════════════════════════════════════
     Top Toolbar
     ═══════════════════════════════════════════════════════════════════════ */
  #topbar {
    display: flex; align-items: center; gap: 4px;
    padding: 0 12px; height: var(--toolbar-height);
    background: var(--toolbar-bg);
    border-bottom: 1px solid var(--border);
    flex-shrink: 0;
    user-select: none;
  }
  #topbar .brand { font-size: 14px; font-weight: 600; color: var(--text); margin-right: 16px; display: flex; align-items: center; gap: 6px; }
  #topbar .brand svg { width: 18px; height: 18px; }
  #topbar .separator { width: 1px; height: 20px; background: var(--border-light); margin: 0 4px; }
  .tb-group { display: flex; align-items: center; gap: 2px; }
  .tb-btn {
    display: flex; align-items: center; justify-content: center;
    gap: 4px; padding: 4px 8px; height: 28px;
    background: transparent; border: 1px solid transparent;
    color: var(--text-dim); border-radius: var(--radius-sm);
    cursor: pointer; font-size: 12px; font-family: var(--font-ui);
    white-space: nowrap; transition: all 0.1s;
  }
  .tb-btn:hover { background: var(--hover-bg); color: var(--text); border-color: var(--border-light); }
  .tb-btn:active { background: var(--active-bg); }
  .tb-btn:disabled { opacity: 0.35; cursor: default; }
  .tb-btn .icon { font-size: 14px; line-height: 1; }
  .tb-btn .label { font-size: 11px; }
  .tb-btn.primary { background: var(--accent); color: #fff; border-color: var(--accent); }
  .tb-btn.primary:hover { background: var(--accent-hover); }
  .tb-btn.danger { color: var(--error); }
  .tb-btn.danger:hover { background: rgba(241,76,76,0.15); border-color: var(--error); }

  /* Dropdown menus */
  .tb-dropdown { position: relative; }
  .tb-dropdown-menu {
    position: absolute; top: 100%; left: 0; z-index: 1000;
    background: var(--sidebar-bg); border: 1px solid var(--border);
    border-radius: var(--radius); padding: 4px 0;
    min-width: 180px; box-shadow: 0 8px 24px rgba(0,0,0,0.4);
    display: none;
  }
  .tb-dropdown-menu.open { display: block; }
  .tb-dropdown-item {
    display: flex; align-items: center; gap: 8px;
    padding: 6px 12px; cursor: pointer; font-size: 12px; color: var(--text);
  }
  .tb-dropdown-item:hover { background: var(--hover-bg); }
  .tb-dropdown-item .icon { font-size: 14px; }
  .tb-dropdown-item .shortcut { margin-left: auto; color: var(--text-dim); font-size: 10px; }
  .tb-dropdown-item.disabled { opacity: 0.4; cursor: default; }

  /* ═══════════════════════════════════════════════════════════════════════
     Main layout: sidebar | editor+preview+console | chat
     ═══════════════════════════════════════════════════════════════════════ */
  #main { display: flex; flex: 1; height: calc(100vh - var(--toolbar-height) - var(--statusbar-height)); }

  /* ── Sidebar (file tree) ── */
  #sidebar {
    width: 240px; min-width: 160px; max-width: 500px;
    background: var(--sidebar-bg); overflow-y: auto;
    border-right: 1px solid var(--border);
    display: flex; flex-direction: column;
    flex-shrink: 0;
  }
  #sidebar-header {
    display: flex; align-items: center; justify-content: space-between;
    padding: 8px 12px; font-size: 11px; font-weight: 600;
    color: var(--text-dim); text-transform: uppercase; letter-spacing: 0.5px;
    border-bottom: 1px solid var(--border);
  }
  #sidebar-header .actions { display: flex; gap: 4px; }
  #sidebar-header .actions button {
    background: none; border: none; color: var(--text-dim);
    cursor: pointer; font-size: 14px; padding: 2px; line-height: 1;
    border-radius: var(--radius-sm);
  }
  #sidebar-header .actions button:hover { color: var(--text); background: var(--hover-bg); }
  #file-tree { padding: 4px 0; flex: 1; overflow-y: auto; }
  .tree-item {
    display: flex; align-items: center;
    padding: 3px 8px 3px 12px; cursor: pointer;
    color: var(--text-dim); font-size: 13px;
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  }
  .tree-item:hover { background: var(--hover-bg); color: var(--text); }
  .tree-item.active { background: var(--active-bg); color: #fff; }
  .tree-item .icon { margin-right: 6px; font-size: 12px; flex-shrink: 0; }
  .tree-item.directory { font-weight: 500; }
  .tree-item .children { display: none; }
  .tree-item.expanded > .children { display: block; }
  .tree-item .dirty-dot { color: var(--unsaved); font-size: 10px; margin-left: 4px; }

  /* ── Resize handle (sidebar) ── */
  #sidebar-resize {
    width: 4px; cursor: col-resize; background: transparent;
    flex-shrink: 0; position: relative; z-index: 10;
  }
  #sidebar-resize:hover, #sidebar-resize.active { background: var(--accent); }

  /* ── Center: editor + tabs + preview + console ── */
  #center {
    flex: 1; display: flex; flex-direction: column;
    min-width: 300px; background: var(--bg);
    overflow: hidden;
  }

  /* Tab bar */
  #tabbar {
    display: flex; align-items: center;
    background: var(--header-bg); border-bottom: 1px solid var(--border);
    height: 32px; flex-shrink: 0;
    padding: 0 8px; gap: 0;
  }
  .tab {
    display: flex; align-items: center; gap: 6px;
    padding: 4px 14px; font-size: 12px; color: var(--text-dim);
    cursor: pointer; border-bottom: 2px solid transparent;
    height: 100%; user-select: none;
  }
  .tab:hover { color: var(--text); }
  .tab.active { color: var(--text); border-bottom-color: var(--accent); }
  .tab .close { font-size: 10px; color: var(--text-dim); margin-left: 4px; }
  .tab .close:hover { color: var(--text); }

  /* Editor pane */
  #editor-pane { flex: 1; display: flex; flex-direction: column; min-height: 100px; position: relative; }
  #editor-header {
    display: flex; align-items: center; justify-content: space-between;
    padding: 2px 12px; background: var(--header-bg);
    border-bottom: 1px solid var(--border); font-size: 12px; color: var(--text-muted);
    flex-shrink: 0; height: 28px;
  }
  #editor-header .filename { font-weight: 600; color: var(--text); }
  #editor-header .unsaved { color: var(--unsaved); font-size: 11px; margin-left: 8px; }
  #editor-header .editor-actions { display: flex; gap: 4px; }
  #editor-header .editor-actions button {
    background: none; border: none; color: var(--text-dim);
    cursor: pointer; font-size: 12px; padding: 2px 6px; border-radius: var(--radius-sm);
  }
  #editor-header .editor-actions button:hover { color: var(--text); background: var(--hover-bg); }
  #editor-container { flex: 1; position: relative; overflow: hidden; }
  #editor-container textarea {
    position: absolute; top: 0; left: 0; width: 100%; height: 100%;
    background: var(--bg); color: var(--text); border: none;
    padding: 16px 20px;
    font-family: var(--font-mono); font-size: 13px; line-height: 1.6;
    tab-size: 4; resize: none; outline: none;
    overflow-y: auto;
  }
  #editor-container .line-numbers {
    position: absolute; top: 0; left: 0; width: 48px; height: 100%;
    background: var(--sidebar-bg); border-right: 1px solid var(--border);
    padding: 16px 0; overflow: hidden;
    font-family: var(--font-mono); font-size: 13px; line-height: 1.6;
    text-align: right; color: var(--text-dim);
    user-select: none;
  }
  #editor-container .line-numbers span {
    display: block; padding: 0 8px;
  }
  /* CodeMirror (same viewer as the YAML config editor) — fill the pane and
     match the dark theme so syntax highlighting stays readable. */
  #editor-container .CodeMirror {
    position: absolute; top: 0; left: 0; right: 0; bottom: 0; height: auto;
    background: var(--bg); color: var(--text);
    font-family: var(--font-mono); font-size: 13px; line-height: 1.6;
  }
  #editor-container .CodeMirror-gutters {
    background: var(--sidebar-bg); border-right: 1px solid var(--border);
  }
  #editor-container .CodeMirror-linenumber { color: var(--text-dim); }
  #editor-container .cm-keyword { color: #c586c0; }
  #editor-container .cm-string, #editor-container .cm-string-2 { color: #ce9178; }
  #editor-container .cm-comment { color: #6a9955; }
  #editor-container .cm-number { color: #b5cea8; }
  #editor-container .cm-def, #editor-container .cm-variable-2 { color: #dcdcaa; }
  #editor-container .cm-property, #editor-container .cm-attribute { color: #9cdcfe; }
  #editor-container .cm-tag { color: #569cd6; }
  #editor-container .cm-atom { color: #b5cea8; }
  #editor-container .cm-builtin { color: #4ec9b0; }

  /* ── Selection / active line: the stock CodeMirror light-grey selection
     washes out multi-colour syntax text on a dark background. Use a deep,
     saturated blue that keeps every token colour readable. ── */
  #editor-container .CodeMirror-selected { background: #264f78 !important; }
  #editor-container .CodeMirror-focused .CodeMirror-selected { background: #2f6aa8 !important; }
  #editor-container .CodeMirror-line::selection,
  #editor-container .CodeMirror-line > span::selection,
  #editor-container .CodeMirror-line > span > span::selection {
    background: #2f6aa8; color: inherit;
  }
  #editor-container .CodeMirror-activeline-background { background: rgba(255,255,255,0.04); }
  #editor-container .CodeMirror-cursor { border-left: 2px solid #f0f0f0; }

  /* ── Error / warning line marks ──
     Deliberately NOT a bright fill: a strong left bar + a soft tinted
     background keeps the syntax colours underneath fully legible. ── */
  #editor-container .cm-error-line {
    background: rgba(241, 76, 76, 0.13) !important;
    box-shadow: inset 3px 0 0 0 #f14c4c;
  }
  #editor-container .cm-warning-line {
    background: rgba(204, 167, 0, 0.12) !important;
    box-shadow: inset 3px 0 0 0 #cca700;
  }
  #editor-container .cm-error-line .CodeMirror-linenumber,
  #editor-container .CodeMirror-gutters .CodeMirror-linenumber.cm-error-ln {
    color: #ff8a8a; font-weight: 700;
  }
  #editor-container .CodeMirror-gutter-wrapper .cm-error-gutter {
    color: #ff6b6b; font-weight: 700; padding-right: 4px; cursor: pointer;
  }
  #editor-container .cm-error-line .CodeMirror-text,
  #editor-container .cm-error-line span { text-shadow: none; }

  /* ── Problems panel ── */
  #problems-pane {
    max-height: 180px; min-height: 28px;
    background: #1a1a1a; border-top: 1px solid var(--border);
    display: flex; flex-direction: column; flex-shrink: 0;
  }
  #problems-pane.collapsed #problems-list { display: none; }
  #problems-header {
    display: flex; align-items: center; justify-content: space-between;
    padding: 0 12px; height: 26px; background: var(--header-bg);
    border-bottom: 1px solid var(--border); font-size: 12px; color: var(--text-muted);
    flex-shrink: 0;
  }
  #problems-header .count { color: var(--error); font-weight: 600; }
  #problems-header .count.zero { color: var(--text-dim); font-weight: 400; }
  #problems-header .actions { display: flex; gap: 6px; align-items: center; }
  #problems-header button {
    background: none; border: none; color: var(--text-dim); cursor: pointer; font-size: 11px;
    padding: 2px 6px; border-radius: var(--radius-sm);
  }
  #problems-header button:hover { color: var(--text); background: var(--hover-bg); }
  #problems-list { overflow-y: auto; font-family: var(--font-mono); font-size: 12px; }
  .problem-row {
    display: flex; gap: 8px; align-items: baseline;
    padding: 3px 12px; cursor: pointer; border-left: 3px solid transparent;
  }
  .problem-row:hover { background: var(--hover-bg); }
  .problem-row.error { border-left-color: var(--error); }
  .problem-row.warn { border-left-color: var(--warning); }
  .problem-row.log { border-left-color: var(--border-light); }
  .problem-row .ico { flex-shrink: 0; }
  .problem-row .loc { color: var(--text-dim); flex-shrink: 0; min-width: 52px; }
  .problem-row .msg { color: var(--text); white-space: pre-wrap; word-break: break-word; }
  .problem-row .count-badge {
    margin-left: auto; color: var(--text-dim); font-size: 10px;
    background: var(--active-bg); border-radius: 8px; padding: 0 6px; flex-shrink: 0;
  }

  /* ── Split diff view (before | after) ── */
  #editor-row { display: flex; flex: 1 1 auto; min-height: 0; overflow: hidden; }
  #editor-row > #editor-pane { flex: 1 1 50%; min-width: 240px; }
  #split-diff {
    display: none; flex-direction: column; flex: 1 1 50%;
    min-width: 320px; background: var(--bg);
    border-left: 1px solid var(--border);
  }
  #split-diff.active { display: flex; }
  #split-diff-header {
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    padding: 0 12px; height: 28px; background: var(--header-bg);
    border-bottom: 1px solid var(--border); font-size: 12px; color: var(--text-muted);
    flex-shrink: 0;
  }
  #split-diff-header .actions { display: flex; gap: 6px; }
  #split-diff-header button {
    background: none; border: 1px solid var(--border-light); color: var(--text);
    cursor: pointer; font-size: 11px; padding: 2px 8px; border-radius: var(--radius-sm);
  }
  #split-diff-header button:hover { background: var(--hover-bg); }
  #split-diff-header button.primary { background: var(--accent); border-color: var(--accent); color: #fff; }
  #split-diff-body { flex: 1; overflow: auto; font-family: var(--font-mono); font-size: 12px; }
  .sd-row { display: flex; line-height: 1.5; }
  .sd-cell { flex: 1 1 50%; white-space: pre-wrap; word-break: break-word; padding: 0 6px; }
  .sd-cell.left { border-right: 1px solid var(--border); }
  .sd-ln { display: inline-block; width: 38px; color: var(--text-dim); text-align: right;
           padding-right: 8px; user-select: none; }
  .sd-row.add .sd-cell.right { background: rgba(78,201,78,0.14); }
  .sd-row.remove .sd-cell.left { background: rgba(241,76,76,0.14); }
  .sd-row.change .sd-cell.left { background: rgba(241,76,76,0.12); }
  .sd-row.change .sd-cell.right { background: rgba(78,201,78,0.14); }
  .sd-row.context { color: var(--text-dim); }
  .sd-empty { color: var(--text-dim); padding: 12px; }

  /* Preview pane */
  #preview-pane {
    display: none; flex: 1; flex-direction: column;
    background: var(--bg); border-top: 1px solid var(--border);
    min-height: 100px;
  }
  #preview-pane.active { display: flex; }
  #preview-header {
    display: flex; align-items: center; justify-content: space-between;
    padding: 2px 12px; background: var(--header-bg);
    border-bottom: 1px solid var(--border); font-size: 12px; color: var(--text-muted);
    flex-shrink: 0; height: 28px;
  }
  #preview-frame {
    flex: 1 1 auto;
    width: 100%;
    min-height: 120px;
    height: 100%;
    border: none;
    background: #fff;
    outline: none;
  }
  #preview-pane.active { display: flex; min-height: 120px; }

  /* Console pane */
  #console-pane {
    height: 150px; min-height: 60px; max-height: 400px;
    background: #1a1a1a; border-top: 1px solid var(--border);
    display: flex; flex-direction: column; flex-shrink: 0;
  }
  #console-header {
    display: flex; align-items: center; justify-content: space-between;
    padding: 2px 12px; background: var(--header-bg);
    border-bottom: 1px solid var(--border); font-size: 12px; color: var(--text-muted);
    flex-shrink: 0; height: 28px;
  }
  #console-header .console-title { display: flex; align-items: center; gap: 6px; }
  #console-header .console-actions { display: flex; gap: 4px; }
  #console-header button {
    background: none; border: none; color: var(--text-dim);
    cursor: pointer; font-size: 11px; padding: 2px 8px; border-radius: var(--radius-sm);
  }
  #console-header button:hover { color: var(--text); background: var(--hover-bg); }
  #console-header button.primary { background: var(--accent); color: #fff; }
  #console-header button.primary:hover { background: var(--accent-hover); }
  #console-output {
    flex: 1; overflow-y: auto; padding: 8px 12px;
    font-family: var(--font-mono); font-size: 12px; line-height: 1.5;
    white-space: pre-wrap; word-break: break-all;
    color: #b0b0b0;
  }
  #console-output .timestamp { color: var(--text-dim); font-size: 10px; }
  #console-output .stdout { color: #b0b0b0; }
  #console-output .stderr { color: var(--error); }
  #console-output .exit-code { color: var(--text-dim); font-size: 11px; }
  #console-output .exit-code.success { color: var(--success); }
  #console-output .exit-code.fail { color: var(--error); }

  /* ── Resize handle (console) ── */
  #console-resize {
    height: 4px; cursor: row-resize; background: transparent;
    flex-shrink: 0; position: relative; z-index: 10;
  }
  #console-resize:hover, #console-resize.active { background: var(--accent); }

  /* ── Chat pane ── */
  #chat-pane {
    width: 320px; min-width: 240px; max-width: 600px;
    background: var(--sidebar-bg); border-left: 1px solid var(--border);
    display: flex; flex-direction: column; flex-shrink: 0;
  }
  #chat-header {
    display: flex; align-items: center; justify-content: space-between;
    padding: 8px 12px; font-size: 11px; font-weight: 600;
    color: var(--text-dim); text-transform: uppercase; letter-spacing: 0.5px;
    border-bottom: 1px solid var(--border);
  }
  #chat-header .actions { display: flex; gap: 4px; }
  #chat-header .actions button {
    background: none; border: none; color: var(--text-dim);
    cursor: pointer; font-size: 14px; padding: 2px; line-height: 1;
    border-radius: var(--radius-sm);
  }
  #chat-header .actions button:hover { color: var(--text); background: var(--hover-bg); }
  #chat-messages {
    flex: 1; overflow-y: auto; padding: 12px;
    display: flex; flex-direction: column; gap: 12px;
  }
  .chat-msg { display: flex; flex-direction: column; gap: 4px; }
  .chat-msg .role { font-size: 10px; font-weight: 600; color: var(--text-dim); text-transform: uppercase; }
  .chat-msg .content { font-size: 13px; line-height: 1.5; color: var(--text); white-space: pre-wrap; }
  .chat-msg .content code {
    background: var(--header-bg); padding: 1px 4px; border-radius: var(--radius-sm);
    font-family: var(--font-mono); font-size: 12px;
  }
  .chat-msg .content pre {
    background: var(--bg); padding: 8px 12px; border-radius: var(--radius);
    overflow-x: auto; margin: 4px 0;
  }
  .chat-msg .actions { display: flex; gap: 6px; margin-top: 4px; }
  .chat-msg .actions button {
    background: var(--header-bg); border: 1px solid var(--border);
    color: var(--text-dim); padding: 2px 8px; border-radius: var(--radius-sm);
    cursor: pointer; font-size: 11px;
  }
  .chat-msg .actions button:hover { background: var(--hover-bg); color: var(--text); }
  #chat-input-area {
    display: flex; gap: 8px; padding: 8px 12px;
    border-top: 1px solid var(--border);
  }
  #chat-input {
    flex: 1; background: var(--bg); border: 1px solid var(--border);
    color: var(--text); padding: 10px 12px; border-radius: var(--radius);
    font-family: var(--font-ui); font-size: 13px; resize: none;
    outline: none; min-height: 120px; max-height: 240px;
    line-height: 1.5;
  }
  #chat-input:focus { border-color: var(--accent); }
  #chat-send {
    background: var(--accent); border: none; color: #fff;
    padding: 6px 14px; border-radius: var(--radius);
    cursor: pointer; font-size: 13px; align-self: flex-end;
  }
  #chat-send:hover { background: var(--accent-hover); }
  #chat-send:disabled { opacity: 0.5; cursor: default; }
  #chat-send.stop { background: var(--error); }
  #chat-send.stop:hover { background: #d43b3b; }
  /* "Thinking…" indicator while the model is working */
  .chat-msg.thinking .content { display: flex; align-items: center; gap: 4px; }
  .chat-msg.thinking .dot {
    display: inline-block; width: 6px; height: 6px; border-radius: 50%;
    background: var(--text-dim); animation: thinking-blink 1.2s infinite ease-in-out;
  }
  .chat-msg.thinking .dot:nth-child(2) { animation-delay: 0.2s; }
  .chat-msg.thinking .dot:nth-child(3) { animation-delay: 0.4s; }
  @keyframes thinking-blink { 0%, 80%, 100% { opacity: 0.2; } 40% { opacity: 1; } }

  /* ── Resize handle (chat) ── */
  #chat-resize {
    width: 4px; cursor: col-resize; background: transparent;
    flex-shrink: 0; position: relative; z-index: 10;
  }
  #chat-resize:hover, #chat-resize.active { background: var(--accent); }

  /* ── Collapsible panes ── */
  #sidebar.collapsed, #chat-pane.collapsed {
    width: 0 !important; min-width: 0 !important; max-width: 0 !important;
    border: none !important; overflow: hidden !important;
  }
  #console-pane.collapsed {
    height: 0 !important; min-height: 0 !important; max-height: 0 !important;
    border: none !important; overflow: hidden !important;
  }
  .pane-toggle { background: none; border: none; color: var(--text-dim); cursor: pointer; font-size: 13px; padding: 2px; line-height: 1; border-radius: var(--radius-sm); }
  .pane-toggle:hover { color: var(--text); background: var(--hover-bg); }

  /* ═══════════════════════════════════════════════════════════════════════
     Status Bar
     ═══════════════════════════════════════════════════════════════════════ */
  #statusbar {
    display: flex; align-items: center;
    height: var(--statusbar-height); padding: 0 12px;
    background: var(--accent); color: #fff;
    font-size: 11px; flex-shrink: 0;
    gap: 16px; user-select: none;
  }
  #statusbar .left { display: flex; gap: 12px; align-items: center; }
  #statusbar .right { margin-left: auto; display: flex; gap: 12px; align-items: center; }
  #statusbar .segment { display: flex; align-items: center; gap: 4px; }
  #statusbar .dirty { color: rgba(255,255,255,0.8); }

  /* ═══════════════════════════════════════════════════════════════════════
     Modal / Overlay
     ═══════════════════════════════════════════════════════════════════════ */
  .modal-overlay {
    position: fixed; top: 0; left: 0; width: 100%; height: 100%;
    background: rgba(0,0,0,0.6); z-index: 2000;
    display: none; align-items: center; justify-content: center;
  }
  .modal-overlay.open { display: flex; }
  .modal {
    background: var(--sidebar-bg); border: 1px solid var(--border);
    border-radius: 8px; padding: 24px; min-width: 400px;
    max-width: 600px; box-shadow: 0 16px 48px rgba(0,0,0,0.5);
  }
  .modal h2 { font-size: 16px; font-weight: 600; margin-bottom: 16px; }
  .modal label { display: block; font-size: 12px; color: var(--text-dim); margin-bottom: 4px; }
  .modal input, .modal select, .modal textarea {
    width: 100%; background: var(--bg); border: 1px solid var(--border);
    color: var(--text); padding: 6px 10px; border-radius: var(--radius);
    font-size: 13px; margin-bottom: 12px;
  }
  .modal input:focus, .modal select:focus, .modal textarea:focus { border-color: var(--accent); outline: none; }
  .modal .buttons { display: flex; gap: 8px; justify-content: flex-end; margin-top: 8px; }
  .modal .buttons button {
    padding: 6px 16px; border-radius: var(--radius); cursor: pointer;
    font-size: 13px; border: 1px solid var(--border); background: var(--header-bg);
    color: var(--text);
  }
  .modal .buttons button:hover { background: var(--hover-bg); }
  .modal .buttons button.primary { background: var(--accent); color: #fff; border-color: var(--accent); }
  .modal .buttons button.primary:hover { background: var(--accent-hover); }

  /* ═══════════════════════════════════════════════════════════════════════
     Version History Panel
     ═══════════════════════════════════════════════════════════════════════ */
  #version-panel {
    position: fixed; top: var(--toolbar-height); right: 0; bottom: var(--statusbar-height);
    width: 360px; background: var(--sidebar-bg); border-left: 1px solid var(--border);
    z-index: 500; display: none; flex-direction: column;
    box-shadow: -4px 0 16px rgba(0,0,0,0.3);
  }
  #version-panel.open { display: flex; }
  #version-panel-header {
    display: flex; align-items: center; justify-content: space-between;
    padding: 12px; border-bottom: 1px solid var(--border);
  }
  #version-panel-header h3 { font-size: 14px; font-weight: 600; }
  #version-panel-header button {
    background: none; border: none; color: var(--text-dim);
    cursor: pointer; font-size: 18px; padding: 2px;
  }
  #version-panel-header button:hover { color: var(--text); }
  #version-list { flex: 1; overflow-y: auto; padding: 8px; }
  .version-item {
    display: flex; align-items: center; justify-content: space-between;
    padding: 8px 12px; border-radius: var(--radius); cursor: pointer;
    margin-bottom: 4px;
  }
  .version-item:hover { background: var(--hover-bg); }
  .version-item.active { background: var(--active-bg); }
  .version-item .info { display: flex; flex-direction: column; gap: 2px; }
  .version-item .time { font-size: 11px; color: var(--text-dim); }
  .version-item .label { font-size: 12px; color: var(--text); }
  .version-item .actions { display: flex; gap: 4px; }
  .version-item .actions button {
    background: none; border: none; color: var(--text-dim);
    cursor: pointer; font-size: 12px; padding: 2px 4px;
  }
  .version-item .actions button:hover { color: var(--text); }

  /* ═══════════════════════════════════════════════════════════════════════
     Settings Panel
     ═══════════════════════════════════════════════════════════════════════ */
  #settings-panel {
    position: fixed; top: var(--toolbar-height); right: 0; bottom: var(--statusbar-height);
    width: 360px; background: var(--sidebar-bg); border-left: 1px solid var(--border);
    z-index: 500; display: none; flex-direction: column;
    box-shadow: -4px 0 16px rgba(0,0,0,0.3);
  }
  #settings-panel.open { display: flex; }
  #settings-panel-header {
    display: flex; align-items: center; justify-content: space-between;
    padding: 12px; border-bottom: 1px solid var(--border);
  }
  #settings-panel-header h3 { font-size: 14px; font-weight: 600; }
  #settings-panel-header button {
    background: none; border: none; color: var(--text-dim);
    cursor: pointer; font-size: 18px; padding: 2px;
  }
  #settings-panel-header button:hover { color: var(--text); }
  #settings-body { flex: 1; overflow-y: auto; padding: 12px; }
  .setting-group { margin-bottom: 16px; }
  .setting-group h4 { font-size: 12px; color: var(--text-dim); text-transform: uppercase; letter-spacing: 0.5px; margin-bottom: 8px; }
  .setting-row { display: flex; align-items: center; justify-content: space-between; padding: 6px 0; }
  .setting-row label { font-size: 13px; color: var(--text); }
  .setting-row input[type="number"] { width: 60px; background: var(--bg); border: 1px solid var(--border); color: var(--text); padding: 2px 6px; border-radius: var(--radius-sm); font-size: 12px; text-align: center; }
  .setting-row select { background: var(--bg); border: 1px solid var(--border); color: var(--text); padding: 2px 6px; border-radius: var(--radius-sm); font-size: 12px; }
  .setting-row input[type="checkbox"] { accent-color: var(--accent); }

  /* ═══════════════════════════════════════════════════════════════════════
     Scrollbar
     ═══════════════════════════════════════════════════════════════════════ */
  ::-webkit-scrollbar { width: 8px; height: 8px; }
  ::-webkit-scrollbar-track { background: var(--sidebar-bg); }
  ::-webkit-scrollbar-thumb { background: #424242; border-radius: 4px; }
  ::-webkit-scrollbar-thumb:hover { background: #555; }

  /* ═══════════════════════════════════════════════════════════════════════
     Toast notifications
     ═══════════════════════════════════════════════════════════════════════ */
  #toast-container {
    position: fixed; bottom: calc(var(--statusbar-height) + 16px); right: 16px;
    z-index: 3000; display: flex; flex-direction: column; gap: 8px;
  }
  .toast {
    padding: 10px 16px; border-radius: var(--radius);
    font-size: 13px; color: #fff;
    box-shadow: 0 4px 12px rgba(0,0,0,0.3);
    animation: toast-in 0.2s ease-out;
    max-width: 360px;
  }
  .toast.info { background: var(--accent); }
  .toast.success { background: var(--success); }
  .toast.error { background: var(--error); }
  .toast.warning { background: var(--warning); color: #333; }
  @keyframes toast-in { from { opacity: 0; transform: translateY(8px); } to { opacity: 1; transform: translateY(0); } }

  /* ═══════════════════════════════════════════════════════════════════════
     Diff view
     ═══════════════════════════════════════════════════════════════════════ */
  #diff-view {
    display: none; flex: 1; flex-direction: column;
    background: var(--bg); overflow-y: auto;
  }
  #diff-view.active { display: flex; }
  #diff-view pre {
    padding: 16px 20px; font-family: var(--font-mono); font-size: 13px; line-height: 1.6;
    white-space: pre-wrap; word-break: break-all;
  }
  #diff-view .diff-add { background: rgba(78,201,78,0.15); color: #4ec94e; }
  #diff-view .diff-remove { background: rgba(241,76,76,0.15); color: #f14c4c; }
  #diff-view .diff-header { color: var(--text-dim); font-weight: 600; }

  /* ═══════════════════════════════════════════════════════════════════════
     DESIGN LAYER — "midnight + aurora"
     ═══════════════════════════════════════════════════════════════════════ */
  body { -webkit-font-smoothing: antialiased; letter-spacing: 0.1px; }

  .ic {
    width: 16px; height: 16px; flex-shrink: 0; display: inline-block;
    fill: none; stroke: currentColor; stroke-width: 1.7;
    stroke-linecap: round; stroke-linejoin: round; vertical-align: -3px;
  }
  .ic.caret { width: 12px; height: 12px; opacity: 0.6; margin-left: 1px; }
  .pane-title { display: inline-flex; align-items: center; gap: 7px; }

  /* ── Top bar ── */
  #topbar {
    height: var(--toolbar-height); padding: 0 14px; gap: 6px;
    background: linear-gradient(180deg, var(--toolbar-bg), var(--bg-2));
    border-bottom: 1px solid var(--border); position: relative;
  }
  #topbar::after {
    content: ""; position: absolute; left: 0; right: 0; bottom: -1px; height: 1px;
    background: linear-gradient(90deg, transparent, rgba(124,92,255,.65), rgba(34,211,238,.55), transparent);
    opacity: .75; pointer-events: none;
  }
  #topbar .spacer { flex: 1 1 auto; }
  #topbar .brand { margin-right: 10px; gap: 9px; font-weight: 700; color: var(--text); letter-spacing: .3px; }
  #topbar .brand .logo {
    width: 26px; height: 26px; border-radius: 7px; display: grid; place-items: center;
    background: var(--grad); color: #fff; box-shadow: 0 3px 12px rgba(124,92,255,.45);
  }
  #topbar .brand .logo .ic { width: 15px; height: 15px; stroke-width: 2.2; }
  #topbar .brand .brand-name { font-size: 14px; }
  #topbar .separator {
    width: 1px; height: 18px; margin: 0 6px; background: var(--border-light); opacity: .7;
  }
  .tb-btn {
    height: 30px; padding: 0 9px; gap: 6px; border-radius: 7px;
    color: var(--text-dim); font-size: 12px; font-weight: 500;
    transition: background .12s, color .12s, transform .08s;
  }
  .tb-btn.icon-only { padding: 0 7px; }
  .tb-btn .label { font-size: 12px; }
  .tb-btn .ic { width: 15px; height: 15px; opacity: .9; }
  .tb-btn:hover { background: rgba(255,255,255,.06); color: var(--text); border-color: transparent; }
  html[data-theme="light"] .tb-btn:hover { background: rgba(20,30,60,.06); }
  .tb-btn:active { transform: translateY(1px); }
  .tb-btn:disabled { opacity: .32; }
  .tb-btn.primary {
    background: var(--grad); color: #fff; border-color: transparent; padding: 0 13px;
    box-shadow: 0 3px 14px rgba(124,92,255,.38); font-weight: 600;
  }
  .tb-btn.primary:hover { filter: brightness(1.12); background: var(--grad); color: #fff; }
  .tb-btn.danger { color: var(--error); }

  /* ── Dropdown menus ── */
  .tb-dropdown-menu {
    background: var(--elev); border: 1px solid var(--border-light);
    border-radius: 11px; padding: 6px; min-width: 214px;
    box-shadow: var(--shadow-2); margin-top: 4px;
  }
  .tb-dropdown-item {
    padding: 7px 10px; gap: 9px; border-radius: 7px; font-size: 12.5px; color: var(--text);
  }
  .tb-dropdown-item .ic { width: 15px; height: 15px; color: var(--text-dim); }
  .tb-dropdown-item:hover { background: var(--accent-soft); color: #fff; }
  html[data-theme="light"] .tb-dropdown-item:hover { color: var(--accent); }
  .tb-dropdown-item:hover .ic { color: var(--accent-2); }
  .tb-dropdown-item.accent { color: var(--accent-2); }
  .tb-dropdown-item.accent .ic { color: var(--accent-2); }
  .tb-dropdown-item .shortcut { font-size: 10.5px; }

  /* ── Sidebar / explorer ── */
  #sidebar { background: var(--sidebar-bg); border-right: 1px solid var(--border); }
  #sidebar-header {
    height: 36px; padding: 0 12px; background: transparent;
    font-size: 10.5px; letter-spacing: .9px; color: var(--text-muted);
    border-bottom: 1px solid var(--border);
  }
  #sidebar-header .actions { gap: 2px; }
  #sidebar-header .actions button {
    width: 22px; height: 22px; display: grid; place-items: center; border-radius: 6px;
  }
  #sidebar-header .actions .ic { width: 14px; height: 14px; }
  #file-tree { padding: 6px 0; }
  .tree-item {
    margin: 1px 6px; padding-top: 4px; padding-bottom: 4px; border-radius: 6px;
    font-size: 12.5px; color: var(--text-dim); gap: 0;
  }
  .tree-item .icon { display: inline-flex; align-items: center; margin-right: 7px; }
  .tree-item .icon .ic { width: 14px; height: 14px; color: var(--text-muted); }
  .tree-item.directory .icon .ic { color: var(--accent-2); }
  .tree-item:hover { background: var(--hover-bg); color: var(--text); }
  .tree-item.active {
    background: var(--accent-soft); color: #fff; font-weight: 500;
    box-shadow: inset 2px 0 0 var(--accent);
  }
  html[data-theme="light"] .tree-item.active { color: var(--accent); }
  .tree-item.active .icon .ic { color: var(--accent-2); }
  #sidebar-resize:hover, #sidebar-resize.active,
  #chat-resize:hover, #chat-resize.active,
  #console-resize:hover, #console-resize.active { background: var(--accent); }

  /* ── Tabs ── */
  #tabbar { background: var(--bg-2); height: 36px; padding: 0 10px; gap: 2px; border-bottom: 1px solid var(--border); }
  .tab {
    gap: 7px; padding: 0 13px; font-size: 12px; font-weight: 600;
    color: var(--text-muted); border-bottom: 2px solid transparent;
  }
  .tab .ic { width: 14px; height: 14px; }
  .tab:hover { color: var(--text); }
  .tab.active { color: #fff; border-bottom-color: var(--accent); }
  html[data-theme="light"] .tab.active { color: var(--accent); }
  .tab.active .ic { color: var(--accent-2); }

  /* ── Editor ── */
  #editor-header { height: 32px; padding: 0 14px; background: var(--bg-2); color: var(--text-muted); }
  #editor-header .filename { font-weight: 600; color: var(--text); font-family: var(--font-mono); font-size: 12px; }
  #editor-header .editor-actions button { width: 24px; height: 24px; display: grid; place-items: center; border-radius: 6px; }
  #editor-container .CodeMirror { background: var(--bg); color: #dfe4f0; }
  #editor-container .CodeMirror-gutters { background: var(--bg); border-right: 1px solid var(--border); }
  #editor-container .CodeMirror-linenumber { color: #4a5267; }
  #editor-container .CodeMirror-activeline-background { background: rgba(255,255,255,.035); }
  html[data-theme="light"] #editor-container .CodeMirror-activeline-background { background: rgba(20,30,60,.04); }
  #editor-container .CodeMirror-cursor { border-left: 2px solid var(--accent-2); }
  /* syntax palette */
  #editor-container .cm-keyword { color: #c792ea; }
  #editor-container .cm-string, #editor-container .cm-string-2 { color: #c3e88d; }
  #editor-container .cm-comment { color: #5f6b85; font-style: italic; }
  #editor-container .cm-number { color: #f78c6c; }
  #editor-container .cm-def, #editor-container .cm-variable-2 { color: #82aaff; }
  #editor-container .cm-property, #editor-container .cm-attribute { color: #7fdbca; }
  #editor-container .cm-tag { color: #f07178; }
  #editor-container .cm-atom { color: #f78c6c; }
  #editor-container .cm-builtin { color: #ffcb6b; }
  #editor-container .cm-operator { color: #89ddff; }
  #editor-container .cm-qualifier { color: #ffcb6b; }
  #editor-container .cm-meta { color: #89ddff; }
  #editor-container .cm-variable { color: #dfe4f0; }
  html[data-theme="light"] #editor-container .CodeMirror { color: #24292f; }
  html[data-theme="light"] #editor-container .cm-keyword { color: #8250df; }
  html[data-theme="light"] #editor-container .cm-string { color: #0a7d33; }
  html[data-theme="light"] #editor-container .cm-comment { color: #6e7781; }
  html[data-theme="light"] #editor-container .cm-number { color: #b35900; }
  html[data-theme="light"] #editor-container .cm-def { color: #0550ae; }
  html[data-theme="light"] #editor-container .cm-property { color: #0b7285; }
  html[data-theme="light"] #editor-container .cm-tag { color: #b3145a; }
  html[data-theme="light"] #editor-container .cm-builtin { color: #953800; }

  /* ── Problems ── */
  #problems-pane { background: var(--inset); border-top: 1px solid var(--border); max-height: 190px; }
  #problems-header, #console-header, #preview-header, #split-diff-header {
    height: 30px; background: var(--header-bg); border-bottom: 1px solid var(--border);
    font-size: 11px; letter-spacing: .6px; text-transform: uppercase; color: var(--text-muted);
    padding: 0 12px;
  }
  #problems-header .count {
    background: rgba(255,107,107,.16); color: var(--error); border-radius: 9px;
    padding: 1px 7px; font-size: 10.5px; letter-spacing: 0; text-transform: none;
  }
  #problems-header .count.zero { background: var(--active-bg); color: var(--text-muted); }
  #problems-header .actions { gap: 4px; }
  #problems-header button, #console-header button {
    display: inline-flex; align-items: center; gap: 5px; height: 22px; padding: 0 8px;
    border-radius: 6px; font-size: 11px; text-transform: none; letter-spacing: 0;
  }
  #problems-header button .ic, #console-header button .ic { width: 13px; height: 13px; }
  #problems-header .fix-btn {
    background: var(--accent-soft); color: var(--accent-2); font-weight: 600;
  }
  #problems-header .fix-btn:hover { background: rgba(124,92,255,.28); color: #fff; }
  .problem-row { padding: 4px 12px; border-left-width: 2px; font-size: 12px; }
  .problem-row .ico .ic { width: 13px; height: 13px; }
  .problem-row.error .ico { color: var(--error); }
  .problem-row.warn .ico { color: var(--warning); }
  .problem-row.log .ico { color: var(--text-muted); }
  .problem-row .loc { color: var(--accent-2); min-width: 46px; }
  .problem-row .count-badge { background: var(--active-bg); }

  /* ── Split diff ── */
  #split-diff { border-left: 1px solid var(--border); background: var(--bg); }
  #split-diff-header { text-transform: none; letter-spacing: 0; font-size: 12px; }
  #split-diff-header .actions { gap: 6px; }
  #split-diff-header button {
    height: 22px; padding: 0 10px; border-radius: 6px; font-size: 11px;
    text-transform: none; letter-spacing: 0; border: 1px solid var(--border-light);
  }
  #split-diff-header button.primary { background: var(--grad); border-color: transparent; box-shadow: 0 2px 10px rgba(124,92,255,.35); }
  .sd-row.add .sd-cell.right { background: rgba(61,220,151,.13); }
  .sd-row.remove .sd-cell.left, .sd-row.change .sd-cell.left { background: rgba(255,107,107,.12); }
  .sd-row.change .sd-cell.right { background: rgba(61,220,151,.13); }
  .sd-ln { color: #4a5267; width: 34px; }

  /* ── Preview ── */
  #preview-pane { background: var(--bg); border-top: 1px solid var(--border); }
  #preview-frame { background: #fff; }

  /* ── Console ── */
  #console-pane { background: var(--inset); border-top: 1px solid var(--border); }
  #console-output { color: #aab3c8; font-size: 12px; padding: 10px 14px; }
  #console-output .stdout { color: #aab3c8; }
  #console-output .stderr { color: var(--error); }
  #console-header button.primary { background: var(--grad); color: #fff; box-shadow: 0 2px 10px rgba(124,92,255,.35); }
  #console-header button.primary:hover { filter: brightness(1.12); background: var(--grad); }

  /* ── Chat ── */
  #chat-pane { background: var(--sidebar-bg); border-left: 1px solid var(--border); }
  #chat-header {
    height: 36px; padding: 0 12px; background: transparent;
    font-size: 10.5px; letter-spacing: .9px; color: var(--text-muted);
    border-bottom: 1px solid var(--border);
  }
  #chat-header .actions button, #chat-header .actions .pane-toggle {
    width: 22px; height: 22px; display: grid; place-items: center; border-radius: 6px;
  }
  #chat-header .ic { width: 14px; height: 14px; }
  #chat-messages { padding: 14px 12px; gap: 14px; }
  .chat-msg { gap: 5px; }
  .chat-msg .role {
    font-size: 9.5px; letter-spacing: 1px; color: var(--text-muted); font-weight: 700;
    display: inline-flex; align-items: center; gap: 5px;
  }
  .chat-msg .content {
    background: var(--elev); border: 1px solid var(--border); border-radius: 10px;
    padding: 9px 12px; font-size: 12.5px; line-height: 1.55; color: var(--text);
  }
  .chat-msg.user .content {
    background: linear-gradient(135deg, rgba(124,92,255,.22), rgba(34,211,238,.10));
    border-color: rgba(124,92,255,.35);
  }
  .chat-msg.user .role { color: var(--accent-2); }
  .chat-msg.error .content { border-color: rgba(255,107,107,.4); background: rgba(255,107,107,.08); }
  .chat-msg.error .role { color: var(--error); }
  .chat-msg.system .content { background: transparent; border-style: dashed; color: var(--text-dim); }
  .chat-msg.thinking .content { background: transparent; border: none; padding-left: 2px; }
  .chat-msg .actions button {
    display: inline-flex; align-items: center; gap: 5px; height: 24px; padding: 0 9px;
    border-radius: 7px; background: var(--elev); border: 1px solid var(--border);
    color: var(--text-dim); font-size: 11px;
  }
  .chat-msg .actions button:hover { border-color: var(--accent); color: var(--text); }
  .chat-msg .actions .ic { width: 13px; height: 13px; }
  #chat-input-area { padding: 10px 12px; gap: 8px; border-top: 1px solid var(--border); background: var(--bg-2); }
  #chat-input {
    background: var(--bg); border: 1px solid var(--border); border-radius: 9px;
    padding: 9px 12px; font-size: 12.5px;
  }
  #chat-input:focus { border-color: var(--accent); box-shadow: 0 0 0 3px var(--accent-soft); }
  #chat-send {
    display: inline-flex; align-items: center; gap: 6px; height: 34px; padding: 0 14px;
    background: var(--grad); border-radius: 9px; font-weight: 600; font-size: 12.5px;
    box-shadow: 0 3px 14px rgba(124,92,255,.35); align-self: flex-end;
  }
  #chat-send .ic { width: 14px; height: 14px; }
  #chat-send:hover { filter: brightness(1.12); }
  #chat-send.stop { background: var(--error); box-shadow: none; }

  /* ── Status bar ── */
  #statusbar {
    height: var(--statusbar-height); background: var(--inset); color: var(--text-muted);
    border-top: 1px solid var(--border); font-family: var(--font-mono); font-size: 11px;
    gap: 14px; padding: 0 12px; position: relative;
  }
  #statusbar::before {
    content: ""; position: absolute; left: 0; right: 0; top: -1px; height: 1px;
    background: linear-gradient(90deg, transparent, rgba(124,92,255,.55), rgba(34,211,238,.45), transparent);
    opacity: .6; pointer-events: none;
  }
  #statusbar .segment { gap: 5px; }
  #statusbar .brand-dot { color: var(--accent-2); }
  #statusbar .brand-dot .ic { width: 13px; height: 13px; }
  #statusbar #status-filename { color: var(--text); }
  #statusbar .dirty { color: var(--unsaved); }

  /* ── Panels (settings / history) ── */
  #version-panel, #settings-panel {
    width: 380px; background: var(--sidebar-bg); border-left: 1px solid var(--border);
    box-shadow: var(--shadow-2);
  }
  #version-panel-header, #settings-panel-header { height: 46px; padding: 0 16px; }
  #version-panel-header h3, #settings-panel-header h3 {
    display: inline-flex; align-items: center; gap: 8px; font-size: 13px; letter-spacing: .2px;
  }
  #version-panel-header h3 .ic, #settings-panel-header h3 .ic { color: var(--accent-2); width: 16px; height: 16px; }
  #version-panel-header button, #settings-panel-header button {
    width: 26px; height: 26px; display: grid; place-items: center; border-radius: 7px;
  }
  #settings-body { padding: 16px; }
  .setting-group { margin-bottom: 20px; }
  .setting-group h4 { font-size: 10.5px; letter-spacing: .9px; color: var(--text-muted); margin-bottom: 10px; }
  .setting-row { padding: 7px 0; border-bottom: 1px solid var(--border); }
  .setting-row:last-child { border-bottom: none; }
  .setting-row input[type="number"], .setting-row select {
    background: var(--bg); border: 1px solid var(--border-light); border-radius: 6px;
    padding: 4px 8px; font-size: 12px;
  }
  .setting-row input[type="checkbox"] { width: 15px; height: 15px; accent-color: var(--accent); }
  .version-item { border: 1px solid var(--border); border-radius: 9px; padding: 10px 12px; }
  .version-item:hover { border-color: var(--accent); background: var(--hover-bg); }
  .version-item.active { border-color: var(--accent); background: var(--accent-soft); }

  /* ── Modal ── */
  .modal-overlay { background: rgba(6,8,14,.62); backdrop-filter: blur(4px); }
  .modal {
    background: var(--elev); border: 1px solid var(--border-light);
    border-radius: 14px; padding: 26px; box-shadow: var(--shadow-2);
  }
  .modal h2 { font-size: 16px; margin-bottom: 18px; }
  .modal input, .modal select, .modal textarea { border-radius: 8px; padding: 8px 11px; }
  .modal .buttons button { border-radius: 8px; padding: 7px 18px; font-weight: 500; }
  .modal .buttons button.primary { background: var(--grad); border-color: transparent; }

  /* ── Toasts ── */
  .toast {
    background: var(--elev); border: 1px solid var(--border-light); color: var(--text);
    border-radius: 10px; padding: 11px 16px 11px 14px; border-left: 3px solid var(--accent);
    box-shadow: var(--shadow-2); display: flex; align-items: center; gap: 9px;
  }
  .toast.info { border-left-color: var(--accent-2); }
  .toast.success { border-left-color: var(--success); }
  .toast.error { border-left-color: var(--error); }
  .toast.warning { border-left-color: var(--warning); }
  .toast .ic { width: 16px; height: 16px; }

  /* ── Project bar, Project Picker & Scaffold UI ── */
  .project-pill {
    display: inline-flex; align-items: center; gap: 6px;
    height: 28px; max-width: 240px; padding: 0 10px; border-radius: 8px;
    background: var(--elev); border: 1px solid var(--border-light);
    color: var(--text); font-size: 12px; font-weight: 500; cursor: pointer;
    transition: border-color .15s, background .15s;
  }
  .project-pill:hover { border-color: var(--accent); background: var(--hover-bg); }
  .project-pill .ic { width: 14px; height: 14px; color: var(--accent-2); flex-shrink: 0; }
  .project-pill .pname { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .project-pill .caret { width: 12px; height: 12px; color: var(--text-muted); margin-left: 2px; flex-shrink: 0; }

  #project-bar {
    padding: 8px 10px; border-bottom: 1px solid var(--border);
    background: rgba(124,92,255,.04); display: flex; flex-direction: column; gap: 6px;
  }
  .project-bar-top { display: flex; align-items: center; justify-content: space-between; gap: 6px; }
  .project-bar-name {
    display: inline-flex; align-items: center; gap: 6px; min-width: 0;
    font-size: 12.5px; font-weight: 600; color: var(--text); cursor: pointer;
  }
  .project-bar-name:hover { color: var(--accent-2); }
  .project-bar-name .ic { width: 14px; height: 14px; color: var(--accent-2); flex-shrink: 0; }
  .project-bar-name span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .project-bar-path {
    font-family: var(--font-mono); font-size: 10.5px; color: var(--text-muted);
    overflow: hidden; text-overflow: ellipsis; white-space: nowrap; cursor: pointer;
  }
  .project-bar-path:hover { color: var(--text-dim); }
  .project-bar-actions { display: flex; gap: 4px; }
  .project-bar-actions button {
    flex: 1; display: inline-flex; align-items: center; justify-content: center; gap: 4px;
    height: 24px; padding: 0 6px; border-radius: 6px;
    background: var(--elev); border: 1px solid var(--border);
    color: var(--text-dim); font-size: 11px; cursor: pointer;
  }
  .project-bar-actions button:hover { border-color: var(--accent); color: var(--text); }
  .project-bar-actions button .ic { width: 12px; height: 12px; }

  .tree-item .chev {
    display: inline-flex; align-items: center; width: 14px; margin-right: 2px;
    color: var(--text-muted); transition: transform .12s; flex-shrink: 0;
  }
  .tree-item .chev .ic { width: 12px; height: 12px; }
  .tree-item.directory.expanded .chev { transform: rotate(90deg); color: var(--text); }
  .tree-empty {
    padding: 18px 14px; text-align: center; color: var(--text-muted); font-size: 12px;
    display: flex; flex-direction: column; gap: 8px; align-items: center;
  }
  .tree-empty button {
    padding: 5px 10px; border-radius: 7px; border: 1px solid var(--border-light);
    background: var(--elev); color: var(--text); font-size: 11.5px; cursor: pointer;
  }
  .tree-empty button:hover { border-color: var(--accent); }

  .modal.wide { min-width: 580px; max-width: 720px; }
  .pb-input-row { display: flex; gap: 6px; margin-bottom: 10px; }
  .pb-input-row input { margin-bottom: 0 !important; flex: 1; font-family: var(--font-mono); font-size: 12px; }
  .pb-btn {
    display: inline-flex; align-items: center; gap: 5px; height: 34px; padding: 0 11px;
    border-radius: 8px; border: 1px solid var(--border-light); background: var(--panel);
    color: var(--text); font-size: 12px; cursor: pointer; white-space: nowrap;
  }
  .pb-btn:hover { border-color: var(--accent); background: var(--hover-bg); }
  .pb-btn .ic { width: 14px; height: 14px; }
  .pb-shortcuts { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 10px; }
  .pb-chip {
    display: inline-flex; align-items: center; gap: 4px; padding: 3px 9px;
    border-radius: 999px; border: 1px solid var(--border); background: var(--bg-2);
    color: var(--text-dim); font-size: 11px; cursor: pointer; max-width: 240px;
    overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  }
  .pb-chip:hover { border-color: var(--accent); color: var(--text); }
  .pb-chip.active { border-color: var(--accent-2); color: var(--accent-2); }
  .pb-list {
    max-height: 220px; overflow-y: auto; border: 1px solid var(--border);
    border-radius: 9px; background: var(--bg); margin-bottom: 12px;
  }
  .pb-row {
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    padding: 7px 11px; cursor: pointer; border-bottom: 1px solid var(--border);
    font-size: 12.5px; color: var(--text-dim);
  }
  .pb-row:last-child { border-bottom: none; }
  .pb-row:hover { background: var(--hover-bg); color: var(--text); }
  .pb-row-left { display: flex; align-items: center; gap: 8px; min-width: 0; }
  .pb-row-left .ic { width: 14px; height: 14px; color: var(--accent-2); flex-shrink: 0; }
  .pb-row-name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .pb-badge {
    font-size: 10px; padding: 1px 6px; border-radius: 999px;
    background: var(--accent-soft); color: var(--accent-2); flex-shrink: 0;
  }
  .pb-status {
    font-size: 11.5px; color: var(--text-muted); margin-bottom: 10px;
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
  }
  .pb-status .new-tag { color: var(--success); font-weight: 500; }
  .tpl-grid { display: grid; grid-template-columns: repeat(4, 1fr); gap: 8px; margin-bottom: 12px; }
  .tpl-card {
    padding: 9px 10px; border-radius: 9px; border: 1px solid var(--border);
    background: var(--bg-2); cursor: pointer; text-align: left;
  }
  .tpl-card:hover { border-color: var(--border-light); }
  .tpl-card.selected { border-color: var(--accent); background: var(--accent-soft); }
  .tpl-card .tpl-title { font-size: 12px; font-weight: 600; color: var(--text); margin-bottom: 2px; }
  .tpl-card .tpl-desc { font-size: 10.5px; color: var(--text-muted); line-height: 1.3; }
  .chat-file-card {
    margin-top: 8px; padding: 8px 10px; border-radius: 8px;
    background: var(--bg); border: 1px solid var(--border-light);
    display: flex; flex-direction: column; gap: 6px;
  }
  .chat-file-card .cfc-list {
    font-family: var(--font-mono); font-size: 11px; color: var(--accent-2);
    max-height: 90px; overflow-y: auto; line-height: 1.5;
  }
  .chat-file-card button.cfc-apply {
    align-self: flex-start; display: inline-flex; align-items: center; gap: 5px;
    height: 26px; padding: 0 10px; border-radius: 7px; border: none;
    background: var(--grad); color: #fff; font-size: 11.5px; font-weight: 600; cursor: pointer;
  }
  .chat-file-card button.cfc-apply:hover { filter: brightness(1.1); }
  #statusbar #status-workspace {
    color: var(--accent-2); cursor: pointer; max-width: 300px;
    overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  }
  #statusbar #status-workspace:hover { text-decoration: underline; }

  /* ── Scrollbars ── */
  ::-webkit-scrollbar { width: 10px; height: 10px; }
  ::-webkit-scrollbar-track { background: transparent; }
  ::-webkit-scrollbar-thumb { background: #2a3145; border-radius: 6px; border: 2px solid transparent; background-clip: content-box; }
  ::-webkit-scrollbar-thumb:hover { background: #3a435c; background-clip: content-box; }
  html[data-theme="light"] ::-webkit-scrollbar-thumb { background: #c3c9d8; background-clip: content-box; }
</style>
</head>
<body>
<svg width="0" height="0" style="position:absolute" aria-hidden="true" focusable="false"><symbol id="i-file" viewBox="0 0 24 24"><path d="M14 3v5h5"/><path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/></symbol><symbol id="i-file-plus" viewBox="0 0 24 24"><path d="M14 3v5h5"/><path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M12 18v-6M9 15h6"/></symbol><symbol id="i-file-text" viewBox="0 0 24 24"><path d="M14 3v5h5"/><path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M8 13h8M8 17h5"/></symbol><symbol id="i-save" viewBox="0 0 24 24"><path d="M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2z"/><path d="M17 21v-8H7v8"/><path d="M7 3v5h8"/></symbol><symbol id="i-folder" viewBox="0 0 24 24"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></symbol><symbol id="i-folder-plus" viewBox="0 0 24 24"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/><path d="M12 11v6M9 14h6"/></symbol><symbol id="i-folder-open" viewBox="0 0 24 24"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v1H3z"/><path d="M3 10h18l-2 8a2 2 0 0 1-2 1.5H7A2 2 0 0 1 5 18z"/></symbol><symbol id="i-undo" viewBox="0 0 24 24"><path d="M9 14 4 9l5-5"/><path d="M4 9h10a6 6 0 0 1 0 12h-3"/></symbol><symbol id="i-redo" viewBox="0 0 24 24"><path d="m15 14 5-5-5-5"/><path d="M20 9H10a6 6 0 0 0 0 12h3"/></symbol><symbol id="i-play" viewBox="0 0 24 24"><path d="M6 4l14 8-14 8z"/></symbol><symbol id="i-eye" viewBox="0 0 24 24"><path d="M2 12s4-7 10-7 10 7 10 7-4 7-10 7-10-7-10-7z"/><circle cx="12" cy="12" r="3"/></symbol><symbol id="i-sidebar" viewBox="0 0 24 24"><rect x="3" y="3" width="18" height="18" rx="2"/><path d="M9 3v18"/></symbol><symbol id="i-terminal" viewBox="0 0 24 24"><rect x="3" y="4" width="18" height="16" rx="2"/><path d="m7 9 3 3-3 3M13 15h4"/></symbol><symbol id="i-message" viewBox="0 0 24 24"><path d="M21 12a8 8 0 0 1-8 8H7l-4 3V12a8 8 0 0 1 8-8h2a8 8 0 0 1 8 8z"/></symbol><symbol id="i-pen" viewBox="0 0 24 24"><path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z"/></symbol><symbol id="i-code" viewBox="0 0 24 24"><path d="m16 18 6-6-6-6M8 6l-6 6 6 6"/></symbol><symbol id="i-history" viewBox="0 0 24 24"><path d="M3 12a9 9 0 1 0 3-6.7"/><path d="M3 4v5h5"/><path d="M12 7v5l3 2"/></symbol><symbol id="i-download" viewBox="0 0 24 24"><path d="M12 3v12"/><path d="m7 10 5 5 5-5"/><path d="M5 21h14"/></symbol><symbol id="i-settings" viewBox="0 0 24 24"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09a1.65 1.65 0 0 0-1-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0-.33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09a1.65 1.65 0 0 0 1.51-1 1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33h.08a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51h.08a1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82v.08a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/></symbol><symbol id="i-search" viewBox="0 0 24 24"><circle cx="11" cy="11" r="7"/><path d="m21 21-4.3-4.3"/></symbol><symbol id="i-ruler" viewBox="0 0 24 24"><path d="M21.3 8.7 8.7 21.3a1 1 0 0 1-1.4 0l-4.6-4.6a1 1 0 0 1 0-1.4L15.3 2.7a1 1 0 0 1 1.4 0l4.6 4.6a1 1 0 0 1 0 1.4z"/><path d="m7.5 10.5 2 2m1-5 2 2m1-5 2 2"/></symbol><symbol id="i-book" viewBox="0 0 24 24"><path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"/></symbol><symbol id="i-sparkles" viewBox="0 0 24 24"><path d="m12 3 1.8 4.6L18 9.4l-4.2 1.8L12 16l-1.8-4.8L6 9.4l4.2-1.8z"/><path d="m19 15 .9 2.1 2.1.9-2.1.9L19 21l-.9-2.1L16 18l2.1-.9z"/></symbol><symbol id="i-smile" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M8 14s1.5 2 4 2 4-2 4-2"/><path d="M9 9h.01M15 9h.01"/></symbol><symbol id="i-bug" viewBox="0 0 24 24"><path d="M8 6a4 4 0 0 1 8 0"/><path d="M6 10h12v4a6 6 0 0 1-12 0z"/><path d="M3 10h3M18 10h3M4 16l2.5-1M20 16l-2.5-1M4 6l2 1.5M20 6l-2 1.5"/></symbol><symbol id="i-list" viewBox="0 0 24 24"><path d="M8 6h13M8 12h13M8 18h13"/><path d="M3 6h.01M3 12h.01M3 18h.01"/></symbol><symbol id="i-comment" viewBox="0 0 24 24"><path d="M21 11.5a8.4 8.4 0 0 1-9 8.4 8.5 8.5 0 0 1-3.8-.9L3 21l1.9-5A8.4 8.4 0 0 1 12 3a8.5 8.5 0 0 1 9 8.5z"/></symbol><symbol id="i-swap" viewBox="0 0 24 24"><path d="M4 7h13l-3-3M20 17H7l3 3"/></symbol><symbol id="i-camera" viewBox="0 0 24 24"><path d="M23 19a2 2 0 0 1-2 2H3a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h4l2-3h6l2 3h4a2 2 0 0 1 2 2z"/><circle cx="12" cy="13" r="4"/></symbol><symbol id="i-x" viewBox="0 0 24 24"><path d="M18 6 6 18M6 6l12 12"/></symbol><symbol id="i-trash" viewBox="0 0 24 24"><path d="M3 6h18"/><path d="M8 6V4a1 1 0 0 1 1-1h6a1 1 0 0 1 1 1v2"/><path d="m19 6-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/></symbol><symbol id="i-chev-down" viewBox="0 0 24 24"><path d="m6 9 6 6 6-6"/></symbol><symbol id="i-chev-right" viewBox="0 0 24 24"><path d="m9 6 6 6-6 6"/></symbol><symbol id="i-chev-left" viewBox="0 0 24 24"><path d="m15 6-6 6 6 6"/></symbol><symbol id="i-alert" viewBox="0 0 24 24"><path d="M12 9v4"/><path d="M12 17h.01"/><path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/></symbol><symbol id="i-refresh" viewBox="0 0 24 24"><path d="M21 12a9 9 0 1 1-2.6-6.4"/><path d="M21 3v6h-6"/></symbol><symbol id="i-minus" viewBox="0 0 24 24"><path d="M5 12h14"/></symbol><symbol id="i-copy" viewBox="0 0 24 24"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></symbol><symbol id="i-image" viewBox="0 0 24 24"><rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/><path d="m21 15-5-5L5 21"/></symbol><symbol id="i-send" viewBox="0 0 24 24"><path d="M22 2 11 13"/><path d="m22 2-7 20-4-9-9-4z"/></symbol><symbol id="i-hourglass" viewBox="0 0 24 24"><path d="M6 2h12M6 22h12"/><path d="M7 2v5a5 5 0 0 0 10 0V2M7 22v-5a5 5 0 0 1 10 0v5"/></symbol><symbol id="i-markdown" viewBox="0 0 24 24"><rect x="3" y="5" width="18" height="14" rx="2"/><path d="M7 15V9l2.5 3L12 9v6"/><path d="M16 9v5m0 0-1.5-1.5M16 14l1.5-1.5"/></symbol><symbol id="i-info" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M12 16v-4M12 8h.01"/></symbol><symbol id="i-layers" viewBox="0 0 24 24"><path d="M12 2 2 7l10 5 10-5-10-5z"/><path d="m2 12 10 5 10-5"/><path d="m2 17 10 5 10-5"/></symbol><symbol id="i-arrow-up" viewBox="0 0 24 24"><path d="M12 19V5"/><path d="m5 12 7-7 7 7"/></symbol><symbol id="i-home" viewBox="0 0 24 24"><path d="m3 10 9-7 9 7v10a2 2 0 0 1-2 2h-4v-6H9v6H5a2 2 0 0 1-2-2z"/></symbol></svg>

<!-- ═════════════════════════════════════════════════════════════════════════
     Top Toolbar
     ═════════════════════════════════════════════════════════════════════════ -->
<div id="topbar">
  <div class="brand" title="Canvas IDE">
    <span class="logo"><svg class="ic"><use href="#i-code"/></svg></span>
    <span class="brand-name">Canvas</span>
  </div>

  <button class="project-pill" id="topbar-project-btn" onclick="openProjectModal()" title="Switch or create project folder">
    <svg class="ic"><use href="#i-folder-open"/></svg>
    <span class="pname" id="topbar-project-name">workspace</span>
    <svg class="ic caret"><use href="#i-chev-down"/></svg>
  </button>

  <div class="separator"></div>

  <!-- File operations -->
  <div class="tb-group">
    <button class="tb-btn" onclick="newFile()" title="New File (Ctrl+N)"><svg class="ic"><use href="#i-file-plus"/></svg><span class="label">New</span></button>
    <button class="tb-btn" onclick="saveFile()" id="save-btn" disabled title="Save (Ctrl+S)"><svg class="ic"><use href="#i-save"/></svg><span class="label">Save</span></button>
    <button class="tb-btn" onclick="newFolder()" title="New Folder"><svg class="ic"><use href="#i-folder-plus"/></svg><span class="label">Folder</span></button>
    <button class="tb-btn" onclick="openScaffoldModal()" title="Create multi-file project structure"><svg class="ic"><use href="#i-layers"/></svg><span class="label">Scaffold</span></button>
  </div>

  <div class="separator"></div>

  <!-- Edit operations -->
  <div class="tb-group">
    <button class="tb-btn icon-only" onclick="undoEdit()" id="undo-btn" disabled title="Undo (Ctrl+Z)"><svg class="ic"><use href="#i-undo"/></svg></button>
    <button class="tb-btn icon-only" onclick="redoEdit()" id="redo-btn" disabled title="Redo (Ctrl+Shift+Z)"><svg class="ic"><use href="#i-redo"/></svg></button>
  </div>

  <div class="separator"></div>

  <!-- Run & Preview -->
  <div class="tb-group">
    <button class="tb-btn primary" onclick="runFile()" id="run-btn" title="Run (Ctrl+Enter)"><svg class="ic"><use href="#i-play"/></svg><span class="label">Run</span></button>
    <button class="tb-btn" onclick="togglePreview()" id="preview-btn" title="Toggle Preview"><svg class="ic"><use href="#i-eye"/></svg><span class="label">Preview</span></button>
  </div>

  <div class="separator"></div>

  <!-- Panel toggles -->
  <div class="tb-group">
    <button class="tb-btn" onclick="togglePane('sidebar')" title="Toggle Explorer"><svg class="ic"><use href="#i-sidebar"/></svg><span class="label">Explorer</span></button>
    <button class="tb-btn" onclick="togglePane('console-pane')" title="Toggle Console"><svg class="ic"><use href="#i-terminal"/></svg><span class="label">Console</span></button>
    <button class="tb-btn" onclick="togglePane('chat-pane')" title="Toggle Chat"><svg class="ic"><use href="#i-message"/></svg><span class="label">Chat</span></button>
  </div>

  <div class="separator"></div>

  <!-- Writing shortcuts -->
  <div class="tb-dropdown">
    <button class="tb-btn" onclick="toggleDropdown('writing-dropdown')" title="Writing Shortcuts"><svg class="ic"><use href="#i-pen"/></svg><span class="label">Writing</span><svg class="ic caret"><use href="#i-chev-down"/></svg></button>
    <div class="tb-dropdown-menu" id="writing-dropdown">
      <div class="tb-dropdown-item" onclick="doAction('suggest_edits')"><svg class="ic"><use href="#i-pen"/></svg> Suggest edits</div>
      <div class="tb-dropdown-item" onclick="doAction('adjust_length')"><svg class="ic"><use href="#i-ruler"/></svg> Adjust length</div>
      <div class="tb-dropdown-item" onclick="doAction('change_reading_level')"><svg class="ic"><use href="#i-book"/></svg> Change reading level</div>
      <div class="tb-dropdown-item" onclick="doAction('final_polish')"><svg class="ic"><use href="#i-sparkles"/></svg> Final polish</div>
      <div class="tb-dropdown-item" onclick="doAction('add_emojis')"><svg class="ic"><use href="#i-smile"/></svg> Add emojis</div>
    </div>
  </div>

  <!-- Coding shortcuts -->
  <div class="tb-dropdown">
    <button class="tb-btn" onclick="toggleDropdown('coding-dropdown')" title="Coding Shortcuts"><svg class="ic"><use href="#i-code"/></svg><span class="label">Code</span><svg class="ic caret"><use href="#i-chev-down"/></svg></button>
    <div class="tb-dropdown-menu" id="coding-dropdown">
      <div class="tb-dropdown-item" onclick="doAction('review_code')"><svg class="ic"><use href="#i-search"/></svg> Review code</div>
      <div class="tb-dropdown-item" onclick="doAction('add_logs')"><svg class="ic"><use href="#i-list"/></svg> Add logs</div>
      <div class="tb-dropdown-item" onclick="doAction('add_comments')"><svg class="ic"><use href="#i-comment"/></svg> Add comments</div>
      <div class="tb-dropdown-item accent" onclick="doAction('fix_bugs')"><svg class="ic"><use href="#i-bug"/></svg> Fix bugs</div>
      <div class="tb-dropdown-item" onclick="doAction('port_code')"><svg class="ic"><use href="#i-swap"/></svg> Port to…</div>
    </div>
  </div>

  <div class="spacer"></div>

  <!-- History, Export, Settings -->
  <div class="tb-group">
    <button class="tb-btn" onclick="toggleVersionPanel()" title="Version History"><svg class="ic"><use href="#i-history"/></svg><span class="label">History</span></button>
    <div class="tb-dropdown">
      <button class="tb-btn" onclick="toggleDropdown('export-dropdown')" title="Export"><svg class="ic"><use href="#i-download"/></svg><span class="label">Export</span><svg class="ic caret"><use href="#i-chev-down"/></svg></button>
      <div class="tb-dropdown-menu" id="export-dropdown">
        <div class="tb-dropdown-item" onclick="exportFile('pdf')"><svg class="ic"><use href="#i-file-text"/></svg> PDF</div>
        <div class="tb-dropdown-item" onclick="exportFile('markdown')"><svg class="ic"><use href="#i-markdown"/></svg> Markdown</div>
        <div class="tb-dropdown-item" onclick="exportFile('docx')"><svg class="ic"><use href="#i-book"/></svg> Word (DOCX)</div>
        <div class="tb-dropdown-item" onclick="exportFile('txt')"><svg class="ic"><use href="#i-file"/></svg> Plain Text</div>
      </div>
    </div>
    <button class="tb-btn icon-only" onclick="toggleSettingsPanel()" title="Settings"><svg class="ic"><use href="#i-settings"/></svg></button>
  </div>
</div>

<!-- ═════════════════════════════════════════════════════════════════════════
     Main layout
     ═════════════════════════════════════════════════════════════════════════ -->
<div id="main">
  <!-- Sidebar -->
  <div id="sidebar">
    <div id="sidebar-header">
      <span>Explorer</span>
      <div class="actions">
        <button onclick="openProjectModal()" title="Switch or create project folder"><svg class="ic"><use href="#i-folder-open"/></svg></button>
        <button onclick="refreshFileTree()" title="Refresh"><svg class="ic"><use href="#i-refresh"/></svg></button>
        <button onclick="collapseAll()" title="Collapse All"><svg class="ic"><use href="#i-minus"/></svg></button>
        <button class="pane-toggle" onclick="togglePane('sidebar')" title="Collapse Explorer"><svg class="ic"><use href="#i-chev-left"/></svg></button>
      </div>
    </div>
    <div id="project-bar">
      <div class="project-bar-top">
        <div class="project-bar-name" onclick="openProjectModal()" title="Click to switch or create project folder">
          <svg class="ic"><use href="#i-folder-open"/></svg>
          <span id="project-name">workspace</span>
        </div>
      </div>
      <div class="project-bar-path" id="project-path" onclick="openProjectModal()" title="Click to change project path"></div>
      <div class="project-bar-actions">
        <button onclick="newFile()" title="New file (supports nested paths like src/app.js)"><svg class="ic"><use href="#i-file-plus"/></svg>File</button>
        <button onclick="newFolder()" title="New folder (supports nested paths like src/api)"><svg class="ic"><use href="#i-folder-plus"/></svg>Folder</button>
        <button onclick="openScaffoldModal()" title="Scaffold a multi-file directory tree"><svg class="ic"><use href="#i-layers"/></svg>Tree</button>
      </div>
    </div>
    <div id="file-tree"></div>
  </div>
  <div id="sidebar-resize"></div>

  <!-- Center: editor + tabs + preview + console -->
  <div id="center">
    <!-- Tab bar -->
    <div id="tabbar">
      <div class="tab active" data-tab="edit" onclick="switchTab('edit')"><svg class="ic"><use href="#i-pen"/></svg>Edit</div>
      <div class="tab" data-tab="preview" onclick="switchTab('preview')"><svg class="ic"><use href="#i-eye"/></svg>Preview</div>
      <div class="tab" data-tab="diff" onclick="switchTab('diff')" id="diff-tab" style="display:none"><svg class="ic"><use href="#i-swap"/></svg>Diff</div>
    </div>

    <!-- Editor pane -->
    <div id="editor-row">
    <div id="editor-pane">
      <div id="editor-header">
        <span>
          <span class="filename" id="current-filename">(no file open)</span>
          <span class="unsaved" id="unsaved-indicator"></span>
        </span>
        <div class="editor-actions">
          <button onclick="saveVersion()" title="Save snapshot"><svg class="ic"><use href="#i-camera"/></svg></button>
        </div>
      </div>
      <div id="editor-container">
        <div class="line-numbers" id="line-numbers"></div>
        <textarea id="editor" spellcheck="false" placeholder="Select a file from the explorer to open it..."></textarea>
      </div>
    </div>

    <!-- Split diff (before | after) — opened after an AI edit -->
    <div id="split-diff">
      <div id="split-diff-header">
        <span id="split-diff-title">⇄ Changes</span>
        <div class="actions">
          <button onclick="closeSplitDiff()">Close</button>
          <button class="primary" onclick="keepSplitDiff()">Keep</button>
          <button onclick="revertSplitDiff()">Revert</button>
        </div>
      </div>
      <div id="split-diff-body"></div>
    </div>
    </div><!-- /editor-row -->

    <!-- Preview pane -->
    <div id="preview-pane">
      <div id="preview-header">
        <span class="pane-title"><svg class="ic"><use href="#i-eye"/></svg>Preview</span>
        <button class="pane-toggle" onclick="togglePreview()" title="Close preview"><svg class="ic"><use href="#i-x"/></svg></button>
      </div>
      <iframe id="preview-frame" sandbox="allow-scripts allow-same-origin" tabindex="0"></iframe>
    </div>

    <!-- Diff view -->
    <div id="diff-view">
      <pre id="diff-content"></pre>
    </div>

    <!-- Problems pane (captured console/runtime errors) -->
    <div id="problems-pane">
      <div id="problems-header">
        <span class="pane-title"><svg class="ic"><use href="#i-alert"/></svg>Problems <span class="count zero" id="problems-count">0</span></span>
        <div class="actions">
          <button class="fix-btn" onclick="fixCapturedErrors()" title="Send the captured errors to the model and fix them"><svg class="ic"><use href="#i-bug"/></svg>Fix errors</button>
          <button onclick="clearProblems()" title="Clear captured problems">Clear</button>
          <button class="pane-toggle" onclick="togglePane('problems-pane')" title="Collapse Problems"><svg class="ic"><use href="#i-chev-down"/></svg></button>
        </div>
      </div>
      <div id="problems-list"></div>
    </div>

    <!-- Console resize handle -->
    <div id="console-resize"></div>

    <!-- Console pane -->
    <div id="console-pane">
      <div id="console-header">
        <div class="console-title">
          <span class="pane-title"><svg class="ic"><use href="#i-terminal"/></svg>Console</span>
        </div>
        <div class="console-actions">
          <button onclick="clearConsole()"><svg class="ic"><use href="#i-trash"/></svg>Clear</button>
          <button class="primary" onclick="runFile()" id="run-btn2"><svg class="ic"><use href="#i-play"/></svg>Run</button>
          <button class="pane-toggle" onclick="togglePane('console-pane')" title="Collapse Console"><svg class="ic"><use href="#i-chev-down"/></svg></button>
        </div>
      </div>
      <div id="console-output"></div>
    </div>
  </div>

  <!-- Chat resize handle -->
  <div id="chat-resize"></div>

  <!-- Chat pane -->
  <div id="chat-pane">
    <div id="chat-header">
      <span class="pane-title"><svg class="ic"><use href="#i-message"/></svg>Chat</span>
      <div class="actions">
        <button onclick="clearChat()" title="Clear chat"><svg class="ic"><use href="#i-trash"/></svg></button>
        <button class="pane-toggle" onclick="togglePane('chat-pane')" title="Collapse Chat"><svg class="ic"><use href="#i-chev-right"/></svg></button>
      </div>
    </div>
    <div id="chat-messages">
      <div class="chat-msg system">
        <div class="role">System</div>
        <div class="content">Welcome to Canvas. Select a file to start editing, or ask the AI for help.</div>
      </div>
    </div>
    <div id="chat-input-area">
      <textarea id="chat-input" placeholder="Ask the AI or type a command..." rows="1"></textarea>
      <button id="chat-send" onclick="sendChat()"><svg class="ic"><use href="#i-send"/></svg><span>Send</span></button>
    </div>
  </div>
</div>

<!-- ═════════════════════════════════════════════════════════════════════════
     Status Bar
     ═════════════════════════════════════════════════════════════════════════ -->
<div id="statusbar">
  <div class="left">
    <span class="segment brand-dot"><svg class="ic"><use href="#i-code"/></svg></span>
    <span class="segment" id="status-workspace" onclick="openProjectModal()" title="Click to switch project folder"></span>
    <span class="segment" id="status-filename">(no file)</span>
    <span class="segment dirty" id="status-dirty"></span>
  </div>
  <div class="right">
    <span class="segment" id="status-cursor">Ln 1, Col 1</span>
    <span class="segment" id="status-encoding">UTF-8</span>
    <span class="segment" id="status-language">Plain Text</span>
    <span class="segment" id="status-indent">Spaces: 4</span>
  </div>
</div>

<!-- ═════════════════════════════════════════════════════════════════════════
     Version History Panel
     ═════════════════════════════════════════════════════════════════════════ -->
<div id="version-panel">
  <div id="version-panel-header">
    <h3><svg class="ic"><use href="#i-history"/></svg>Version History</h3>
    <button onclick="toggleVersionPanel()"><svg class="ic"><use href="#i-x"/></svg></button>
  </div>
  <div id="version-list"></div>
</div>

<!-- ═════════════════════════════════════════════════════════════════════════
     Settings Panel
     ═════════════════════════════════════════════════════════════════════════ -->
<div id="settings-panel">
  <div id="settings-panel-header">
    <h3><svg class="ic"><use href="#i-settings"/></svg>Settings</h3>
    <button onclick="toggleSettingsPanel()"><svg class="ic"><use href="#i-x"/></svg></button>
  </div>
  <div id="settings-body">
    <div class="setting-group">
      <h4>Editor</h4>
      <div class="setting-row"><label>Font Size</label><input type="number" id="setting-font-size" value="13" min="10" max="24" onchange="applySettings()"></div>
      <div class="setting-row"><label>Tab Size</label><input type="number" id="setting-tab-size" value="4" min="1" max="8" onchange="applySettings()"></div>
      <div class="setting-row"><label>Line Numbers</label><input type="checkbox" id="setting-line-numbers" checked onchange="applySettings()"></div>
      <div class="setting-row"><label>Word Wrap</label><input type="checkbox" id="setting-word-wrap" onchange="applySettings()"></div>
      <div class="setting-row"><label>Theme</label>
        <select id="setting-theme" onchange="applySettings()">
          <option value="dark">Dark</option>
          <option value="light">Light</option>
        </select>
      </div>
    </div>
    <div class="setting-group">
      <h4>Preview</h4>
      <div class="setting-row"><label>Auto-preview</label><input type="checkbox" id="setting-auto-preview" checked onchange="applySettings()"></div>
      <div class="setting-row"><label>Capture console errors</label><input type="checkbox" id="setting-capture-console" checked onchange="applySettings()"></div>
      <div class="setting-row"><label>Capture console.log too</label><input type="checkbox" id="setting-capture-logs" onchange="applySettings()"></div>
      <div class="setting-row"><label>Split diff after AI edit</label><input type="checkbox" id="setting-diff-after-edit" checked onchange="applySettings()"></div>
    </div>
    <div class="setting-group">
      <h4>Run</h4>
      <div class="setting-row"><label>Timeout (s)</label><input type="number" id="setting-timeout" value="30" min="5" max="120" onchange="applySettings()"></div>
      <div class="setting-row"><label>Auto-save before run</label><input type="checkbox" id="setting-auto-save" checked onchange="applySettings()"></div>
    </div>
  </div>
</div>

<!-- ═════════════════════════════════════════════════════════════════════════
     Toast container
     ═════════════════════════════════════════════════════════════════════════ -->
<div id="toast-container"></div>

<!-- ═════════════════════════════════════════════════════════════════════════
     Modal overlay (for rename, new file, etc.)
     ═════════════════════════════════════════════════════════════════════════ -->
<div class="modal-overlay" id="modal-overlay">
  <div class="modal" id="modal-content">
    <h2 id="modal-title">New File</h2>
    <div id="modal-body"></div>
    <div class="buttons">
      <button onclick="closeModal()">Cancel</button>
      <button class="primary" id="modal-confirm" onclick="modalConfirm()">Confirm</button>
    </div>
  </div>
</div>

<script src="/vendor/codemirror.min.js"></script>
<script src="/vendor/xml.js"></script>
<script src="/vendor/javascript.js"></script>
<script src="/vendor/css.js"></script>
<script src="/vendor/htmlmixed.js"></script>
<script src="/vendor/python.js"></script>
<script src="/vendor/markdown.js"></script>
<script src="/vendor/yaml.min.js"></script>

<script>
// ═════════════════════════════════════════════════════════════════════════════
// State
// ═════════════════════════════════════════════════════════════════════════════
let state = {
  workspacePath: "",         // active project root directory on disk
  workspaceName: "workspace",
  recentProjects: [],        // recent project roots from server
  homeDir: "",
  defaultWorkspace: "",
  expandedDirs: new Set(),   // preserve expanded folders across refreshes
  currentFile: null,         // relative path of the currently open file
  fileContent: "",           // last saved content of the current file
  editorDirty: false,        // true if editor differs from fileContent
  fileTree: [],              // cached tree from /api/files
  undoStack: [],             // undo history
  redoStack: [],             // redo history
  previewActive: false,      // is preview pane visible
  chatMessages: [],          // chat message history
  versions: [],              // version history for current file
  settings: {
    fontSize: 13,
    tabSize: 4,
    lineNumbers: true,
    wordWrap: false,
    theme: 'dark',
    autoPreview: true,
    timeout: 30,
    autoSave: true,
    captureConsole: true,   // collect console errors from the preview iframe
    captureLogs: false,     // also collect console.log() output
    diffAfterEdit: true,    // show the split before|after diff after an AI edit
  },
  modalCallback: null,       // callback for modal confirm
  contextMenuTarget: null,   // target for context menu
  problems: [],              // captured console/runtime errors [{level,message,line,location,count}]
  diff: null,                // {before, after, action, changed}
};

// ═════════════════════════════════════════════════════════════════════════════
// Problems: capture console errors from the preview iframe + mark lines
// ═════════════════════════════════════════════════════════════════════════════
const MAX_PROBLEMS = 200;
const _markedLines = { error: [], warn: [] };

function normalizeProblem(p) {
  let message = String(p.message || '');
  let line = (typeof p.line === 'number' && isFinite(p.line)) ? p.line : null;
  // Pull a line number out of a stack frame if the browser didn't give us one
  if (line === null) {
    const m = /(?:<anonymous>|about:srcdoc|eval)[^\n]*?:(\d+):(\d+)/.exec(message)
           || /line (\d+)/i.exec(message);
    if (m) line = parseInt(m[1], 10);
  }
  return {
    level: p.level === 'warn' ? 'warn' : (p.level === 'log' ? 'log' : 'error'),
    message: message.slice(0, 2000),
    line: line,
    location: p.location ? String(p.location).slice(0, 200) : '',
    count: 1,
  };
}

function addProblem(raw) {
  if (!state.settings.captureConsole) return;
  if (raw.level === 'log' && !state.settings.captureLogs) return;
  const p = normalizeProblem(raw);
  const key = p.level + '|' + (p.line || '') + '|' + p.message;
  const existing = state.problems.find(x => x._key === key);
  if (existing) { existing.count++; }
  else {
    p._key = key;
    state.problems.push(p);
    if (state.problems.length > MAX_PROBLEMS) state.problems.shift();
  }
  renderProblems();
}

function clearProblems() {
  state.problems = [];
  clearErrorMarks();
  renderProblems();
}

function markClass(kind) {
  return kind === 'warn' ? 'cm-warning-line' : 'cm-error-line';
}

function clearErrorMarks() {
  if (!cmEditor) return;
  ['error', 'warn'].forEach(kind => {
    (_markedLines[kind] || []).forEach(ln => {
      try { cmEditor.removeLineClass(ln, 'background', markClass(kind)); } catch (e) {}
    });
    _markedLines[kind] = [];
  });
}

function applyErrorMarks() {
  if (!cmEditor) return;
  clearErrorMarks();
  const last = cmEditor.lineCount();
  // One CodeMirror operation for every mark: adding classes one at a time
  // across separate operations drops all but the last one.
  cmEditor.operation(() => {
    for (const p of state.problems) {
      if (p.level === 'log' || !p.line) continue;
      const ln = p.line - 1;             // bridge reports 1-based lines
      if (ln < 0 || ln >= last) continue;
      const kind = p.level === 'warn' ? 'warn' : 'error';
      try { cmEditor.addLineClass(ln, 'background', markClass(kind)); } catch (e) { continue; }
      if (!_markedLines[kind].includes(ln)) _markedLines[kind].push(ln);
    }
  });
}

function renderProblems() {
  const list = document.getElementById('problems-list');
  const countEl = document.getElementById('problems-count');
  if (!list || !countEl) return;

  const errCount = state.problems.filter(p => p.level === 'error').length;
  countEl.textContent = errCount || state.problems.length;
  countEl.classList.toggle('zero', state.problems.length === 0);

  if (state.problems.length === 0) {
    list.innerHTML = '<div class="sd-empty">No problems captured. Run the preview to collect console errors.</div>';
    applyErrorMarks();
    return;
  }

  const ico = { error: ic('alert'), warn: ic('alert'), log: ic('info') };
  list.innerHTML = '';
  for (const p of state.problems) {
    const row = document.createElement('div');
    row.className = 'problem-row ' + p.level;
    const loc = p.line ? 'Ln ' + p.line : '';
    row.innerHTML =
      '<span class="ico">' + ico[p.level] + '</span>' +
      '<span class="loc">' + htmlEscape(loc) + '</span>' +
      '<span class="msg"></span>' +
      (p.count > 1 ? '<span class="count-badge">×' + p.count + '</span>' : '');
    row.querySelector('.msg').textContent = p.message;
    row.onclick = () => jumpToLine(p.line);
    list.appendChild(row);
  }
  applyErrorMarks();
}

function jumpToLine(line) {
  if (!cmEditor || !line) return;
  const ln = Math.max(0, Math.min(cmEditor.lineCount() - 1, line - 1));
  cmEditor.setCursor({ line: ln, ch: 0 });
  cmEditor.scrollIntoView({ line: ln, ch: 0 }, 80);
  cmEditor.focus();
}

// Listen for the bridge injected into the preview iframe
window.addEventListener('message', (ev) => {
  const d = ev.data;
  if (!d || d.source !== 'canvas-preview') return;
  addProblem(d);
});

function fixCapturedErrors() {
  if (!state.currentFile) { showToast('No file open', 'warning'); return; }
  if (state.problems.length === 0) { showToast('No captured errors to fix', 'info'); return; }
  doAction('fix_bugs');
}

// ═════════════════════════════════════════════════════════════════════════════
// Split diff (before | after) shown after an AI edit
// ═════════════════════════════════════════════════════════════════════════════
async function openSplitDiff(before, after, action) {
  const pane = document.getElementById('split-diff');
  const body = document.getElementById('split-diff-body');
  const title = document.getElementById('split-diff-title');
  if (!pane || !body) return;

  try {
    const resp = await fetch('/api/diff', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ before: before, after: after }),
    });
    if (!resp.ok) throw new Error('diff failed');
    const data = await resp.json();
    state.diff = { before: before, after: after, action: action, changed: data.changed };

    title.innerHTML = ic('swap') + ' ' + htmlEscape(String(action || 'edit').replace(/_/g, ' ')) +
                      ' — ' + data.changed + ' changed line(s)';
    body.innerHTML = '';
    for (const r of data.rows) {
      const row = document.createElement('div');
      row.className = 'sd-row ' + r.type;
      const left = document.createElement('div');
      left.className = 'sd-cell left';
      left.innerHTML = '<span class="sd-ln">' + (r.ln_left || '') + '</span>';
      left.appendChild(document.createTextNode(r.left === null ? '' : r.left));
      const right = document.createElement('div');
      right.className = 'sd-cell right';
      right.innerHTML = '<span class="sd-ln">' + (r.ln_right || '') + '</span>';
      right.appendChild(document.createTextNode(r.right === null ? '' : r.right));
      row.appendChild(left);
      row.appendChild(right);
      body.appendChild(row);
    }
    if (!data.rows.length) {
      body.innerHTML = '<div class="sd-empty">No differences.</div>';
    }
    pane.classList.add('active');
    if (cmEditor) setTimeout(() => cmEditor.refresh(), 30);
  } catch (e) {
    showToast('Diff failed: ' + e.message, 'error');
  }
}

function closeSplitDiff() {
  const pane = document.getElementById('split-diff');
  if (pane) pane.classList.remove('active');
  state.diff = null;
  if (cmEditor) setTimeout(() => cmEditor.refresh(), 30);
}

function keepSplitDiff() {
  closeSplitDiff();
  showToast('Changes kept', 'success', 1500);
}

function revertSplitDiff() {
  if (!state.diff) { closeSplitDiff(); return; }
  const before = state.diff.before;
  setEditorContent(before);
  editorDirtyCheck();
  closeSplitDiff();
  if (state.previewActive) updatePreview();
  showToast('Reverted to the pre-edit version', 'info', 2000);
}

// Parse Python/Node tracebacks from the run console into problems
function collectRunErrors(stderr) {
  if (!stderr) return;
  const re = /File "([^"]+)", line (\d+)/g;
  let m;
  while ((m = re.exec(stderr)) !== null) {
    addProblem({ level: 'error', message: stderr.split('\n').slice(-4).join(' ').trim(),
                 line: parseInt(m[2], 10), location: m[1] });
  }
  if (!stderr.includes('File "')) {
    const first = stderr.trim().split('\n')[0];
    if (first) addProblem({ level: 'error', message: first });
  }
}

// ═════════════════════════════════════════════════════════════════════════════
// Utility
// ═════════════════════════════════════════════════════════════════════════════
function htmlEscape(s) {
  const d = document.createElement('div');
  d.textContent = s;
  return d.innerHTML;
}

function showToast(message, type = 'info', duration = 3000) {
  const container = document.getElementById('toast-container');
  const toast = document.createElement('div');
  toast.className = 'toast ' + type;
  toast.textContent = message;
  container.appendChild(toast);
  setTimeout(() => { toast.remove(); }, duration);
}

function closeAllDropdowns() {
  document.querySelectorAll('.tb-dropdown-menu.open').forEach(m => m.classList.remove('open'));
}

function toggleDropdown(id) {
  closeAllDropdowns();
  const menu = document.getElementById(id);
  if (menu) menu.classList.toggle('open');
}

// Close dropdowns on click outside
document.addEventListener('click', (e) => {
  if (!e.target.closest('.tb-dropdown')) closeAllDropdowns();
});

// ═════════════════════════════════════════════════════════════════════════════
// Modal
// ═════════════════════════════════════════════════════════════════════════════
function openModal(title, bodyHtml, onConfirm, opts) {
  opts = opts || {};
  document.getElementById('modal-title').textContent = title;
  document.getElementById('modal-body').innerHTML = bodyHtml;
  const modalBox = document.getElementById('modal-content');
  modalBox.classList.toggle('wide', !!opts.wide);
  const confirmBtn = document.getElementById('modal-confirm');
  confirmBtn.textContent = opts.confirmLabel || 'Confirm';
  document.getElementById('modal-overlay').classList.add('open');
  state.modalCallback = onConfirm;
  // Focus first input
  setTimeout(() => {
    const input = document.querySelector('#modal-body input, #modal-body textarea');
    if (input) input.focus();
  }, 100);
}

function closeModal() {
  document.getElementById('modal-overlay').classList.remove('open');
  document.getElementById('modal-content').classList.remove('wide');
  document.getElementById('modal-confirm').textContent = 'Confirm';
  state.modalCallback = null;
}

async function modalConfirm() {
  const cb = state.modalCallback;
  if (cb) {
    const keepOpen = await cb();
    if (keepOpen === false) return;
  }
  closeModal();
}

// Close modal on overlay click
document.getElementById('modal-overlay').addEventListener('click', (e) => {
  if (e.target === e.currentTarget) closeModal();
});

// Enter key in single-line modal input confirms (ignore inside textarea)
document.addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && document.getElementById('modal-overlay').classList.contains('open')) {
    const active = document.activeElement;
    if (active && active.closest('#modal-body') && active.tagName !== 'TEXTAREA') {
      if (active.id === 'pb-path-input') {
        e.preventDefault();
        browseHostDir(active.value.trim());
        return;
      }
      e.preventDefault();
      modalConfirm();
    }
  }
});

// ═════════════════════════════════════════════════════════════════════════════
// Workspace / Project Switcher & Multi-file Scaffolding
// ═════════════════════════════════════════════════════════════════════════════
function updateWorkspaceUI(path, name) {
  if (path) state.workspacePath = path;
  if (name) state.workspaceName = name;
  else if (state.workspacePath) {
    const parts = state.workspacePath.replace(/\/+$/, '').split('/');
    state.workspaceName = parts[parts.length - 1] || state.workspacePath;
  }
  const shortPath = state.homeDir && state.workspacePath.startsWith(state.homeDir)
    ? '~' + state.workspacePath.slice(state.homeDir.length)
    : state.workspacePath;
  const topName = document.getElementById('topbar-project-name');
  const topBtn = document.getElementById('topbar-project-btn');
  const sideName = document.getElementById('project-name');
  const sidePath = document.getElementById('project-path');
  const statusWs = document.getElementById('status-workspace');
  if (topName) topName.textContent = state.workspaceName || 'workspace';
  if (topBtn) topBtn.title = 'Project: ' + state.workspacePath + ' (click to switch)';
  if (sideName) sideName.textContent = state.workspaceName || 'workspace';
  if (sidePath) { sidePath.textContent = shortPath || state.workspacePath; sidePath.title = state.workspacePath; }
  if (statusWs) { statusWs.textContent = shortPath || state.workspaceName; statusWs.title = 'Project root: ' + state.workspacePath; }
  document.title = (state.workspaceName || 'Canvas') + ' — Canvas IDE';
}

async function loadWorkspaceInfo() {
  try {
    const resp = await fetch('/api/workspace');
    if (!resp.ok) return;
    const data = await resp.json();
    state.homeDir = data.home || '';
    state.defaultWorkspace = data.default_workspace || '';
    state.recentProjects = data.recent || [];
    updateWorkspaceUI(data.path, data.name);
  } catch (e) {}
}

let _pbState = { currentPath: '', parentPath: '', exists: true, template: 'empty' };

function selectProjectTemplate(tpl) {
  _pbState.template = tpl;
  document.querySelectorAll('#pb-tpl-grid .tpl-card').forEach(el => {
    el.classList.toggle('selected', el.dataset.tpl === tpl);
  });
}

async function browseHostDir(targetPath) {
  const listEl = document.getElementById('pb-list');
  const statusEl = document.getElementById('pb-status');
  const inputEl = document.getElementById('pb-path-input');
  if (!listEl) return;
  try {
    const q = targetPath ? ('?path=' + encodeURIComponent(targetPath)) : '';
    const resp = await fetch('/api/fs/browse' + q);
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.error || 'Browse failed');
    _pbState.currentPath = data.path;
    _pbState.parentPath = data.parent;
    _pbState.exists = !!data.exists;
    if (inputEl) inputEl.value = data.path;
    if (statusEl) {
      if (data.exists) {
        statusEl.innerHTML = `<span>${data.dirs.length} subfolder(s)</span><span>Click a folder to enter, or open this path</span>`;
      } else {
        statusEl.innerHTML = `<span class="new-tag">New path — will be created automatically when opened</span><span></span>`;
      }
    }
    listEl.innerHTML = '';
    if (!data.exists) {
      listEl.innerHTML = `<div style="padding:18px;text-align:center;color:var(--text-muted);font-size:12px;">
        Directory does not exist yet.<br>Click <b>Open / Create Project</b> below to create <code>${htmlEscape(data.path)}</code>.
      </div>`;
      return;
    }
    if (data.dirs.length === 0) {
      listEl.innerHTML = `<div style="padding:16px;text-align:center;color:var(--text-muted);font-size:12px;">No subdirectories here.</div>`;
      return;
    }
    for (const d of data.dirs) {
      const row = document.createElement('div');
      row.className = 'pb-row';
      row.innerHTML = `
        <div class="pb-row-left">
          ${ic('folder')}
          <span class="pb-row-name">${htmlEscape(d.name)}</span>
        </div>
        ${d.is_project ? '<span class="pb-badge">project</span>' : ''}
      `;
      row.onclick = () => browseHostDir(d.path);
      listEl.appendChild(row);
    }
  } catch (e) {
    listEl.innerHTML = `<div style="padding:12px;color:var(--error);font-size:12px;">${htmlEscape(e.message)}</div>`;
  }
}

async function createHostSubdir() {
  const base = (document.getElementById('pb-path-input')?.value || _pbState.currentPath || '').trim();
  const sub = prompt('New folder name inside:\n' + base);
  if (!sub || !sub.trim()) return;
  const full = base.replace(/\/+$/, '') + '/' + sub.trim().replace(/^\/+/, '');
  try {
    const resp = await fetch('/api/fs/mkdir', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path: full }),
    });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.error || 'Could not create directory');
    showToast('Created ' + data.path, 'success', 2000);
    await browseHostDir(data.path);
  } catch (e) {
    showToast('Error: ' + e.message, 'error');
  }
}

async function switchProject(targetPath, opts) {
  opts = opts || {};
  if (state.editorDirty && state.currentFile) {
    if (!confirm('You have unsaved changes in ' + state.currentFile + '. Switch project anyway?')) return false;
  }
  const resp = await fetch('/api/workspace', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      path: targetPath,
      create: opts.create !== false,
      template: opts.template || 'empty',
    }),
  });
  const data = await resp.json();
  if (!resp.ok) throw new Error(data.error || 'Failed to switch project');
  state.recentProjects = data.recent || state.recentProjects;
  state.currentFile = null;
  state.fileContent = '';
  state.editorDirty = false;
  state.undoStack = [];
  state.redoStack = [];
  state.expandedDirs = new Set();
  clearProblems();
  closeSplitDiff();
  setEditorContent('');
  document.getElementById('current-filename').textContent = '(no file open)';
  document.getElementById('unsaved-indicator').textContent = '';
  document.getElementById('save-btn').disabled = true;
  document.getElementById('undo-btn').disabled = true;
  document.getElementById('redo-btn').disabled = true;
  updateWorkspaceUI(data.path, data.name);
  state.fileTree = data.files || [];
  renderTree(state.fileTree, document.getElementById('file-tree'));
  updateStatusBar();
  updateLineNumbers();
  const createdCount = data.scaffold && data.scaffold.created ? data.scaffold.created.length : 0;
  showToast('Project opened: ' + data.name + (createdCount ? ` (+${createdCount} starter files)` : ''), 'success', 2500);
  return true;
}

async function openProjectModal() {
  await loadWorkspaceInfo();
  _pbState = { currentPath: state.workspacePath, parentPath: '', exists: true, template: 'empty' };
  const recentHtml = (state.recentProjects || []).slice(0, 6).map(p => {
    const label = p.replace(/\/+$/, '').split('/').pop() || p;
    const isCur = p === state.workspacePath;
    return `<button type="button" class="pb-chip ${isCur ? 'active' : ''}" data-path="${htmlEscape(p)}" title="${htmlEscape(p)}" onclick="browseHostDir(this.dataset.path)">${ic('folder')}${htmlEscape(label)}</button>`;
  }).join('');

  openModal('Project Workspace', `
    <label>Project Path (enter an existing folder or a brand-new path to create)</label>
    <div class="pb-input-row">
      <input type="text" id="pb-path-input" value="${htmlEscape(state.workspacePath)}" placeholder="/home/user/projects/my-app">
      <button type="button" class="pb-btn" onclick="browseHostDir(document.getElementById('pb-path-input').value.trim())" title="Go to path">Go</button>
      <button type="button" class="pb-btn" onclick="browseHostDir(_pbState.parentPath)" title="Parent directory">${ic('arrow-up')}Up</button>
      <button type="button" class="pb-btn" onclick="createHostSubdir()" title="Create new subfolder here">${ic('folder-plus')}New</button>
    </div>
    <div class="pb-shortcuts">
      <button type="button" class="pb-chip" onclick="browseHostDir(state.homeDir)">${ic('home')}Home</button>
      <button type="button" class="pb-chip" onclick="browseHostDir(state.defaultWorkspace)">${ic('code')}Default</button>
      ${recentHtml}
    </div>
    <div class="pb-status" id="pb-status"></div>
    <div class="pb-list" id="pb-list"></div>
    <label>Optional Starter Structure (adds missing files only, never overwrites existing files)</label>
    <div class="tpl-grid" id="pb-tpl-grid">
      <button type="button" class="tpl-card selected" data-tpl="empty" onclick="selectProjectTemplate('empty')">
        <div class="tpl-title">None / Existing</div>
        <div class="tpl-desc">Open folder as-is or create empty</div>
      </button>
      <button type="button" class="tpl-card" data-tpl="web" onclick="selectProjectTemplate('web')">
        <div class="tpl-title">Web App</div>
        <div class="tpl-desc">index.html, css/, js/, README</div>
      </button>
      <button type="button" class="tpl-card" data-tpl="python" onclick="selectProjectTemplate('python')">
        <div class="tpl-title">Python App</div>
        <div class="tpl-desc">src/, tests/, requirements.txt</div>
      </button>
      <button type="button" class="tpl-card" data-tpl="fullstack" onclick="selectProjectTemplate('fullstack')">
        <div class="tpl-title">Full-Stack</div>
        <div class="tpl-desc">frontend/ + backend/server.py</div>
      </button>
    </div>
  `, async () => {
    const raw = (document.getElementById('pb-path-input')?.value || '').trim();
    if (!raw) { showToast('Project path is required', 'error'); return false; }
    try {
      await switchProject(raw, { create: true, template: _pbState.template });
    } catch (e) {
      showToast('Error: ' + e.message, 'error');
      return false;
    }
  }, { wide: true, confirmLabel: 'Open / Create Project' });

  await browseHostDir(state.workspacePath);
}

function openScaffoldModal() {
  const placeholder = `src/
  components/
    Header.js
    Board.js
  styles/
    main.css
  index.html
tests/
  app.test.js
README.md`;
  openModal('Scaffold Project Structure', `
    <label>Active project: <code>${htmlEscape(state.workspacePath)}</code></label>
    <label style="margin-top:8px;">Paste paths (one per line, e.g. <code>src/api/routes.py</code>) or an indented / ASCII directory tree (folders end with <code>/</code>)</label>
    <textarea id="scaffold-tree-input" rows="11" style="font-family:var(--font-mono);font-size:12px;line-height:1.5;" placeholder="${htmlEscape(placeholder)}"></textarea>
    <div style="font-size:11.5px;color:var(--text-muted);margin-top:-6px;margin-bottom:8px;">
      Existing files will not be overwritten. All intermediate directories are created automatically.
    </div>
  `, async () => {
    const treeText = (document.getElementById('scaffold-tree-input')?.value || '').trim();
    if (!treeText) { showToast('Enter at least one file or folder path', 'error'); return false; }
    try {
      const resp = await fetch('/api/files/batch', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ tree: treeText, overwrite: false }),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || 'Scaffold failed');
      const n = (data.created || []).length;
      const sk = (data.skipped || []).length;
      showToast(`Created ${n} item(s)` + (sk ? ` (${sk} already existed)` : ''), 'success', 2500);
      // Auto-expand top-level folders we just created
      (data.created || []).forEach(p => {
        const seg = p.split('/')[0];
        if (seg && p.includes('/')) state.expandedDirs.add(seg);
      });
      await refreshFileTree();
    } catch (e) {
      showToast('Error: ' + e.message, 'error');
      return false;
    }
  }, { wide: true, confirmLabel: 'Create Structure' });
}

// ═════════════════════════════════════════════════════════════════════════════
// File tree
// ═════════════════════════════════════════════════════════════════════════════
async function refreshFileTree() {
  try {
    const resp = await fetch('/api/files');
    const data = await resp.json();
    state.fileTree = data.files || [];
    if (data.workspace) updateWorkspaceUI(data.workspace, data.workspace_name);
    renderTree(state.fileTree, document.getElementById('file-tree'));
  } catch (e) {
    document.getElementById('file-tree').innerHTML = "<div style='color:var(--error);padding:8px;'>Error loading files</div>";
  }
}

// ── Icon helpers (inline SVG sprite, stroke inherits currentColor) ──
function ic(name, cls) {
  return '<svg class="ic' + (cls ? ' ' + cls : '') + '"><use href="#i-' + name + '"></use></svg>';
}
const FILE_ICONS = {
  js: 'code', jsx: 'code', ts: 'code', tsx: 'code', mjs: 'code', cjs: 'code',
  py: 'code', rb: 'code', go: 'code', rs: 'code', java: 'code', c: 'code', cpp: 'code',
  html: 'code', htm: 'code', css: 'code', scss: 'code', json: 'code', yaml: 'code',
  yml: 'code', toml: 'code', xml: 'code', sh: 'terminal', bash: 'terminal',
  md: 'markdown', markdown: 'markdown', txt: 'file-text', log: 'file-text',
  pdf: 'file-text', doc: 'file-text', docx: 'file-text',
  png: 'image', jpg: 'image', jpeg: 'image', gif: 'image', svg: 'image', webp: 'image'
};
function fileIcon(name) {
  const ext = (String(name).split('.').pop() || '').toLowerCase();
  return FILE_ICONS[ext] || 'file';
}

function renderTree(entries, container, depth) {
  if (depth === undefined) depth = 0;
  container.innerHTML = '';
  if (depth === 0 && (!entries || entries.length === 0)) {
    container.innerHTML = `<div class="tree-empty">
      <span>This project folder is empty.</span>
      <div style="display:flex;gap:6px;">
        <button onclick="newFile()">New File</button>
        <button onclick="openScaffoldModal()">Scaffold Tree</button>
      </div>
    </div>`;
    return;
  }
  for (const entry of entries) {
    const div = document.createElement('div');
    div.className = 'tree-item';
    div.style.paddingLeft = (8 + depth * 14) + 'px';

    if (entry.type === 'directory') {
      const isExpanded = state.expandedDirs.has(entry.path);
      div.classList.add('directory');
      if (isExpanded) div.classList.add('expanded');
      div.dataset.dirPath = entry.path;
      div.innerHTML = `<span class="chev">${ic('chev-right')}</span><span class="icon">${ic(isExpanded ? 'folder-open' : 'folder')}</span> ${htmlEscape(entry.name)}`;
      div.onclick = (e) => { e.stopPropagation(); toggleDir(div, entry); };
      div.oncontextmenu = (e) => { e.preventDefault(); showContextMenu(e, entry); };
      container.appendChild(div);
      const childContainer = document.createElement('div');
      childContainer.className = 'children';
      childContainer.style.display = isExpanded ? 'block' : 'none';
      if (entry.children && entry.children.length > 0) {
        renderTree(entry.children, childContainer, depth + 1);
      }
      container.appendChild(childContainer);
    } else {
      const isActive = entry.path === state.currentFile;
      div.classList.toggle('active', isActive);
      div.innerHTML = `<span class="chev"></span><span class="icon">${ic(fileIcon(entry.name))}</span> ${htmlEscape(entry.name)}`;
      if (isActive && state.editorDirty) {
        div.innerHTML += '<span class="dirty-dot">●</span>';
      }
      div.onclick = () => openFile(entry.path);
      div.oncontextmenu = (e) => { e.preventDefault(); showContextMenu(e, entry); };
      div.dataset.path = entry.path;
      container.appendChild(div);
    }
  }
}

function toggleDir(dirDiv, entry) {
  const children = dirDiv.nextElementSibling;
  if (!children) return;
  const isExpanded = children.style.display !== 'none';
  children.style.display = isExpanded ? 'none' : 'block';
  dirDiv.classList.toggle('expanded', !isExpanded);
  if (isExpanded) state.expandedDirs.delete(entry.path);
  else state.expandedDirs.add(entry.path);
  dirDiv.querySelector('.icon').innerHTML = ic(isExpanded ? 'folder' : 'folder-open');
}

function collapseAll() {
  state.expandedDirs.clear();
  document.querySelectorAll('#file-tree .children').forEach(el => el.style.display = 'none');
  document.querySelectorAll('#file-tree .tree-item.directory').forEach(el => {
    el.classList.remove('expanded');
    const ico = el.querySelector('.icon');
    if (ico) ico.innerHTML = ic('folder');
  });
}

function updateActiveFile(path) {
  for (const item of document.querySelectorAll('#file-tree .tree-item[data-path]')) {
    item.classList.toggle('active', item.dataset.path === path);
  }
}

// ═════════════════════════════════════════════════════════════════════════════
// Context menu
// ═════════════════════════════════════════════════════════════════════════════
function showContextMenu(e, entry) {
  e.preventDefault();
  closeAllDropdowns();
  // Create a temporary context menu
  const existing = document.querySelector('.context-menu');
  if (existing) existing.remove();

  const menu = document.createElement('div');
  menu.className = 'tb-dropdown-menu open context-menu';
  menu.style.position = 'fixed';
  menu.style.left = e.clientX + 'px';
  menu.style.top = e.clientY + 'px';
  menu.style.zIndex = '2000';

  const items = [];
  if (entry.type === 'directory') {
    items.push({ icon: 'file-plus', label: 'New File', action: () => newFileInDir(entry.path) });
    items.push({ icon: 'folder-plus', label: 'New Folder', action: () => newFolderInDir(entry.path) });
    items.push({ icon: 'pen', label: 'Rename', action: () => renameItem(entry) });
    items.push({ icon: 'trash', label: 'Delete', action: () => deleteItem(entry) });
  } else {
    items.push({ icon: 'file', label: 'Open', action: () => openFile(entry.path) });
    items.push({ icon: 'pen', label: 'Rename', action: () => renameItem(entry) });
    items.push({ icon: 'trash', label: 'Delete', action: () => deleteItem(entry) });
    items.push({ icon: 'copy', label: 'Copy Path', action: () => copyPath(entry.path) });
  }

  for (const item of items) {
    const div = document.createElement('div');
    div.className = 'tb-dropdown-item';
    div.innerHTML = `${ic(item.icon)} ${item.label}`;
    div.onclick = () => { menu.remove(); item.action(); };
    menu.appendChild(div);
  }

  document.body.appendChild(menu);

  // Close on click outside
  const close = (ev) => {
    if (!ev.target.closest('.context-menu')) {
      menu.remove();
      document.removeEventListener('click', close);
    }
  };
  setTimeout(() => document.addEventListener('click', close), 0);
}

// ═════════════════════════════════════════════════════════════════════════════
// File operations
// ═════════════════════════════════════════════════════════════════════════════
async function openFile(path) {
  // Save if dirty
  if (state.editorDirty) {
    if (!confirm('Save changes to ' + state.currentFile + '?')) return;
    await saveFile();
  }

  try {
    const resp = await fetch('/api/files/' + encodeURIComponent(path));
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({}));
      showToast('Error: ' + (err.error || resp.statusText), 'error');
      return;
    }
    const text = await resp.text();
    state.currentFile = path;
    state.fileContent = text;
    state.editorDirty = false;
    state.undoStack = [];
    state.redoStack = [];
    clearProblems();
    closeSplitDiff();
    setEditorContent(text);
    setEditorMode(path);
    document.getElementById('current-filename').textContent = path;
    document.getElementById('unsaved-indicator').textContent = '';
    document.getElementById('save-btn').disabled = true;
    document.getElementById('undo-btn').disabled = true;
    document.getElementById('redo-btn').disabled = true;
    updateActiveFile(path);
    updateStatusBar();
    updateLineNumbers();
    loadVersions(path);

    // Auto-preview if enabled
    if (state.settings.autoPreview) {
      updatePreview();
    }
  } catch (e) {
    showToast('Failed to open file: ' + e.message, 'error');
  }
}

async function saveFile() {
  if (!state.currentFile) return;
  const content = getEditorContent();
  try {
    const resp = await fetch('/api/files/' + encodeURIComponent(state.currentFile), {
      method: 'PUT',
      body: content,
    });
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({}));
      showToast('Save error: ' + (err.error || resp.statusText), 'error');
      return;
    }
    state.fileContent = content;
    state.editorDirty = false;
    document.getElementById('unsaved-indicator').textContent = '';
    document.getElementById('save-btn').disabled = true;
    updateStatusBar();
    updateActiveFile(state.currentFile);
    showToast('Saved ' + state.currentFile, 'success', 1500);
  } catch (e) {
    showToast('Failed to save: ' + e.message, 'error');
  }
}

async function newFile() {
  openModal('New File', `
    <label>Filename (or nested path like <code>src/utils/helper.py</code>, <code>Makefile</code>)</label>
    <input type="text" id="modal-input" placeholder="e.g. src/app.js or Makefile">
    <label>Directory (optional, leave empty if included above or root)</label>
    <input type="text" id="modal-dir" placeholder="e.g. src/utils">
  `, async () => {
    const name = document.getElementById('modal-input').value.trim().replace(/^\/+/, '');
    const dir = document.getElementById('modal-dir').value.trim().replace(/^\/+|\/+$/g, '');
    if (!name) { showToast('Filename is required', 'error'); return false; }
    const path = dir ? dir + '/' + name : name;
    try {
      const resp = await fetch('/api/files/' + encodeURIComponent(path), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ type: 'file', content: '' }),
      });
      if (!resp.ok) throw new Error((await resp.json()).error || 'Failed');
      const parts = path.split('/');
      for (let i = 1; i < parts.length; i++) state.expandedDirs.add(parts.slice(0, i).join('/'));
      showToast('Created ' + path, 'success');
      await refreshFileTree();
      await openFile(path);
    } catch (e) {
      showToast('Error: ' + e.message, 'error');
      return false;
    }
  });
}

function newFileInDir(dirPath) {
  openModal('New File in ' + dirPath, `
    <label>Filename (supports nested paths)</label>
    <input type="text" id="modal-input" placeholder="e.g. script.py">
  `, async () => {
    const name = document.getElementById('modal-input').value.trim().replace(/^\/+/, '');
    if (!name) { showToast('Filename is required', 'error'); return false; }
    const path = dirPath + '/' + name;
    try {
      const resp = await fetch('/api/files/' + encodeURIComponent(path), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ type: 'file', content: '' }),
      });
      if (!resp.ok) throw new Error((await resp.json()).error || 'Failed');
      const parts = path.split('/');
      for (let i = 1; i < parts.length; i++) state.expandedDirs.add(parts.slice(0, i).join('/'));
      showToast('Created ' + path, 'success');
      await refreshFileTree();
      await openFile(path);
    } catch (e) {
      showToast('Error: ' + e.message, 'error');
      return false;
    }
  });
}

function newFolder() {
  openModal('New Folder', `
    <label>Folder name (supports nested paths like <code>src/api/v1</code>)</label>
    <input type="text" id="modal-input" placeholder="e.g. src/components">
    <label>Parent directory (optional)</label>
    <input type="text" id="modal-dir" placeholder="e.g. src">
  `, async () => {
    const name = document.getElementById('modal-input').value.trim().replace(/^\/+|\/+$/g, '');
    const dir = document.getElementById('modal-dir').value.trim().replace(/^\/+|\/+$/g, '');
    if (!name) { showToast('Folder name is required', 'error'); return false; }
    const path = dir ? dir + '/' + name : name;
    try {
      const resp = await fetch('/api/files/' + encodeURIComponent(path), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ type: 'directory' }),
      });
      if (!resp.ok) throw new Error((await resp.json()).error || 'Failed');
      const parts = path.split('/');
      for (let i = 1; i <= parts.length; i++) state.expandedDirs.add(parts.slice(0, i).join('/'));
      showToast('Created folder ' + path, 'success');
      await refreshFileTree();
    } catch (e) {
      showToast('Error: ' + e.message, 'error');
      return false;
    }
  });
}

function newFolderInDir(dirPath) {
  openModal('New Folder in ' + dirPath, `
    <label>Folder name (supports nested paths)</label>
    <input type="text" id="modal-input" placeholder="e.g. utils">
  `, async () => {
    const name = document.getElementById('modal-input').value.trim().replace(/^\/+|\/+$/g, '');
    if (!name) { showToast('Folder name is required', 'error'); return false; }
    const path = dirPath + '/' + name;
    try {
      const resp = await fetch('/api/files/' + encodeURIComponent(path), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ type: 'directory' }),
      });
      if (!resp.ok) throw new Error((await resp.json()).error || 'Failed');
      const parts = path.split('/');
      for (let i = 1; i <= parts.length; i++) state.expandedDirs.add(parts.slice(0, i).join('/'));
      showToast('Created folder ' + path, 'success');
      await refreshFileTree();
    } catch (e) {
      showToast('Error: ' + e.message, 'error');
      return false;
    }
  });
}

function renameItem(entry) {
  openModal('Rename ' + entry.name, `
    <label>New name</label>
    <input type="text" id="modal-input" value="${htmlEscape(entry.name)}">
  `, async () => {
    const newName = document.getElementById('modal-input').value.trim();
    if (!newName) { showToast('Name is required', 'error'); return; }
    try {
      const resp = await fetch('/api/files/' + encodeURIComponent(entry.path) + '/rename', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: newName }),
      });
      if (!resp.ok) throw new Error((await resp.json()).error || 'Failed');
      showToast('Renamed to ' + newName, 'success');
      await refreshFileTree();
      if (state.currentFile === entry.path) {
        const parent = entry.path.includes('/') ? entry.path.split('/').slice(0, -1).join('/') : '';
        state.currentFile = parent ? parent + '/' + newName : newName;
      }
    } catch (e) {
      showToast('Error: ' + e.message, 'error');
    }
  });
}

async function deleteItem(entry) {
  if (!confirm('Delete ' + entry.path + '?')) return;
  try {
    const resp = await fetch('/api/files/' + encodeURIComponent(entry.path), { method: 'DELETE' });
    if (!resp.ok) throw new Error((await resp.json()).error || 'Failed');
    showToast('Deleted ' + entry.path, 'success');
    if (state.currentFile === entry.path) {
      state.currentFile = null;
      setEditorContent('');
      document.getElementById('current-filename').textContent = '(no file open)';
      document.getElementById('unsaved-indicator').textContent = '';
      document.getElementById('save-btn').disabled = true;
      updateStatusBar();
    }
    await refreshFileTree();
  } catch (e) {
    showToast('Error: ' + e.message, 'error');
  }
}

function copyPath(path) {
  navigator.clipboard.writeText(path).then(() => {
    showToast('Copied: ' + path, 'success', 1500);
  }).catch(() => {
    showToast('Failed to copy', 'error');
  });
}

// ═════════════════════════════════════════════════════════════════════════════
// Editor
// ═════════════════════════════════════════════════════════════════════════════
// ── CodeMirror editor (same component as the YAML config editor) ──
let cmEditor = null;
let _suppressChange = false;

function modeForFile(path) {
  if (!path) return null;
  const ext = path.split('.').pop().toLowerCase();
  const map = {
    py: 'python', pyw: 'python',
    js: 'javascript', mjs: 'javascript', json: {name: 'javascript', json: true},
    html: 'htmlmixed', htm: 'htmlmixed', xml: 'xml', svg: 'xml',
    css: 'css', md: 'markdown', markdown: 'markdown',
    yaml: 'yaml', yml: 'yaml',
  };
  return map[ext] || null;
}

function setEditorMode(path) {
  if (cmEditor) cmEditor.setOption('mode', modeForFile(path) || 'text/plain');
}

function getEditorContent() {
  return cmEditor ? cmEditor.getValue() : document.getElementById('editor').value;
}

function setEditorContent(v) {
  if (cmEditor) { _suppressChange = true; cmEditor.setValue(v || ''); _suppressChange = false; }
  else { document.getElementById('editor').value = v || ''; }
}

function getCursorPos() {
  if (cmEditor) return cmEditor.indexFromPos(cmEditor.getCursor());
  return document.getElementById('editor').selectionStart || 0;
}

function setCursorPos(pos) {
  if (cmEditor) { cmEditor.setCursor(cmEditor.posFromIndex(pos)); cmEditor.focus(); }
  else { const e = document.getElementById('editor'); e.selectionStart = e.selectionEnd = pos; }
}

function initCodeMirror() {
  if (typeof CodeMirror === 'undefined') return;  // vendor failed — fall back to plain textarea
  const ta = document.getElementById('editor');
  cmEditor = CodeMirror.fromTextArea(ta, {
    lineNumbers: true,
    mode: modeForFile(state.currentFile) || 'text/plain',
    indentUnit: 2, indentWithTabs: false, tabSize: 2,
    lineWrapping: false,
  });
  document.getElementById('line-numbers').style.display = 'none';
  cmEditor.on('change', () => {
    if (_suppressChange) return;
    if (!state.undoStack.length && state.currentFile) pushUndo();
    editorDirtyCheck();
  });
  cmEditor.on('cursorActivity', updateStatusBar);
  setTimeout(() => cmEditor.refresh(), 0);
}

function updateLineNumbers() {
  if (cmEditor) {
    cmEditor.setOption('lineNumbers', !!state.settings.lineNumbers);
    return;
  }
  const container = document.getElementById('line-numbers');
  const editor = document.getElementById('editor');
  if (!state.settings.lineNumbers) {
    container.style.display = 'none';
    editor.style.paddingLeft = '20px';
    return;
  }
  container.style.display = 'block';
  editor.style.paddingLeft = '64px';
  const lines = getEditorContent().split('\n').length;
  let html = '';
  for (let i = 1; i <= lines; i++) html += '<span>' + i + '</span>';
  container.innerHTML = html;
}

function updateStatusBar() {
  const text = getEditorContent();
  const cursorPos = getCursorPos();
  let line = 1, col = 1;
  for (let i = 0; i < cursorPos; i++) {
    if (text[i] === '\n') { line++; col = 1; }
    else { col++; }
  }

  document.getElementById('status-filename').textContent = state.currentFile || '(no file)';
  document.getElementById('status-dirty').textContent = state.editorDirty ? '● modified' : '';
  document.getElementById('status-cursor').textContent = `Ln ${line}, Col ${col}`;

  // Detect language
  if (state.currentFile) {
    const ext = state.currentFile.split('.').pop().toLowerCase();
    const langMap = {
      py: 'Python', js: 'JavaScript', ts: 'TypeScript', html: 'HTML', css: 'CSS',
      json: 'JSON', xml: 'XML', yaml: 'YAML', yml: 'YAML', md: 'Markdown',
      c: 'C', cpp: 'C++', h: 'C', java: 'Java', rs: 'Rust', go: 'Go',
      rb: 'Ruby', sh: 'Shell', php: 'PHP', sql: 'SQL', r: 'R',
    };
    document.getElementById('status-language').textContent = langMap[ext] || 'Plain Text';
  } else {
    document.getElementById('status-language').textContent = 'Plain Text';
  }
}

function pushUndo() {
  state.undoStack.push({ content: state.fileContent, cursor: getCursorPos() });
  state.redoStack = [];
  document.getElementById('undo-btn').disabled = false;
  document.getElementById('redo-btn').disabled = true;
}

function undoEdit() {
  if (state.undoStack.length === 0) return;
  state.redoStack.push({ content: getEditorContent(), cursor: getCursorPos() });
  const prev = state.undoStack.pop();
  setEditorContent(prev.content);
  setCursorPos(prev.cursor);
  editorDirtyCheck();
  document.getElementById('undo-btn').disabled = state.undoStack.length === 0;
  document.getElementById('redo-btn').disabled = false;
}

function redoEdit() {
  if (state.redoStack.length === 0) return;
  state.undoStack.push({ content: getEditorContent(), cursor: getCursorPos() });
  const next = state.redoStack.pop();
  setEditorContent(next.content);
  setCursorPos(next.cursor);
  editorDirtyCheck();
  document.getElementById('undo-btn').disabled = false;
  document.getElementById('redo-btn').disabled = state.redoStack.length === 0;
}

function editorDirtyCheck() {
  state.editorDirty = state.currentFile ? getEditorContent() !== state.fileContent : false;
  document.getElementById('unsaved-indicator').textContent = state.editorDirty ? '● unsaved' : '';
  document.getElementById('save-btn').disabled = !state.editorDirty || !state.currentFile;
  updateLineNumbers();
  updateStatusBar();
  updateActiveFile(state.currentFile);
}

// ═════════════════════════════════════════════════════════════════════════════
// Preview
// ═════════════════════════════════════════════════════════════════════════════
function togglePreview() {
  state.previewActive = !state.previewActive;
  document.getElementById('preview-pane').classList.toggle('active', state.previewActive);
  document.getElementById('preview-btn').classList.toggle('active', state.previewActive);
  if (state.previewActive) updatePreview();
}

function focusPreviewFrame() {
  const frame = document.getElementById('preview-frame');
  if (!frame || !state.previewActive) return;
  try { frame.focus(); } catch (e) { /* ignore */ }
  try { frame.contentWindow && frame.contentWindow.focus(); } catch (e) { /* ignore */ }
}
document.addEventListener('click', (e) => {
  const frame = document.getElementById('preview-frame');
  if (frame && state.previewActive && (e.target === frame || frame.contains(e.target))) focusPreviewFrame();
});

async function updatePreview() {
  if (!state.currentFile || !state.previewActive) return;
  const content = getEditorContent();
  // Problems describe the code that was just rendered — start a fresh set.
  clearProblems();
  try {
    const resp = await fetch('/api/preview', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path: state.currentFile, content: content }),
    });
    if (!resp.ok) return;
    const data = await resp.json();
    if (data.content_type === 'text/html') {
      document.getElementById('preview-frame').srcdoc = data.content;
      focusPreviewFrame();
    } else if (data.content_type === 'image') {
      document.getElementById('preview-frame').srcdoc = `<img src="data:image/png;base64,${data.content}" style="max-width:100%">`;
    } else {
      document.getElementById('preview-frame').srcdoc = `<pre>${htmlEscape(data.content)}</pre>`;
    }
  } catch (e) {
    // silent
  }
}

// ═════════════════════════════════════════════════════════════════════════════
// Tab switching (Edit / Preview / Diff)
// ═════════════════════════════════════════════════════════════════════════════
function switchTab(tab) {
  document.querySelectorAll('#tabbar .tab').forEach(t => t.classList.remove('active'));
  document.querySelector(`#tabbar .tab[data-tab="${tab}"]`).classList.add('active');

  document.getElementById('editor-pane').style.display = tab === 'edit' ? 'flex' : 'none';
  document.getElementById('editor-row').style.display = tab === 'edit' ? 'flex' : 'none';
  document.getElementById('preview-pane').classList.toggle('active', tab === 'preview');
  document.getElementById('diff-view').classList.toggle('active', tab === 'diff');
  state.previewActive = (tab === 'preview');
  document.getElementById('preview-btn').classList.toggle('active', state.previewActive);

  if (tab === 'preview') updatePreview();
  else if (tab === 'edit') {
    document.getElementById('preview-pane').classList.remove('active');
    // CodeMirror does not repaint while hidden — refresh, then re-apply the
    // error marks (twice: the first pass can be dropped by the repaint).
    if (cmEditor) {
      setTimeout(() => { cmEditor.refresh(); applyErrorMarks(); }, 30);
      setTimeout(() => { cmEditor.refresh(); applyErrorMarks(); }, 300);
    }
  }
}

// ═════════════════════════════════════════════════════════════════════════════
// Run
// ═════════════════════════════════════════════════════════════════════════════
async function runFile() {
  if (!state.currentFile) {
    appendConsole('No file open. Select a file from the explorer first.\n');
    return;
  }

  // Auto-save before run
  if (state.editorDirty && state.settings.autoSave) {
    await saveFile();
  }

  const btns = [document.getElementById('run-btn'), document.getElementById('run-btn2')];
  btns.forEach(b => { if (b) { b.disabled = true; b.innerHTML = ic('hourglass') + '<span class="label">Running…</span>'; } });

  const timestamp = new Date().toLocaleTimeString();
  appendConsole(`[${timestamp}] $ python3 ${state.currentFile}\n`);

  try {
    const resp = await fetch('/api/run', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path: state.currentFile, timeout: state.settings.timeout }),
    });
    const result = await resp.json();
    if (result.stdout) appendConsole(result.stdout, 'stdout');
    if (result.stderr) { appendConsole(result.stderr, 'stderr'); collectRunErrors(result.stderr); }
    if (result.timed_out) appendConsole('⚠ Process timed out\n', 'stderr');
    const exitClass = result.returncode === 0 ? 'success' : 'fail';
    appendConsole(`→ exit code: ${result.returncode}\n\n`, exitClass);
  } catch (e) {
    appendConsole('Error: ' + e.message + '\n', 'stderr');
  } finally {
    btns.forEach(b => { if (b) { b.disabled = false; b.innerHTML = ic('play') + '<span class="label">Run</span>'; } });
  }
}

function appendConsole(text, className = '') {
  const el = document.getElementById('console-output');
  const span = document.createElement('span');
  span.className = className;
  span.textContent = text;
  el.appendChild(span);
  el.scrollTop = el.scrollHeight;
}

function clearConsole() {
  document.getElementById('console-output').innerHTML = '';
}

// ═════════════════════════════════════════════════════════════════════════════
// Version history
// ═════════════════════════════════════════════════════════════════════════════
function toggleVersionPanel() {
  const panel = document.getElementById('version-panel');
  panel.classList.toggle('open');
  if (panel.classList.contains('open') && state.currentFile) {
    loadVersions(state.currentFile);
  }
}

async function loadVersions(path) {
  try {
    const resp = await fetch('/api/versions?path=' + encodeURIComponent(path));
    if (!resp.ok) return;
    const data = await resp.json();
    state.versions = data.versions || [];
    renderVersions();
  } catch (e) {
    // silent
  }
}

function renderVersions() {
  const list = document.getElementById('version-list');
  if (state.versions.length === 0) {
    list.innerHTML = '<div style="padding:12px;color:var(--text-dim);font-size:12px;">No versions saved yet. Click 📸 to save a snapshot.</div>';
    return;
  }
  list.innerHTML = '';
  for (const v of state.versions) {
    const div = document.createElement('div');
    div.className = 'version-item';
    const date = new Date(v.timestamp);
    div.innerHTML = `
      <div class="info">
        <div class="label">${htmlEscape(v.label || 'Snapshot')}</div>
        <div class="time">${date.toLocaleString()}</div>
      </div>
      <div class="actions">
        <button onclick="restoreVersion('${v.id}')" title="Restore">↩</button>
        <button onclick="diffVersion('${v.id}')" title="Diff">⇄</button>
      </div>
    `;
    list.appendChild(div);
  }
}

async function saveVersion() {
  if (!state.currentFile) { showToast('No file open', 'warning'); return; }
  const content = getEditorContent();
  try {
    const resp = await fetch('/api/versions', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path: state.currentFile, content: content, label: '' }),
    });
    if (!resp.ok) throw new Error((await resp.json()).error || 'Failed');
    showToast('Version snapshot saved', 'success', 1500);
    await loadVersions(state.currentFile);
  } catch (e) {
    showToast('Error: ' + e.message, 'error');
  }
}

async function restoreVersion(versionId) {
  if (!confirm('Restore this version? Current changes will be lost.')) return;
  try {
    const resp = await fetch('/api/versions/' + versionId);
    if (!resp.ok) throw new Error('Failed');
    const data = await resp.json();
    setEditorContent(data.content);
    state.fileContent = data.content;
    state.editorDirty = false;
    state.undoStack = [];
    state.redoStack = [];
    document.getElementById('unsaved-indicator').textContent = '';
    document.getElementById('save-btn').disabled = true;
    updateLineNumbers();
    updateStatusBar();
    showToast('Restored version', 'success');
  } catch (e) {
    showToast('Error: ' + e.message, 'error');
  }
}

async function diffVersion(versionId) {
  try {
    const resp = await fetch('/api/versions/' + versionId + '/diff?current_path=' + encodeURIComponent(state.currentFile));
    if (!resp.ok) throw new Error('Failed');
    const data = await resp.json();
    document.getElementById('diff-content').textContent = data.diff;
    document.getElementById('diff-view').classList.add('active');
    document.getElementById('editor-pane').style.display = 'none';
    document.getElementById('preview-pane').classList.remove('active');
    document.querySelectorAll('#tabbar .tab').forEach(t => t.classList.remove('active'));
    document.querySelector('#tabbar .tab[data-tab="diff"]').classList.add('active');
    document.getElementById('diff-tab').style.display = '';
    showToast('Diff loaded', 'info', 1500);
  } catch (e) {
    showToast('Error: ' + e.message, 'error');
  }
}

// ═════════════════════════════════════════════════════════════════════════════
// Export
// ═════════════════════════════════════════════════════════════════════════════
async function exportFile(format) {
  if (!state.currentFile) { showToast('No file open', 'warning'); return; }
  const content = getEditorContent();
  try {
    const resp = await fetch('/api/export', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path: state.currentFile, content: content, format: format }),
    });
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({}));
      showToast(err.error || 'Export failed', 'error');
      return;
    }
    // Trigger download
    const blob = await resp.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    const baseName = state.currentFile.replace(/\.\w+$/, '');
    const extMap = { pdf: '.pdf', markdown: '.md', docx: '.docx', txt: '.txt' };
    a.download = baseName + (extMap[format] || '.txt');
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
    showToast('Exported as ' + format, 'success', 1500);
  } catch (e) {
    showToast('Error: ' + e.message, 'error');
  }
}

// ═════════════════════════════════════════════════════════════════════════════
// Actions (writing/coding shortcuts)
// ═════════════════════════════════════════════════════════════════════════════
async function doAction(action) {
  if (!state.currentFile) { showToast('No file open', 'warning'); return; }
  const before = getEditorContent();
  const errors = state.problems
    .filter(p => p.level !== 'log')
    .map(p => ({ level: p.level, message: p.message, line: p.line, location: p.location }));
  closeAllDropdowns();
  showToast('Running action: ' + action.replace(/_/g, ' '), 'info', 2000);

  try {
    const resp = await fetch('/api/action', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        action: action,
        path: state.currentFile,
        content: before,
        errors: errors,
      }),
    });
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({}));
      showToast(err.error || 'Action failed', 'error');
      return;
    }
    const data = await resp.json();
    if (data.message) {
      appendConsole(data.message + '\n');
    }
    if (data.content && data.content !== before) {
      pushUndo();
      setEditorContent(data.content);
      editorDirtyCheck();
      applyErrorMarks();
      showToast('Action applied: ' + action.replace(/_/g, ' '), 'success', 2000);
      if (state.settings.diffAfterEdit) {
        await openSplitDiff(before, data.content, action);
      }
      if (state.previewActive) updatePreview();
    } else if (data.content) {
      showToast('No changes returned', 'info', 2000);
    }
  } catch (e) {
    showToast('Error: ' + e.message, 'error');
  }
}

// ═════════════════════════════════════════════════════════════════════════════
// Chat
// ═════════════════════════════════════════════════════════════════════════════
let chatPending = false;
let chatController = null;
let chatConversationId = null;
let chatGeneration = 0;

async function sendChat() {
  const input = document.getElementById('chat-input');

  // While the model is working, the button reads "Stop" and aborts the request.
  if (chatPending) {
    if (chatController) chatController.abort();
    return;
  }

  const text = input.value.trim();
  if (!text) return;

  chatPending = true;
  const generation = chatGeneration;
  chatController = new AbortController();
  setChatButton('stop');
  state.chatMessages.push({role: 'user', content: text});
  addChatMessage('user', text);
  input.value = '';
  input.style.height = 'auto';
  addChatThinking();

  try {
    const resp = await fetch('/api/chat', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({
        messages: state.chatMessages,
        conversation_id: chatConversationId,
        active_file: state.currentFile || '',
      }),
      signal: chatController.signal,
    });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.error || `Chat request failed (HTTP ${resp.status})`);
    if (typeof data.reply !== 'string') throw new Error('Chat response has no reply');
    // Clearing chat while an older request is in flight starts a fresh conversation.
    if (generation !== chatGeneration) return;
    if (data.conversation_id) chatConversationId = data.conversation_id;
    state.chatMessages.push({role: 'assistant', content: data.reply});
    addChatMessage('assistant', data.reply, data.file_blocks || []);
    // Refresh file tree in case the model created/modified files via Mneme tools
    refreshFileTree();
  } catch (e) {
    if (generation === chatGeneration) {
      if (e.name === 'AbortError') {
        // User pressed Stop — keep their message so the model can still answer it
        // later, but note the interruption.
        addChatMessage('system', 'Stopped.');
      } else {
        // Failed turns should not pollute the context sent with the next attempt.
        state.chatMessages.pop();
        addChatMessage('error', 'Chat error: ' + e.message);
      }
    }
  } finally {
    removeChatThinking();
    chatPending = false;
    chatController = null;
    setChatButton('send');
  }
}

function setChatButton(mode) {
  const btn = document.getElementById('chat-send');
  if (mode === 'stop') { btn.textContent = 'Stop'; btn.classList.add('stop'); }
  else { btn.textContent = 'Send'; btn.classList.remove('stop'); }
}

function addChatThinking() {
  removeChatThinking();
  const container = document.getElementById('chat-messages');
  const div = document.createElement('div');
  div.className = 'chat-msg assistant thinking';
  div.id = 'chat-thinking';
  div.innerHTML = `<div class="role">${ic('sparkles')}Assistant</div>
    <div class="content"><span class="dot"></span><span class="dot"></span><span class="dot"></span></div>`;
  container.appendChild(div);
  container.scrollTop = container.scrollHeight;
}

function removeChatThinking() {
  const el = document.getElementById('chat-thinking');
  if (el) el.remove();
}

const _chatFileBlockStore = [];

function addChatMessage(role, content, fileBlocks) {
  const container = document.getElementById('chat-messages');
  const div = document.createElement('div');
  div.className = 'chat-msg ' + role;
  const roleIcon = role === 'user' ? 'message' : role === 'error' ? 'alert' : role === 'system' ? 'info' : 'sparkles';
  let fileCardHtml = '';
  if (role === 'assistant' && Array.isArray(fileBlocks) && fileBlocks.length > 0) {
    const idx = _chatFileBlockStore.push(fileBlocks) - 1;
    const listHtml = fileBlocks.map(f => htmlEscape(f.path)).join('<br>');
    fileCardHtml = `<div class="chat-file-card">
      <div style="font-size:11px;color:var(--text-dim);">Detected ${fileBlocks.length} project file(s):</div>
      <div class="cfc-list">${listHtml}</div>
      <button class="cfc-apply" onclick="applyChatFiles(${idx})">${ic('layers')}Write ${fileBlocks.length} file(s) to project</button>
    </div>`;
  }
  div.innerHTML = `
    <div class="role">${ic(roleIcon)}${role === 'user' ? 'You' : role === 'error' ? 'Error' : role === 'system' ? 'System' : 'Assistant'}</div>
    <div class="content">${htmlEscape(content)}</div>
    ${fileCardHtml}
    ${role === 'assistant' ? `<div class="actions">
      <button onclick="applyToEditor(this)" title="Apply to editor">${ic('pen')}Apply</button>
      <button onclick="copyMessage(this)" title="Copy">${ic('copy')}Copy</button>
    </div>` : ''}
  `;
  container.appendChild(div);
  container.scrollTop = container.scrollHeight;
}

async function applyChatFiles(storeIdx) {
  const blocks = _chatFileBlockStore[storeIdx];
  if (!blocks || !blocks.length) return;
  try {
    const resp = await fetch('/api/files/batch', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ files: blocks, overwrite: true }),
    });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.error || 'Batch write failed');
    const total = (data.created || []).length + (data.updated || []).length;
    blocks.forEach(b => {
      const parts = String(b.path || '').split('/');
      for (let i = 1; i < parts.length; i++) state.expandedDirs.add(parts.slice(0, i).join('/'));
    });
    await refreshFileTree();
    showToast(`Wrote ${total} file(s) into ${state.workspaceName}`, 'success', 2500);
    if (!state.currentFile && blocks[0] && blocks[0].path) {
      await openFile(blocks[0].path);
    }
  } catch (e) {
    showToast('Error writing files: ' + e.message, 'error');
  }
}

function applyToEditor(btn) {
  const content = btn.closest('.chat-msg').querySelector('.content').textContent;
  pushUndo();
  setEditorContent(content);
  editorDirtyCheck();
  showToast('Applied to editor', 'success', 1500);
}

function copyMessage(btn) {
  const content = btn.closest('.chat-msg').querySelector('.content').textContent;
  navigator.clipboard.writeText(content).then(() => {
    showToast('Copied', 'success', 1000);
  });
}

function clearChat() {
  chatGeneration++;
  if (chatController) chatController.abort();
  state.chatMessages = [];
  chatConversationId = null;
  document.getElementById('chat-messages').innerHTML = `
    <div class="chat-msg system">
      <div class="role">${ic('info')}System</div>
      <div class="content">Chat cleared. Start a new conversation.</div>
    </div>
  `;
}

// Chat input auto-resize
document.getElementById('chat-input').addEventListener('input', function() {
  this.style.height = 'auto';
  this.style.height = Math.min(this.scrollHeight, 240) + 'px';
});

// Chat send on Enter (Shift+Enter for newline)
document.getElementById('chat-input').addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault();
    sendChat();
  }
});

// ═════════════════════════════════════════════════════════════════════════════
// Settings
// ═════════════════════════════════════════════════════════════════════════════
function toggleSettingsPanel() {
  document.getElementById('settings-panel').classList.toggle('open');
}

function applySettings() {
  state.settings.fontSize = parseInt(document.getElementById('setting-font-size').value) || 13;
  state.settings.tabSize = parseInt(document.getElementById('setting-tab-size').value) || 4;
  state.settings.lineNumbers = document.getElementById('setting-line-numbers').checked;
  state.settings.wordWrap = document.getElementById('setting-word-wrap').checked;
  state.settings.theme = document.getElementById('setting-theme').value;
  state.settings.autoPreview = document.getElementById('setting-auto-preview').checked;
  state.settings.timeout = parseInt(document.getElementById('setting-timeout').value) || 30;
  state.settings.autoSave = document.getElementById('setting-auto-save').checked;
  const capEl = document.getElementById('setting-capture-console');
  if (capEl) state.settings.captureConsole = capEl.checked;
  const capLogsEl = document.getElementById('setting-capture-logs');
  if (capLogsEl) state.settings.captureLogs = capLogsEl.checked;
  const diffEl = document.getElementById('setting-diff-after-edit');
  if (diffEl) state.settings.diffAfterEdit = diffEl.checked;

  const editor = document.getElementById('editor');
  editor.style.fontSize = state.settings.fontSize + 'px';
  editor.style.tabSize = state.settings.tabSize;
  editor.style.whiteSpace = state.settings.wordWrap ? 'pre-wrap' : 'pre';
  if (cmEditor) {
    cmEditor.setOption('tabSize', state.settings.tabSize);
    cmEditor.setOption('lineWrapping', !!state.settings.wordWrap);
    const wrap = document.querySelector('.CodeMirror');
    if (wrap) wrap.style.fontSize = state.settings.fontSize + 'px';
    cmEditor.refresh();
  }

  // Theme — all colours live in CSS custom properties keyed off data-theme.
  document.documentElement.setAttribute('data-theme', state.settings.theme === 'light' ? 'light' : 'dark');

  updateLineNumbers();
}

// ═════════════════════════════════════════════════════════════════════════════
// Resize handlers
// ═════════════════════════════════════════════════════════════════════════════
function makeResizable(handleId, targetId, edge) {
  // Position-based resizing: the pane's new size is computed directly from
  // the pointer position relative to the pane's anchored edge — no delta
  // math and no inversion flags.
  //   edge='left'   : sidebar, anchored at viewport left; width = pointerX
  //   edge='right'  : chat pane, anchored at viewport right; width = winW - pointerX
  //   edge='bottom' : console pane, anchored at viewport bottom; height = winH - pointerY
  const handle = document.getElementById(handleId);
  const target = document.getElementById(targetId);
  if (!handle || !target) return;
  const isRow = (edge === 'bottom');
  const minSize = isRow ? 80 : 150;

  const clampAndApply = (px) => {
    const maxPx = isRow ? window.innerHeight - 200 : window.innerWidth - 300;
    const size = Math.min(Math.max(px, minSize), Math.max(maxPx, minSize));
    if (isRow) target.style.height = size + 'px';
    else target.style.width = size + 'px';
    try { localStorage.setItem('canvas-size-' + targetId, Math.round(size)); } catch (e) {}
    return size;
  };

  // Pointer-capture based dragging: setPointerCapture() routes ALL
  // subsequent pointer events to this handle — including events that
  // occur while the pointer is over an iframe (which normally swallows
  // them). So pointerup always lands here and a drag can never "stick"
  // when released while hovering the preview pane.
  let activePid = null;
  const onMove = (ev) => {
    if (edge === 'left') clampAndApply(ev.clientX);
    else if (edge === 'right') clampAndApply(window.innerWidth - ev.clientX);
    else clampAndApply(window.innerHeight - ev.clientY);
  };
  const stopDrag = () => {
    try {
      if (activePid !== null && handle.hasPointerCapture &&
          handle.hasPointerCapture(activePid)) {
        handle.releasePointerCapture(activePid);
      }
    } catch (err) {}
    activePid = null;
    handle.classList.remove('active');
    document.body.style.cursor = '';
    document.body.style.userSelect = '';
    try { handle.removeEventListener('pointermove', onMove); } catch (err) {}
    try { handle.removeEventListener('pointerup', stopDrag); } catch (err) {}
    try { handle.removeEventListener('pointercancel', stopDrag); } catch (err) {}
    try { window.removeEventListener('blur', stopDrag); } catch (err) {}
  };
  handle.addEventListener('pointerdown', (e) => {
    e.preventDefault();
    activePid = e.pointerId;
    try { handle.setPointerCapture(activePid); } catch (err) {}
    handle.classList.add('active');
    document.body.style.cursor = isRow ? 'row-resize' : 'col-resize';
    document.body.style.userSelect = 'none';
    handle.addEventListener('pointermove', onMove);
    handle.addEventListener('pointerup', stopDrag);
    handle.addEventListener('pointercancel', stopDrag);
    window.addEventListener('blur', stopDrag);
  });

  // Restore persisted size (if any) once panes are laid out.
  try {
    const saved = localStorage.getItem('canvas-size-' + targetId);
    if (saved) clampAndApply(parseInt(saved, 10));
  } catch (e) {}
}
makeResizable('sidebar-resize', 'sidebar', 'left');
makeResizable('chat-resize', 'chat-pane', 'right');
makeResizable('console-resize', 'console-pane', 'bottom');

function togglePane(paneId) {
  const pane = document.getElementById(paneId);
  if (!pane) return;
  const collapsed = pane.classList.toggle('collapsed');
  // Hide the pane's resize handle too so a collapsed pane leaves no dead strip.
  const handleMap = { 'sidebar': 'sidebar-resize', 'chat-pane': 'chat-resize', 'console-pane': 'console-resize' };
  const handleId = handleMap[paneId];
  if (handleId) {
    const h = document.getElementById(handleId);
    if (h) h.style.display = collapsed ? 'none' : '';
  }
  // Give the flex layout (and CodeMirror, once wired) a tick to reflow.
  setTimeout(() => { if (window.cmEditor) cmEditor.refresh(); }, 60);
}

// ═════════════════════════════════════════════════════════════════════════════
// Keyboard shortcuts
// ═════════════════════════════════════════════════════════════════════════════
document.addEventListener('keydown', (e) => {
  const ctrl = e.ctrlKey || e.metaKey;

  // Ctrl+S = save
  if (ctrl && e.key === 's') {
    e.preventDefault();
    saveFile();
  }
  // Ctrl+Enter = run
  if (ctrl && e.key === 'Enter') {
    e.preventDefault();
    runFile();
  }
  // Ctrl+Z = undo
  if (ctrl && !e.shiftKey && e.key === 'z') {
    e.preventDefault();
    undoEdit();
  }
  // Ctrl+Shift+Z = redo
  if (ctrl && e.shiftKey && e.key === 'z') {
    e.preventDefault();
    redoEdit();
  }
  // Ctrl+N = new file
  if (ctrl && e.key === 'n') {
    e.preventDefault();
    newFile();
  }
  // Escape = close panels
  if (e.key === 'Escape') {
    document.getElementById('version-panel').classList.remove('open');
    document.getElementById('settings-panel').classList.remove('open');
    closeModal();
    closeAllDropdowns();
  }
});

// ═════════════════════════════════════════════════════════════════════════════
// Editor event listeners
// ═════════════════════════════════════════════════════════════════════════════
document.addEventListener('DOMContentLoaded', () => {
  // Replace the plain <textarea> with CodeMirror (same viewer as the YAML config
  // editor). The change + cursor handlers are wired inside initCodeMirror; this
  // only needs to fire once.
  initCodeMirror();
  renderProblems();
  applySettings();   // apply saved/default settings (theme, font size, toggles) on boot

  // Initial load
  loadWorkspaceInfo().then(() => refreshFileTree());
  updateStatusBar();
  updateLineNumbers();
  document.getElementById('status-indent').textContent = 'Spaces: 4';
});
</script>
</body>
</html>
"""


def serve_html():
    """Return the full HTML page for the canvas workspace UI."""
    return HTML_PAGE


# ──────────────────────────────────────────────────────────────────────────────
# HTTP request handler
# ──────────────────────────────────────────────────────────────────────────────

def _ai_transform(proxy_url, system_prompt, content, max_tokens=4096):
    """Send a transformation request to the managing Mneme proxy.
    Returns (reply_text, model_name). Raises RuntimeError on failure."""
    base = proxy_url.rstrip("/")
    headers = {"Content-Type": "application/json"}
    api_token = os.environ.get("MNEME_API_TOKEN", "")
    if api_token:
        headers["Authorization"] = "Bearer " + api_token
    with urlopen(Request(base + "/providers", headers=headers), timeout=10) as response:
        model = json.load(response).get("current_model")
    if not isinstance(model, str) or not model:
        raise RuntimeError("Proxy did not report a current_model")
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": content},
        ],
        "stream": False,
        "max_tokens": max_tokens,
    }
    request = Request(
        base + "/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers=headers, method="POST",
    )
    with urlopen(request, timeout=600) as response:
        completion = json.load(response)
    reply = completion["choices"][0]["message"]["content"]
    if not isinstance(reply, str) or not reply.strip():
        raise RuntimeError("Proxy returned an empty completion")
    return reply.strip(), model

class CanvasHTTPHandler(BaseHTTPRequestHandler):
    """HTTP handler for the canvas workspace server."""

    # Shared state set by create_server
    _default_workspace_dir = ""
    run_lock = threading.Lock()
    last_run_result = {}  # most recent /api/run output, injected into chat context
    proxy_url = "http://localhost:8080"  # overridden by --proxy-url when extension-managed

    @property
    def workspace_dir(self):
        ws = getattr(self.server, "workspace_state", None)
        if ws is not None:
            return ws["workspace_dir"]
        return self._default_workspace_dir

    @workspace_dir.setter
    def workspace_dir(self, value):
        ws = getattr(self.server, "workspace_state", None)
        if ws is not None:
            ws["workspace_dir"] = value
        else:
            self._default_workspace_dir = value

    def _serve_preview_asset(self, rel_path):
        """Serve a workspace file with its MIME type for multi-file HTML previews."""
        full_path = resolve_workspace_path(self.workspace_dir, rel_path)
        if full_path is None or not os.path.isfile(full_path):
            self._send_error("Asset not found", 404)
            return
        ctype, _ = mimetypes.guess_type(full_path)
        if not ctype:
            ext = os.path.splitext(full_path)[1].lower()
            ctype = {
                ".js": "application/javascript; charset=utf-8",
                ".mjs": "application/javascript; charset=utf-8",
                ".css": "text/css; charset=utf-8",
                ".svg": "image/svg+xml",
                ".json": "application/json; charset=utf-8",
                ".wasm": "application/wasm",
            }.get(ext, "application/octet-stream")
        try:
            with open(full_path, "rb") as f:
                data = f.read()
            self._send_binary(data, ctype)
        except OSError as e:
            self._send_error(f"Could not read asset: {e}", 500)

    # Silence default logging (we do our own)
    def log_message(self, format, *args):
        sys.stderr.write("[canvas] %s - - [%s] %s\n" %
                         (self.client_address[0],
                          self.log_date_time_string(),
                          format % args))

    def _send_json(self, data, status=200):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(json.dumps(data).encode("utf-8"))

    def _send_text(self, text, status=200, content_type="text/plain"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(text.encode("utf-8"))

    def _send_html(self, html_content, status=200):
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(html_content.encode("utf-8"))

    def _send_error(self, message, status=400):
        self._send_json({"error": message}, status)

    def _send_binary(self, data, content_type="application/octet-stream", filename=None):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Access-Control-Allow-Origin", "*")
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(data)

    def _serve_vendor(self, filename):
        """Serve a static vendor file (CodeMirror core + modes) from VENDOR_DIR."""
        if (not filename or "/" in filename or "\\" in filename
                or filename.startswith(".") or ".." in filename):
            self._send_error("Not found", 404)
            return
        full = os.path.join(VENDOR_DIR, filename)
        if not os.path.isfile(full):
            self._send_error("Not found", 404)
            return
        ctype = "text/javascript" if filename.endswith(".js") else "text/css"
        with open(full, "rb") as f:
            data = f.read()
        self._send_binary(data, ctype)

    def _read_body(self):
        length = int(self.headers.get("Content-Length", 0))
        if length == 0:
            return b""
        return self.rfile.read(length)

    def _parse_path(self):
        """Parse the URL path and return (endpoint, subpath)."""
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        query = parse_qs(parsed.query)
        if path.endswith("/") and len(path) > 1:
            path = path.rstrip("/")

        # Route
        if path == "/":
            return ("root", "", query)
        elif path == "/api/status":
            return ("status", "", query)
        elif path == "/api/workspace":
            return ("workspace", "", query)
        elif path == "/api/fs/browse":
            return ("fs_browse", "", query)
        elif path == "/api/fs/mkdir":
            return ("fs_mkdir", "", query)
        elif path == "/api/files":
            return ("list_files", "", query)
        elif path == "/api/files/batch":
            return ("files_batch", "", query)
        elif path.startswith("/api/files/") and path.endswith("/rename"):
            rel_path = path[len("/api/files/"):-len("/rename")]
            return ("rename_file", rel_path, query)
        elif path.startswith("/api/files/"):
            rel_path = path[len("/api/files/"):]
            return ("get_put_delete_file", rel_path, query)
        elif path == "/api/run":
            return ("run_file", "", query)
        elif path == "/api/preview":
            return ("preview", "", query)
        elif path.startswith("/preview-assets/"):
            return ("preview_asset", path[len("/preview-assets/"):], query)
        elif path == "/api/diff":
            return ("diff", "", query)
        elif path == "/api/versions":
            return ("versions", "", query)
        elif path.startswith("/api/versions/") and path.endswith("/diff"):
            version_id = path[len("/api/versions/"):-len("/diff")]
            return ("version_diff", version_id, query)
        elif path.startswith("/api/versions/"):
            version_id = path[len("/api/versions/"):]
            return ("version_get", version_id, query)
        elif path == "/api/export":
            return ("export", "", query)
        elif path == "/api/action":
            return ("action", "", query)
        elif path == "/api/chat":
            return ("chat", "", query)
        elif path.startswith("/vendor/"):
            return ("vendor", path[len("/vendor/"):], query)
        else:
            return ("unknown", path, query)

    # ── CORS preflight ──
    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, PUT, POST, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self):
        endpoint, subpath, query = self._parse_path()

        if endpoint == "root":
            self._send_html(serve_html())

        elif endpoint == "vendor":
            self._serve_vendor(subpath)

        elif endpoint == "preview_asset":
            self._serve_preview_asset(subpath)

        elif endpoint == "status":
            self._send_json({
                "status": "ok",
                "workspace": self.workspace_dir,
                "workspace_name": os.path.basename(self.workspace_dir.rstrip(os.sep)) or self.workspace_dir,
                "version": "2.1.0",
                "features": ["editor", "preview", "run", "versions", "export", "actions", "chat", "projects", "batch"],
            })

        elif endpoint == "workspace":
            ws = getattr(self.server, "workspace_state", None) or {}
            recent = list(ws.get("recent_projects", []))
            if self.workspace_dir and self.workspace_dir not in recent:
                recent.insert(0, self.workspace_dir)
            self._send_json({
                "path": self.workspace_dir,
                "name": os.path.basename(self.workspace_dir.rstrip(os.sep)) or self.workspace_dir,
                "recent": recent[:15],
                "default_workspace": DEFAULT_WORKSPACE,
                "home": os.path.expanduser("~"),
                "templates": sorted(PROJECT_TEMPLATES.keys()),
            })

        elif endpoint == "fs_browse":
            req_path = query.get("path", [None])[0] or self.workspace_dir or os.path.expanduser("~")
            show_hidden = query.get("show_hidden", ["0"])[0] in ("1", "true", "yes")
            self._send_json(browse_directory(req_path, show_hidden=show_hidden))

        elif endpoint == "list_files":
            show_hidden = query.get("show_hidden", ["0"])[0] in ("1", "true", "yes")
            counter = [0, False]
            tree = list_files(self.workspace_dir, show_hidden=show_hidden, _counter=counter)
            self._send_json({
                "files": tree,
                "workspace": self.workspace_dir,
                "workspace_name": os.path.basename(self.workspace_dir.rstrip(os.sep)) or self.workspace_dir,
                "truncated": counter[1],
                "count": counter[0],
            })

        elif endpoint == "get_put_delete_file":
            full_path = resolve_workspace_path(self.workspace_dir, subpath)
            if full_path is None:
                self._send_error("Path outside workspace", 403)
                return
            if not os.path.isfile(full_path):
                self._send_error("File not found", 404)
                return
            try:
                with open(full_path, "rb") as f:
                    content = f.read()
                try:
                    text = content.decode("utf-8")
                    self._send_text(text, content_type="text/plain; charset=utf-8")
                except UnicodeDecodeError:
                    # Serve binary files as base64 JSON
                    import base64
                    self._send_json({
                        "binary": True,
                        "content": base64.b64encode(content).decode("ascii"),
                        "path": subpath,
                    })
            except OSError as e:
                self._send_error(f"Could not read file: {e}", 500)

        elif endpoint == "versions":
            file_path = query.get("path", [None])[0]
            if not file_path:
                self._send_error("Missing 'path' query parameter", 400)
                return
            versions = list_versions(self.workspace_dir, file_path)
            self._send_json({"versions": versions})

        elif endpoint == "version_get":
            content, meta = get_version_content(self.workspace_dir, subpath)
            if content is None:
                self._send_error("Version not found", 404)
                return
            self._send_json({"id": subpath, "content": content, "meta": meta})

        elif endpoint == "version_diff":
            current_path = query.get("current_path", [None])[0]
            version_content, version_meta = get_version_content(self.workspace_dir, subpath)
            if version_content is None:
                self._send_error("Version not found", 404)
                return
            if current_path:
                full_path = resolve_workspace_path(self.workspace_dir, current_path)
                if full_path and os.path.isfile(full_path):
                    with open(full_path, "r") as f:
                        current_content = f.read()
                else:
                    current_content = ""
            else:
                current_content = ""
            diff = diff_versions(version_content, current_content)
            self._send_json({"diff": diff, "version_id": subpath})

        else:
            self._send_error("Not found", 404)

    def do_PUT(self):
        endpoint, subpath, query = self._parse_path()

        if endpoint == "get_put_delete_file":
            full_path = resolve_workspace_path(self.workspace_dir, subpath)
            if full_path is None:
                self._send_error("Path outside workspace", 403)
                return
            body = self._read_body()
            try:
                os.makedirs(os.path.dirname(full_path), exist_ok=True)
                with open(full_path, "wb") as f:
                    f.write(body)
                self._send_json({"status": "saved", "path": subpath})
            except OSError as e:
                self._send_error(f"Could not write file: {e}", 500)
        else:
            self._send_error("Not found", 404)

    def do_DELETE(self):
        endpoint, subpath, query = self._parse_path()

        if endpoint == "get_put_delete_file":
            full_path = resolve_workspace_path(self.workspace_dir, subpath)
            if full_path is None:
                self._send_error("Path outside workspace", 403)
                return
            try:
                if os.path.isdir(full_path):
                    shutil.rmtree(full_path)
                elif os.path.isfile(full_path):
                    os.remove(full_path)
                else:
                    self._send_error("Path not found", 404)
                    return
                self._send_json({"status": "deleted", "path": subpath})
            except OSError as e:
                self._send_error(f"Could not delete: {e}", 500)
        else:
            self._send_error("Not found", 404)

    def do_POST(self):
        endpoint, subpath, query = self._parse_path()

        if endpoint == "workspace":
            try:
                data = json.loads(self._read_body().decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                self._send_error("Invalid JSON body", 400)
                return
            if not isinstance(data, dict):
                self._send_error("Expected a JSON object", 400)
                return
            raw_path = data.get("path", "")
            create = bool(data.get("create", False))
            template = (data.get("template") or "").strip().lower()
            try:
                target = validate_project_path(raw_path, base_dir=os.path.expanduser("~"))
            except ValueError as e:
                self._send_error(str(e), 400)
                return
            if not os.path.exists(target):
                if not create:
                    self._send_error(f"Directory does not exist: {target}", 404)
                    return
                try:
                    os.makedirs(target, exist_ok=True)
                except OSError as e:
                    self._send_error(f"Could not create directory: {e}", 500)
                    return
            elif not os.path.isdir(target):
                self._send_error(f"Path is not a directory: {target}", 400)
                return

            scaffold_result = None
            if template and template != "empty":
                if template not in PROJECT_TEMPLATES:
                    self._send_error(f"Unknown template: {template}", 400)
                    return
                tpl_items = [{"path": k, "content": v, "type": "file"}
                             for k, v in PROJECT_TEMPLATES[template].items()]
                try:
                    scaffold_result = apply_file_batch(target, tpl_items, overwrite=False)
                except (ValueError, OSError) as e:
                    self._send_error(f"Template scaffold failed: {e}", 500)
                    return

            ws = getattr(self.server, "workspace_state", None)
            if ws is not None:
                with ws["lock"]:
                    ws["workspace_dir"] = target
                    recent = [p for p in ws.get("recent_projects", []) if p != target]
                    recent.insert(0, target)
                    ws["recent_projects"] = recent[:15]
                    save_canvas_state(target, ws["recent_projects"])
                    recent_out = list(ws["recent_projects"])
            else:
                self.workspace_dir = target
                recent_out = [target]

            type(self).last_run_result = {}
            counter = [0, False]
            tree = list_files(target, _counter=counter)
            self._send_json({
                "status": "ok",
                "path": target,
                "name": os.path.basename(target.rstrip(os.sep)) or target,
                "recent": recent_out,
                "files": tree,
                "truncated": counter[1],
                "scaffold": scaffold_result,
            })
            return

        if endpoint == "fs_mkdir":
            try:
                data = json.loads(self._read_body().decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                self._send_error("Invalid JSON body", 400)
                return
            raw_path = data.get("path", "") if isinstance(data, dict) else ""
            try:
                target = validate_project_path(raw_path, base_dir=os.path.expanduser("~"))
            except ValueError as e:
                self._send_error(str(e), 400)
                return
            try:
                os.makedirs(target, exist_ok=True)
                self._send_json({"status": "created", "path": target})
            except OSError as e:
                self._send_error(f"Could not create directory: {e}", 500)
            return

        if endpoint == "files_batch":
            try:
                data = json.loads(self._read_body().decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                self._send_error("Invalid JSON body", 400)
                return
            if not isinstance(data, dict):
                self._send_error("Expected a JSON object", 400)
                return
            overwrite = bool(data.get("overwrite", True))
            items = data.get("files")
            if items is None and isinstance(data.get("tree"), str):
                items = parse_tree_spec(data["tree"])
            if not isinstance(items, list) or not items:
                self._send_error("Provide a non-empty 'files' list or 'tree' specification", 400)
                return
            try:
                res = apply_file_batch(self.workspace_dir, items, overwrite=overwrite)
            except ValueError as e:
                self._send_error(str(e), 400)
                return
            except OSError as e:
                self._send_error(f"Batch write failed: {e}", 500)
                return
            self._send_json({"status": "ok", **res})
            return

        if endpoint == "chat":
            try:
                data = json.loads(self._read_body().decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                self._send_error("Invalid JSON body", 400)
                return
            if not isinstance(data, dict):
                self._send_error("Expected a JSON object", 400)
                return
            messages = data.get("messages")
            if not isinstance(messages, list) or not messages:
                message = data.get("message")
                if isinstance(message, str) and message.strip():
                    messages = [{"role": "user", "content": message}]
            if (not isinstance(messages, list) or not messages or
                    any(not isinstance(msg, dict) or
                        msg.get("role") not in ("system", "user", "assistant", "tool") or
                        not isinstance(msg.get("content"), str) for msg in messages)):
                self._send_error("'messages' must be a nonempty list of role/content messages", 400)
                return
            conversation_id = data.get("conversation_id")
            if conversation_id is not None and not isinstance(conversation_id, str):
                self._send_error("'conversation_id' must be a string", 400)
                return
            active_file = data.get("active_file") or ""

            # Canvas-aware system prompt: include project path, file tree, active
            # file, and multi-file scaffolding convention so the model can build
            # complex app structures directly inside the active project root.
            tree_paths = flatten_file_paths(list_files(self.workspace_dir), limit=120)
            tree_summary = "\n".join("  " + p for p in tree_paths) if tree_paths else "  (empty project)"
            sys_parts = [
                "You are the Canvas IDE assistant in Mneme — a multi-file code workspace.",
                f"Active project root: {self.workspace_dir}",
                f"Project files:\n{tree_summary}",
                ("How to create or edit project files:\n"
                 "- If you have filesystem tools (`write`, `edit_file`, `bash`), write/edit files "
                 "directly inside the active project root — the Canvas file tree refreshes "
                 "automatically after your reply.\n"
                 "- If you do not have filesystem tools (or want to propose a scaffold for one-click "
                 "apply), output each file in its own fenced block tagged `file:<relative/path>`, e.g.:\n"
                 "```file:src/app.js\n// code here\n```\n"
                 "Canvas detects those blocks and shows a one-click 'Write N file(s) to project' "
                 "button (creates parent directories and overwrites existing files)."),
                ("Canvas workspace features:\n"
                 "- File tree & code editor with version history and diff view.\n"
                 "- Live Preview renders HTML, Markdown, SVG, and images, resolving relative "
                 "CSS/JS/image paths from the active project root.\n"
                 "- Run Console executes workspace files; the most recent run's exit code, stdout, "
                 "and stderr are automatically injected into this prompt for debugging."),
            ]
            if isinstance(active_file, str) and active_file.strip():
                sys_parts.append(f"Currently open file in editor: {active_file.strip()}")
            lr = getattr(self, "last_run_result", None) or {}
            if lr.get("path"):
                lr_block = ("Most recent run in the canvas (debug from this; no need "
                            "for the user to paste it):\n"
                            f"  path: {lr.get('path')}\n"
                            f"  exit code: {lr.get('returncode')}\n"
                            f"  stdout:\n{lr.get('stdout', '') or '(none)'}\n"
                            f"  stderr:\n{lr.get('stderr', '') or '(none)'}")
                sys_parts.append(lr_block)
            messages = [{"role": "system", "content": "\n\n".join(sys_parts)}] + messages

            # The running proxy is the authority on the active chat model. Read
            # it for each turn so provider/model switches take effect immediately.
            base = self.proxy_url.rstrip("/")
            headers = {"Content-Type": "application/json"}
            if getattr(self, "api_token", ""):
                headers["Authorization"] = "Bearer " + self.api_token
            try:
                with urlopen(Request(base + "/providers", headers=headers), timeout=10) as response:
                    model = json.load(response).get("current_model")
                if not isinstance(model, str) or not model:
                    raise ValueError("Proxy did not report a current_model")
                payload = {"model": model, "messages": messages, "stream": False}
                if conversation_id:
                    payload["conversation_id"] = conversation_id
                request = Request(
                    base + "/v1/chat/completions",
                    data=json.dumps(payload).encode("utf-8"),
                    headers=headers, method="POST",
                )
                with urlopen(request, timeout=900) as response:
                    completion = json.load(response)
                reply = completion["choices"][0]["message"]["content"]
                if not isinstance(reply, str):
                    raise ValueError("Proxy returned a completion without text content")
            except HTTPError as exc:
                self._send_error(f"Mneme proxy returned HTTP {exc.code}", 502)
                return
            except (URLError, TimeoutError, OSError, ValueError, KeyError, IndexError, TypeError) as exc:
                self._send_error(f"Mneme proxy chat failed: {exc}", 502)
                return
            file_blocks = parse_ai_file_blocks(reply)
            self._send_json({"reply": reply, "model": model,
                             "conversation_id": completion.get("session_id", conversation_id),
                             "file_blocks": file_blocks})
            return

        if endpoint == "get_put_delete_file":
            # POST to a file path = create new file/folder (supports nested paths + explicit type)
            full_path = resolve_workspace_path(self.workspace_dir, subpath)
            if full_path is None:
                self._send_error("Path outside workspace", 403)
                return
            if os.path.exists(full_path):
                self._send_error("Path already exists", 409)
                return
            raw_body = self._read_body()
            req_type = query.get("type", [None])[0]
            content = ""
            if raw_body:
                try:
                    parsed_body = json.loads(raw_body.decode("utf-8"))
                    if isinstance(parsed_body, dict):
                        req_type = parsed_body.get("type", req_type)
                        if "content" in parsed_body and parsed_body["content"] is not None:
                            content = str(parsed_body["content"])
                except (ValueError, UnicodeDecodeError):
                    content = raw_body.decode("utf-8", errors="replace")
            try:
                if req_type == "directory":
                    is_file = False
                elif req_type == "file":
                    is_file = True
                else:
                    # Backwards-compatible fallback when type isn't specified
                    is_file = bool(os.path.splitext(subpath)[1])
                if is_file:
                    os.makedirs(os.path.dirname(full_path), exist_ok=True)
                    with open(full_path, "w", encoding="utf-8") as f:
                        f.write(content)
                    self._send_json({"status": "created", "path": subpath, "type": "file"})
                else:
                    os.makedirs(full_path, exist_ok=True)
                    self._send_json({"status": "created", "path": subpath, "type": "directory"})
            except OSError as e:
                self._send_error(f"Could not create: {e}", 500)

        elif endpoint == "rename_file":
            full_path = resolve_workspace_path(self.workspace_dir, subpath)
            if full_path is None:
                self._send_error("Path outside workspace", 403)
                return
            body = self._read_body()
            try:
                data = json.loads(body.decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError):
                self._send_error("Invalid JSON body", 400)
                return
            new_name = data.get("name", "")
            if not new_name:
                self._send_error("Missing 'name' in request body", 400)
                return
            parent = os.path.dirname(full_path)
            new_path = os.path.join(parent, new_name)
            if os.path.exists(new_path):
                self._send_error("Target path already exists", 409)
                return
            try:
                os.rename(full_path, new_path)
                self._send_json({"status": "renamed", "from": subpath, "to": new_name})
            except OSError as e:
                self._send_error(f"Could not rename: {e}", 500)

        elif endpoint == "run_file":
            body = self._read_body()
            try:
                data = json.loads(body.decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError):
                data = {}

            file_path = data.get("path", "")
            if not file_path:
                self._send_error("Missing 'path' in request body", 400)
                return

            full_path = resolve_workspace_path(self.workspace_dir, file_path)
            if full_path is None:
                self._send_error("Path outside workspace", 403)
                return
            if not os.path.isfile(full_path):
                self._send_error(f"File not found: {file_path}", 404)
                return

            timeout = data.get("timeout", 30)

            with self.run_lock:
                try:
                    proc = subprocess.run(
                        [sys.executable, full_path],
                        capture_output=True,
                        text=True,
                        timeout=timeout,
                        cwd=os.path.dirname(full_path),
                    )
                    result = {
                        "stdout": proc.stdout,
                        "stderr": proc.stderr,
                        "returncode": proc.returncode,
                        "timed_out": False,
                    }
                except subprocess.TimeoutExpired:
                    result = {
                        "stdout": "",
                        "stderr": f"Process timed out after {timeout} seconds",
                        "returncode": -1,
                        "timed_out": True,
                    }
                except OSError as e:
                    result = {
                        "stdout": "",
                        "stderr": f"Could not execute file: {e}",
                        "returncode": -1,
                        "timed_out": False,
                    }

            # Remember the last run so the chat can inject the console output and
            # the model can debug without the user copy-pasting every time.
            type(self).last_run_result = {
                "path": file_path,
                "stdout": result.get("stdout", ""),
                "stderr": result.get("stderr", ""),
                "returncode": result.get("returncode"),
                "timed_out": result.get("timed_out", False),
            }
            self._send_json(result)

        elif endpoint == "preview":
            body = self._read_body()
            try:
                data = json.loads(body.decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError):
                self._send_error("Invalid JSON body", 400)
                return

            file_path = data.get("path", "")
            content = data.get("content", "")
            if not file_path:
                self._send_error("Missing 'path' in request body", 400)
                return

            html_content, content_type = render_preview(file_path, content)
            if html_content is None and content_type == "image":
                # Binary image — return as base64
                full_path = resolve_workspace_path(self.workspace_dir, file_path)
                if full_path and os.path.isfile(full_path):
                    import base64
                    with open(full_path, "rb") as f:
                        b64 = base64.b64encode(f.read()).decode("ascii")
                    self._send_json({"content": b64, "content_type": "image"})
                else:
                    self._send_json({"content": "No preview available", "content_type": "text"})
            else:
                self._send_json({"content": html_content, "content_type": content_type})

        elif endpoint == "diff":
            body = self._read_body()
            try:
                data = json.loads(body.decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError):
                self._send_error("Invalid JSON body", 400)
                return
            before = data.get("before", "") or ""
            after = data.get("after", "") or ""
            rows = diff_side_by_side(before, after)
            changed = sum(1 for r in rows if r["type"] != "context")
            self._send_json({"rows": rows, "changed": changed})

        elif endpoint == "versions":
            body = self._read_body()
            try:
                data = json.loads(body.decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError):
                self._send_error("Invalid JSON body", 400)
                return

            file_path = data.get("path", "")
            content = data.get("content", "")
            label = data.get("label", "")
            if not file_path:
                self._send_error("Missing 'path' in request body", 400)
                return

            meta = save_version(self.workspace_dir, file_path, content, label)
            self._send_json({"status": "saved", "version": meta})

        elif endpoint == "export":
            body = self._read_body()
            try:
                data = json.loads(body.decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError):
                self._send_error("Invalid JSON body", 400)
                return

            file_path = data.get("path", "")
            content = data.get("content", "")
            fmt = data.get("format", "txt")
            if not file_path:
                self._send_error("Missing 'path' in request body", 400)
                return

            base_name = os.path.splitext(os.path.basename(file_path))[0]

            if fmt == "pdf":
                pdf_data = export_as_pdf(content, file_path)
                if pdf_data is None:
                    self._send_error("PDF export requires fpdf library (pip install fpdf2)", 501)
                    return
                self._send_binary(pdf_data, "application/pdf", f"{base_name}.pdf")

            elif fmt == "markdown":
                md_content = export_as_markdown(content, file_path)
                self._send_text(md_content, content_type="text/markdown")

            elif fmt == "docx":
                docx_data = export_as_docx(content, file_path)
                if docx_data is None:
                    self._send_error("DOCX export requires python-docx library (pip install python-docx)", 501)
                    return
                self._send_binary(docx_data, "application/vnd.openxmlformats-officedocument.wordprocessingml.document", f"{base_name}.docx")

            elif fmt == "txt":
                self._send_text(content, content_type="text/plain")

            else:
                self._send_error(f"Unsupported export format: {fmt}", 400)

        elif endpoint == "action":
            body = self._read_body()
            try:
                data = json.loads(body.decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError):
                self._send_error("Invalid JSON body", 400)
                return

            action = data.get("action", "")
            file_path = data.get("path", "")
            content = data.get("content", "")
            errors = data.get("errors") or []
            if not isinstance(errors, list):
                errors = []
            error_context = format_error_context(errors)

            if not action:
                self._send_error("Missing 'action' in request body", 400)
                return

            # All actions below call the managing Mneme proxy via _ai_transform.
            result_content = content
            message = ""

            if action == "suggest_edits":
                try:
                    result_content, _ = _ai_transform(self.proxy_url,
                        "You are an editing assistant. Review the user's document and return the "
                        "FULL text with your improvements applied directly: clearer wording, tighter "
                        "prose, fixed grammar. Return ONLY the revised text, no commentary.",
                        content)
                    message = "AI suggested edits applied."
                except Exception as exc:
                    self._send_error(f"AI suggest edits failed: {exc}", 502)
                    return

            elif action == "adjust_length":
                direction = data.get("option") or "shorter"
                try:
                    result_content, _ = _ai_transform(self.proxy_url,
                        f"Make the user's text {direction} while preserving meaning and key points. "
                        f"Return ONLY the revised text.",
                        content)
                    message = f"AI adjusted length ({direction})."
                except Exception as exc:
                    self._send_error(f"AI adjust length failed: {exc}", 502)
                    return

            elif action == "change_reading_level":
                level = data.get("option") or "general audience"
                try:
                    result_content, _ = _ai_transform(self.proxy_url,
                        f"Rewrite the user's text at a {level} reading level. Keep the meaning and "
                        f"structure. Return ONLY the rewritten text.",
                        content)
                    message = f"Reading level changed to: {level}"
                except Exception as exc:
                    self._send_error(f"AI reading-level change failed: {exc}", 502)
                    return

            elif action == "final_polish":
                try:
                    result_content, _ = _ai_transform(self.proxy_url,
                        "Apply a final polish to the user's text: fix grammar, punctuation, "
                        "consistency, and flow without changing meaning. Return ONLY the polished text.",
                        content)
                    message = "AI final polish applied."
                except Exception as exc:
                    self._send_error(f"AI final polish failed: {exc}", 502)
                    return

            elif action == "add_emojis":
                try:
                    result_content, _ = _ai_transform(self.proxy_url,
                        "Add tasteful, relevant emojis to the user's text where they enhance "
                        "readability (headings, key items). Do not overdo it. Return ONLY the text.",
                        content)
                    message = "AI added emojis."
                except Exception as exc:
                    self._send_error(f"AI add emojis failed: {exc}", 502)
                    return

            elif action == "review_code":
                try:
                    review, _ = _ai_transform(self.proxy_url,
                        "You are a senior code reviewer. Review the user's code and report: bugs, "
                        "logic errors, performance issues, and style problems, each with line "
                        "references where possible. Format as a concise numbered list. "
                        "Do NOT rewrite the code unless a fix is one line.",
                        content + error_context, max_tokens=2048)
                    result_content = content  # review is informational; keep code unchanged
                    message = "CODE REVIEW\n" + "=" * 40 + "\n" + review
                except Exception as exc:
                    self._send_error(f"AI code review failed: {exc}", 502)
                    return

            elif action == "add_logs":
                try:
                    result_content, _ = _ai_transform(self.proxy_url,
                        "Add useful logging statements to the user's code at function entries, "
                        "branches, and error paths, using the language's standard logging idiom. "
                        "Return ONLY the full code with logs added.",
                        content)
                    message = "AI added log statements."
                except Exception as exc:
                    self._send_error(f"AI add logs failed: {exc}", 502)
                    return

            elif action == "add_comments":
                try:
                    result_content, _ = _ai_transform(self.proxy_url,
                        "Add clear docstrings/comments to the user's code for every function, "
                        "class, and non-obvious block, in the language's standard style. "
                        "Return ONLY the full commented code.",
                        content)
                    message = "AI added comments."
                except Exception as exc:
                    self._send_error(f"AI add comments failed: {exc}", 502)
                    return

            elif action == "fix_bugs":
                try:
                    prompt = (
                        "You are a bug-fixing assistant. Find and FIX the bugs in the user's code. "
                        "Return the FULL corrected file, unchanged except for your fixes. "
                        "Return ONLY raw code — no markdown fences, no explanations."
                    )
                    result_content, _ = _ai_transform(self.proxy_url,
                        prompt, content + error_context)
                    result_content = strip_code_fences(result_content)
                    message = ("AI bug fixes applied"
                               + (f" (used {len(errors)} captured error(s))." if errors else "."))
                except Exception as exc:
                    self._send_error(f"AI bug fix failed: {exc}", 502)
                    return

            elif action == "port_code":
                target = data.get("option") or "JavaScript"
                try:
                    result_content, _ = _ai_transform(self.proxy_url,
                        f"Port the user's code to {target}. Preserve behavior exactly. "
                        f"Return ONLY the ported code.",
                        content)
                    message = f"Code ported to {target}."
                except Exception as exc:
                    self._send_error(f"AI port failed: {exc}", 502)
                    return


            else:
                self._send_error(f"Unknown action: {action}", 400)
                return

            if action in ("add_logs", "add_comments", "port_code", "suggest_edits",
                          "adjust_length", "change_reading_level", "final_polish",
                          "add_emojis"):
                result_content = strip_code_fences(result_content)

            self._send_json({
                "content": result_content,
                "message": message,
                "action": action,
                "errors_used": len(errors),
            })

        else:
            self._send_error("Not found", 404)


# ──────────────────────────────────────────────────────────────────────────────
# Server factory
# ──────────────────────────────────────────────────────────────────────────────

def create_server(workspace_dir, host="0.0.0.0", port=DEFAULT_PORT, proxy_url=None, recent_projects=None):
    """Create and return an HTTPServer with the canvas handler."""
    abs_workspace = os.path.abspath(workspace_dir)
    recent = [p for p in (recent_projects or []) if isinstance(p, str)]
    if abs_workspace not in recent:
        recent.insert(0, abs_workspace)

    class Handler(CanvasHTTPHandler):
        _default_workspace_dir = abs_workspace

        def __init__(self, *args, **kwargs):
            self.proxy_url = proxy_url or os.environ.get("MNEME_PROXY_URL", "http://localhost:8080")
            self.api_token = os.environ.get("MNEME_API_TOKEN", "")
            super().__init__(*args, **kwargs)

    class QuietThreadingHTTPServer(ThreadingHTTPServer):
        """Drop client-disconnect noise: if the client closes the socket
        before the response finishes writing (e.g. a probe curl hitting its
        --max-time during a long chat completion), do not print a traceback."""
        allow_reuse_address = True

        def handle_error(self, request, client_address):
            exc = sys.exc_info()[1]
            if isinstance(exc, (BrokenPipeError, ConnectionResetError)):
                return
            super().handle_error(request, client_address)

    server = QuietThreadingHTTPServer((host, port), Handler)
    server.workspace_state = {
        "workspace_dir": abs_workspace,
        "recent_projects": recent[:15],
        "lock": threading.Lock(),
    }
    return server


# ──────────────────────────────────────────────────────────────────────────────
# Main
# ──────────────────────────────────────────────────────────────────────────────

def main():
    import argparse

    parser = argparse.ArgumentParser(
        description="Canvas Server — industry-standard file workspace with editor, preview, version history, and chat"
    )
    parser.add_argument("--port", type=int, default=DEFAULT_PORT,
                        help=f"HTTP server port (default: {DEFAULT_PORT})")
    parser.add_argument("--workspace", type=str, default=None,
                        help=f"Workspace directory (default: {DEFAULT_WORKSPACE})")
    parser.add_argument("--host", default="0.0.0.0",
                        help="HTTP server host (default: 0.0.0.0)")
    parser.add_argument("--proxy-url", default=None,
                        help="Managing Mneme proxy URL (default: MNEME_PROXY_URL or http://localhost:8080)")
    args = parser.parse_args()

    saved_state = load_canvas_state()
    recent_projects = saved_state.get("recent_projects", [])

    # Resolve workspace directory: explicit non-default --workspace wins,
    # otherwise restore the last project opened in the UI if it still exists.
    raw_ws = args.workspace or os.environ.get("WORKSPACE_DIR", DEFAULT_WORKSPACE)
    workspace_dir = os.path.abspath(os.path.expanduser(raw_ws))
    explicit_non_default = bool(args.workspace) and (workspace_dir != os.path.abspath(DEFAULT_WORKSPACE))
    last_ws = saved_state.get("last_workspace")
    if not explicit_non_default and last_ws and os.path.isdir(last_ws):
        workspace_dir = os.path.abspath(last_ws)

    # Create workspace directory if it doesn't exist
    os.makedirs(workspace_dir, exist_ok=True)

    # Create a sample file only if using the built-in default workspace and it's empty
    if workspace_dir == os.path.abspath(DEFAULT_WORKSPACE) and not os.listdir(workspace_dir):
        sample_path = os.path.join(workspace_dir, "hello.py")
        with open(sample_path, "w") as f:
            f.write('#!/usr/bin/env python3\n"""Hello from the canvas workspace!"""\n\nprint("Hello, canvas world!")\n')

    # Create and start server
    server = create_server(workspace_dir, host=args.host, port=args.port,
                           proxy_url=args.proxy_url, recent_projects=recent_projects)
    print(f"[canvas] Workspace: {workspace_dir}", flush=True)
    print(f"[canvas] Server listening on http://{args.host}:{args.port}", flush=True)
    print(f"[canvas] Endpoints:", flush=True)
    print(f"  GET   /                        — canvas HTML UI", flush=True)
    print(f"  GET   /api/status              — server health + config", flush=True)
    print(f"  GET/POST /api/workspace        — get or switch/create project root", flush=True)
    print(f"  GET   /api/fs/browse           — browse host directories", flush=True)
    print(f"  POST  /api/fs/mkdir            — create directory on host", flush=True)
    print(f"  GET   /api/files               — list workspace files", flush=True)
    print(f"  POST  /api/files/batch         — create/update multiple files & folders", flush=True)
    print(f"  GET   /api/files/<path>        — get file content", flush=True)
    print(f"  PUT   /api/files/<path>        — save file content", flush=True)
    print(f"  POST  /api/files/<path>        — create new file/folder", flush=True)
    print(f"  DELETE /api/files/<path>       — delete file/folder", flush=True)
    print(f"  POST  /api/files/<path>/rename — rename file/folder", flush=True)
    print(f"  POST  /api/run                 — run a file", flush=True)
    print(f"  POST  /api/preview             — render file preview", flush=True)
    print(f"  GET   /preview-assets/<path>   — serve relative project assets", flush=True)
    print(f"  GET   /api/versions            — list version history", flush=True)
    print(f"  GET   /api/versions/<id>       — get version content", flush=True)
    print(f"  POST  /api/versions            — create version snapshot", flush=True)
    print(f"  GET   /api/versions/<id>/diff  — diff with current", flush=True)
    print(f"  POST  /api/export              — export file", flush=True)
    print(f"  POST  /api/action              — apply writing/coding shortcut", flush=True)
    print(f"  POST  /api/chat                — chat via Mneme proxy", flush=True)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[canvas] Shutting down...", flush=True)
        server.shutdown()


if __name__ == "__main__":
    main()