"""Mneme tool system — native bootstrap tools, tool registry, retrieval injection.

Three responsibilities:

  1. Native tools      — a minimal bootstrap toolset (``bash`` + ``write``) owned
     by the proxy so the model can build and run tools with no harness present.
  2. Tool registry      — a persistent store of every tool the model has built,
     which it can find and read on demand (``list_tools`` / ``read_tool``).
  3. Tool injection     — retrieval-gated auto-injection of relevant built tools
     into context, so the model reuses instead of rebuilding.

Dependencies on the orchestrator (``mneme_proxy``) are bound after import:
``tools.db`` (sqlite handle) and ``tools.embed`` (the embed function). This keeps
the module import-cycle-free and unit-testable against a temp DB + a fake embed.
"""

import base64
import os
import json
import shutil
import subprocess
import signal
import tempfile
import threading
import time
import re as _re
from html import unescape as _unescape

import requests
import numpy as np

from mneme.util import _extract_text, _sniff_mime
from mneme.mcp_client import get_manager
from mneme import config_tool as _config_tool

# ─── Config (env-set by mneme_proxy's config loader before first use) ────
NATIVE_TOOLS_MODE = os.environ.get("MNEME_NATIVE_TOOLS", "auto")   # auto | on | off
def _default_tools_dir() -> str:
    # Tools live under the install's chunk dir, NOT a hardcoded ~/mneme path —
    # otherwise a clean install in another directory (e.g. ~/mneme-ox) would still
    # write tools into the old ~/mneme/chunks/tools. MNEME_TOOLS_DIR overrides.
    cd = os.environ.get("MNEME_CHUNK_DIR") or "~/mneme/chunks"
    return os.path.expanduser(os.environ.get("MNEME_TOOLS_DIR") or os.path.join(cd, "tools"))
TOOLS_DIR = _default_tools_dir()
BASH_TIMEOUT = int(os.environ.get("MNEME_TOOLS_BASH_TIMEOUT", "30"))
_BASH_LOG_MAX = int(os.environ.get("MNEME_BASH_LOG_MAX", str(10 * 1024 * 1024)))  # 10 MB cap

# ─── Filesystem scope (enforced by the native bash/write/read tools) ────
# The model may WRITE only under MODEL_SCOPE and TOOLS_DIR (its workspace); the
# rest of the filesystem is read-only to it. read_file is additionally limited
# to BROWSER_ROOT (the user's view). mneme_proxy calls set_scope() after config
# load / hot-reload; the env vars are the fallback defaults.
MODEL_SCOPE = [os.path.realpath(os.path.expanduser(
    os.environ.get("MNEME_MODEL_SCOPE", "~/mneme/output")))]  # list of writable roots
BROWSER_ROOT = os.path.realpath(os.path.expanduser(
    os.environ.get("MNEME_BROWSER_ROOT", "~")))
# Harness run workspaces (runs_root/<run_id>/workspace) are also the model's —
# the run planner/executor writes files there via absolute paths.
RUNS_ROOT = os.path.realpath(os.path.expanduser(
    os.environ.get("MNEME_RUNS_DIR")
    or os.path.join(os.environ.get("MNEME_CHUNK_DIR", "~/mneme/chunks"), "runs")))


def set_scope(model_scope=None, browser_root=None):
    global MODEL_SCOPE, BROWSER_ROOT
    if model_scope:
        items = model_scope if isinstance(model_scope, (list, tuple)) else [model_scope]
        MODEL_SCOPE = []
        for it in items:
            p = os.path.realpath(os.path.expanduser(str(it)))
            if p and p not in MODEL_SCOPE:
                MODEL_SCOPE.append(p)
    if browser_root:
        BROWSER_ROOT = os.path.realpath(os.path.expanduser(str(browser_root)))
    if model_scope:
        scope_notify_updated()


def _within(path, root):
    p = os.path.realpath(os.path.expanduser(str(path)))
    r = os.path.realpath(str(root))
    if r == os.sep:
        # Root "/" (yolo full-fs scope) contains every path — the generic
        # `startswith(r + os.sep)` check would compute "//" and match nothing.
        return True
    return p == r or p.startswith(r + os.sep)


import contextlib
import threading

_RUN_SCOPE_LOCAL = threading.local()


def _active_workdir():
    """Working directory for bash / relative write / edit_file.
    Inside a harness run step, this is the run's isolated workspace/ dir;
    otherwise it is TOOLS_DIR."""
    wd = getattr(_RUN_SCOPE_LOCAL, "workdir", None)
    return wd if wd else TOOLS_DIR


def _active_run_root():
    """Master project root (<runs_root>/<run_id>) for the active harness run, if any."""
    return getattr(_RUN_SCOPE_LOCAL, "run_root", None)


@contextlib.contextmanager
def run_workspace_scope(workdir: str, run_root: str = None):
    """Temporarily bind bash/write/edit_file to a harness run's master folder."""
    prev_wd = getattr(_RUN_SCOPE_LOCAL, "workdir", None)
    prev_rr = getattr(_RUN_SCOPE_LOCAL, "run_root", None)
    _RUN_SCOPE_LOCAL.workdir = os.path.realpath(os.path.expanduser(workdir)) if workdir else None
    _RUN_SCOPE_LOCAL.run_root = os.path.realpath(os.path.expanduser(run_root)) if run_root else _RUN_SCOPE_LOCAL.workdir
    try:
        yield
    finally:
        _RUN_SCOPE_LOCAL.workdir = prev_wd
        _RUN_SCOPE_LOCAL.run_root = prev_rr


def _writable(path):
    """True when `path` is inside the model's writable area (tools dir + scopes + active run)."""
    rr = _active_run_root()
    if rr and _within(path, rr):
        return True
    return _within(path, TOOLS_DIR) or any(_within(path, sc) for sc in MODEL_SCOPE)


def _writable_roots():
    """Deduplicated list of writable roots (tools dir + model scopes + active run)."""
    roots = []
    extra = [_active_run_root()] if _active_run_root() else []
    for r in [TOOLS_DIR] + list(MODEL_SCOPE) + extra:
        r = os.path.realpath(r)
        if not any(r == x or r.startswith(x + os.sep) for x in roots):
            roots.append(r)
    return roots


# ─── Blocked-write tracking ─────────────────────────────────────
# When the `write` tool refuses a path outside scope, it's recorded here so the
# proxy can surface it (GET /fs/blocked) and the chat UI can offer a one-click
# "grant write access" affordance. Capped + deduped to the last N distinct paths.
_BLOCKED_WRITES = []
_BLOCKED_WRITES_MAX = 50


def record_blocked_write(path):
    p = os.path.realpath(str(path))
    if p not in _BLOCKED_WRITES:
        _BLOCKED_WRITES.append(p)
        if len(_BLOCKED_WRITES) > _BLOCKED_WRITES_MAX:
            _BLOCKED_WRITES.pop(0)


def recent_blocked_writes():
    return list(_BLOCKED_WRITES)


def clear_blocked_writes():
    _BLOCKED_WRITES.clear()


# ─── Mid-turn scope approval modal plumbing ─────────────────────
# Mirrors the sudo unlock prompt: when write/edit_file hits a path outside
# MODEL_SCOPE (but inside BROWSER_ROOT) while a live UI SSE stream is active,
# emit `scope_required` and block this tool call until the user grants the
# folder (via POST /fs/scope -> set_scope), allows once (/fs/scope/allow-once),
# denies (/fs/scope/cancel), or times out — then resume the same turn.
_SCOPE_LOCK = threading.Lock()
_SCOPE_WAITERS = {}  # request_id -> {"event": Event, "outcome": str|None, "path": str}


def scope_prompt_timeout() -> int:
    try:
        return max(10, int(os.environ.get("MNEME_SCOPE_PROMPT_TIMEOUT", "90")))
    except (ValueError, TypeError):
        return 90


def scope_notify_updated() -> int:
    """Wake any pending scope prompts whose target path is now writable."""
    woken = 0
    with _SCOPE_LOCK:
        for w in _SCOPE_WAITERS.values():
            if w["outcome"] is None and _writable(w["path"]):
                w["outcome"] = "granted"
                w["event"].set()
                woken += 1
    return woken


def scope_allow_once(request_id: str) -> dict:
    """Permit one in-flight out-of-scope write/edit without changing MODEL_SCOPE."""
    with _SCOPE_LOCK:
        w = _SCOPE_WAITERS.get(request_id) if request_id else None
        if not w:
            return {"ok": False, "error": "no matching pending scope request"}
        w["outcome"] = "allowed_once"
        w["event"].set()
    return {"ok": True, "request_id": request_id, "outcome": "allowed_once"}


def scope_cancel_wait(request_id: str = None) -> dict:
    """Deny/abort one (or all) in-flight scope prompts so write/edit_file returns immediately."""
    with _SCOPE_LOCK:
        targets = (
            [request_id] if (request_id and request_id in _SCOPE_WAITERS)
            else ([] if request_id else list(_SCOPE_WAITERS.keys()))
        )
        for rid in targets:
            w = _SCOPE_WAITERS.get(rid)
            if w and w["outcome"] is None:
                w["outcome"] = "denied"
                w["event"].set()
    return {"ok": True, "cancelled": len(targets)}


def _request_scope_grant(path: str, tool_name: str) -> str:
    """If a live UI stream is attached and `path` is inside BROWSER_ROOT, emit
    `scope_required` and wait for the user's decision.
    Returns: 'granted' | 'allowed_once' | 'denied' | 'timeout' | 'no_ui' | 'outside_browser'."""
    real_full = os.path.realpath(os.path.expanduser(str(path)))
    if _writable(real_full):
        return "granted"
    if not _within(real_full, BROWSER_ROOT):
        return "outside_browser"
    emitter = _sudo_event_emitter
    if not emitter:
        return "no_ui"
    target_dir = real_full if os.path.isdir(real_full) else (os.path.dirname(real_full) or real_full)
    req_id = f"scope_{int(time.time() * 1000)}_{threading.get_ident()}"
    ev = threading.Event()
    waiter = {"event": ev, "outcome": None, "path": real_full}
    with _SCOPE_LOCK:
        if _writable(real_full):
            return "granted"
        _SCOPE_WAITERS[req_id] = waiter
    try:
        sent = bool(emitter("scope_required", {
            "request_id": req_id,
            "tool": tool_name,
            "path": real_full,
            "dir": target_dir,
            "current_scope": list(MODEL_SCOPE),
            "ts": int(time.time() * 1000),
        }))
        if not sent:
            return "no_ui"
        ev.wait(timeout=scope_prompt_timeout())
        outcome = waiter["outcome"]
        if not outcome:
            outcome = "granted" if _writable(real_full) else "timeout"
        try:
            emitter("scope_resolved", {
                "request_id": req_id,
                "outcome": outcome,
                "ts": int(time.time() * 1000),
            })
        except Exception:
            pass
        return outcome
    finally:
        with _SCOPE_LOCK:
            _SCOPE_WAITERS.pop(req_id, None)


TOOL_INJECT_MIN_SIM = float(os.environ.get("MNEME_TOOL_INJECT_MIN_SIMILARITY", "0.75"))
TOOL_INJECT_MAX = int(os.environ.get("MNEME_TOOL_INJECT_MAX", "3"))
TOOL_INJECT_TOKENS = int(os.environ.get("MNEME_TOOL_INJECT_TOKENS", "600"))

# Bound by mneme_proxy after import (see _apply_config / startup).
db = None          # sqlite3.Connection
embed = None       # callable: str -> np.ndarray (normalized) | None
ledger = None      # bound by mneme_proxy at harness startup (mneme.harness.Ledger | None)
engine = None      # bound by mneme_proxy at harness startup (mneme.harness.RunEngine | None)
delete_proxy = None  # bound by mneme_proxy — fn(port) -> status string (delete a proxy instance)
skills = None      # bound by mneme_proxy — the SkillRegistry (for search_skills)


def reload_config():
    """Re-read the tools config from env.

    mneme_proxy imports this module BEFORE load_config() applies the config file
    (which sets the MNEME_* env vars), so the module-level defaults above are
    stale. mneme_proxy calls this right after load_config() to refresh them.
    """
    global NATIVE_TOOLS_MODE, TOOLS_DIR, BASH_TIMEOUT
    global TOOL_INJECT_MIN_SIM, TOOL_INJECT_MAX, TOOL_INJECT_TOKENS
    global MODEL_SCOPE, BROWSER_ROOT, RUNS_ROOT
    NATIVE_TOOLS_MODE = os.environ.get("MNEME_NATIVE_TOOLS", "auto")
    TOOLS_DIR = _default_tools_dir()
    BASH_TIMEOUT = int(os.environ.get("MNEME_TOOLS_BASH_TIMEOUT", "30"))
    MODEL_SCOPE = [os.path.realpath(os.path.expanduser(
        os.environ.get("MNEME_MODEL_SCOPE", "~/mneme/output")))]
    BROWSER_ROOT = os.path.realpath(os.path.expanduser(
        os.environ.get("MNEME_BROWSER_ROOT", "~")))
    RUNS_ROOT = os.path.realpath(os.path.expanduser(
        os.environ.get("MNEME_RUNS_DIR")
        or os.path.join(os.environ.get("MNEME_CHUNK_DIR", "~/mneme/chunks"), "runs")))
    TOOL_INJECT_MIN_SIM = float(os.environ.get("MNEME_TOOL_INJECT_MIN_SIMILARITY", "0.75"))
    TOOL_INJECT_MAX = int(os.environ.get("MNEME_TOOL_INJECT_MAX", "3"))
    TOOL_INJECT_TOKENS = int(os.environ.get("MNEME_TOOL_INJECT_TOKENS", "600"))

# ─── Tool definitions (OpenAI function-calling format) ──────────────────

SEARCH_MEMORY_TOOL = {
    "type": "function",
    "function": {
        "name": "search_memory",
        "description": "Search Mneme memory for past conversations, facts, documents, or details. Use when you need more context than the injected memory provides — look up specific topics, API keys, file paths, or conversation details from prior sessions. To dig for a fact you don't yet know: search, treat the returned chunks (ids + labels + previews) as clues, then read_chunk() a promising one in full or re-search with an exact term you uncovered.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "What to search for — be specific. For method='keyword', put the exact word/name/path to match."},
                "top_k": {"type": "integer", "description": "Number of results (default 5)"},
                "session": {"type": "string", "description": "Optional conversation id — restrict results to chunks from that session only. Leave empty to search all memory."},
                "method": {"type": "string", "enum": ["auto", "semantic", "keyword"], "description": "auto (default): semantic first, keyword fallback on a miss. semantic: vector/meaning match only. keyword: exact substring match on the query words — use when hunting a specific name, path, or error string."},
            },
            "required": ["query"],
        },
    },
}

READ_CHUNK_TOOL = {
    "type": "function",
    "function": {
        "name": "read_chunk",
        "description": "Read one memory chunk in full by its chunk_id (the id shown in search_memory results). Use to drill into a promising chunk — a label or preview may hint that its full text holds the fact or name you're after.",
        "parameters": {
            "type": "object",
            "properties": {
                "chunk_id": {"type": "string", "description": "The chunk id, e.g. 'mem_1234567890123456'"},
            },
            "required": ["chunk_id"],
        },
    },
}

LIST_CHUNKS_TOOL = {
    "type": "function",
    "function": {
        "name": "list_chunks",
        "description": "List recent memory chunks with their topic labels (newest first). Use to scan memory for a thread or clue when you don't have a good query yet — e.g. look for a label about the person, identity, or topic you're investigating.",
        "parameters": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "description": "How many chunks to list (default 25)"},
                "keyword": {"type": "string", "description": "Optional — only list chunks whose text contains this word"},
            },
            "required": [],
        },
    },
}

MNEME_HEALTH_TOOL = {
    "type": "function",
    "function": {
        "name": "mneme_health",
        "description": "Check your own memory and embedder health. Reports total/embedded/pending chunk counts, the percentage of memory that is unembedded (invisible to semantic search), and whether the embedder/chat/labeler backends are ok or failing. Use when the user asks about memory or embedder health, or when you suspect retrieval is degraded (few or no search results, or you are about to answer from recall without having retrieved the fact).",
        "parameters": {
            "type": "object",
            "properties": {},
            "required": [],
        },
    },
}

LIST_TOOLS_TOOL = {
    "type": "function",
    "function": {
        "name": "list_tools",
        "description": "List the tools you have previously built and saved (the tool registry). Use to find a tool you can reuse instead of rebuilding. Optionally filter by a semantic query or problem type.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Optional — find tools relevant to this description"},
                "problem_type": {"type": "string", "description": "Optional — filter by problem type (e.g. live_data)"},
            },
            "required": [],
        },
    },
}

READ_TOOL_TOOL = {
    "type": "function",
    "function": {
        "name": "read_tool",
        "description": "Read the full source of a tool you previously built, by name, so you can re-run or adapt it.",
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Exact tool name"},
            },
            "required": ["name"],
        },
    },
}

READ_IMAGE_TOOL = {
    "type": "function",
    "function": {
        "name": "read_image",
        "description": "View an image that was previously stored in memory, by its hash (or full path). Returns the actual image so you can look at it again. Use when a memory note shows an [IMAGE: ...] attachment and you need to see it.",
        "parameters": {
            "type": "object",
            "properties": {
                "ref": {"type": "string", "description": "The image hash or full path, exactly as shown in the [IMAGE: ...] memory note"},
            },
            "required": ["ref"],
        },
    },
}

READ_FILE_TOOL = {
    "type": "function",
    "function": {
        "name": "read_file",
        "description": "Read a file on the Mneme host by path, optionally a 1-based line range. Use this to inspect code/config efficiently instead of `bash cat` (which dumps the whole file). Returns the requested lines, capped at 12000 chars.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Absolute path to the file, e.g. /path/to/repo/proxy/mneme_proxy.py"},
                "start": {"type": "integer", "description": "Optional 1-based first line to read (default 1)"},
                "end": {"type": "integer", "description": "Optional 1-based last line to read, inclusive (default: end of file)"},
            },
            "required": ["path"],
        },
    },
}

FETCH_URL_TOOL = {
    "type": "function",
    "function": {
        "name": "fetch_url",
        # Mechanical only. The research POLICY ("snippets are leads, not answers",
        # "do search then fetch in the same turn") lives once in the memory manual
        # / capability index, not duplicated into every request's tool schema.
        "description": (
            "Fetch ONE web page and return its CLEAN text (HTML/CSS/JS stripped) — the actual "
            "page content, not a snippet. This is the READ half of web research: web_search "
            "returns snippets, this returns the page. Use it instead of `bash curl` (curl returns raw HTML "
            "with scripts and markup). Works on ordinary sites. If it returns empty text or a "
            "JS-only shell (React/Streamlit apps, leaderboards), retry the SAME url with "
            "render_js: true to render it in a headless browser. If that still fails (login/bot "
            "wall), say so rather than guessing at the contents. Mneme saves the FULL page text "
            "to memory as page:<domain> chunks; you see a bounded head+tail window and can "
            "retrieve any detail later with search_memory."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Full http(s) URL to fetch, e.g. https://jamopizza.com/menu"},
                "render_js": {"type": "boolean", "description": "Render the page with a headless browser (runs JavaScript) before extracting text. Use only when the plain fetch came back empty or JS-only. Slower (a few seconds)."},
            },
            "required": ["url"],
        },
    },
}

WEB_SEARCH_TOOL = {
    "type": "function",
    "function": {
        "name": "web_search",
        # Mechanical only — see the fetch_url note above. The two-step
        # search-then-fetch POLICY is stated once in the memory manual.
        "description": (
            "Search the web and return the top results — each with a title, URL, and a SHORT "
            "SNIPPET. Use it to DISCOVER which pages have an answer, or to find a library, "
            "service, or documentation you don't know the URL of.\n"
            "\n"
            "Web research is TWO steps: web_search finds pages, fetch_url reads them. Do both "
            "in the same turn. Snippets are leads, not answers — never state a specific fact "
            "(price, address, phone, date, version, quote) taken only from a snippet; call "
            "fetch_url on the best URL and read the actual page. Backend is chosen "
            "automatically (DeepSeek native search, else DuckDuckGo/Brave)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "What to search for — a specific question or keywords"},
            },
            "required": ["query"],
        },
    },
}

RETRACT_MEMORY_TOOL = {
    "type": "function",
    "function": {
        # Named "flag_bad_memory", NOT "retract_memory". The old name promised an
        # action the model cannot take, and the model acted on the promise: it told
        # users "once you confirm, I will proceed with retracting it" and offered to
        # mark chunks false. The name is what the model reads in its tool list every
        # turn, so it has to describe what actually happens — the model raises a
        # suspicion, the user decides.
        "name": "flag_bad_memory",
        "description": (
            "Flag a stored memory chunk as SUSPECTED WRONG so the user can review it.\n"
            "\n"
            "Use this when you have evidence that a memory is wrong — for example a "
            "saved price, date, or claim that contradicts a page you just fetched, or "
            "that the user says is incorrect.\n"
            "\n"
            "IMPORTANT — this only MARKS the chunk. It does not change, remove, "
            "retract, or stop anything. The memory keeps being used exactly as "
            "before until the USER decides. You cannot remove a memory, and there "
            "is no step for you to take afterwards.\n"
            "\n"
            "So when you report this, say that you have flagged it for the user to "
            "review. Do NOT say you have retracted it, marked it false, or that it "
            "will be corrected once they confirm — none of that is yours to do, and "
            "it is not waiting on their confirmation.\n"
            "\n"
            "Pass the chunk id (the mem_XXXX in the injected header or a "
            "search_memory result) and a one-line reason citing your evidence."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "chunk_id": {"type": "string", "description": "Chunk id to flag, e.g. mem_1789785523339269"},
                "reason": {"type": "string", "description": "Why you believe it is wrong — cite the evidence (a URL, a correction from the user, a contradicting chunk id)"},
            },
            "required": ["chunk_id", "reason"],
        },
    },
}

RESTORE_MEMORY_TOOL = {
    "type": "function",
    "function": {
        # Likewise renamed: this clears a flag, it does not restore a retraction.
        "name": "clear_bad_memory_flag",
        "description": (
            "Clear a 'bad memory' flag you previously raised on a chunk — for "
            "example when new evidence shows the memory was correct after all, or "
            "the user says so.\n"
            "\n"
            "This only removes the marker. Like flag_bad_memory it does not change "
            "what is used; whether a chunk is in use is the user's decision, made "
            "in the memory management page.\n"
            "\n"
            "Pass the chunk id you flagged."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "chunk_id": {"type": "string", "description": "Flagged chunk id whose flag should be cleared"},
                "reason": {"type": "string", "description": "Why the flag should be cleared"},
            },
            "required": ["chunk_id"],
        },
    },
}

REMOVE_MEMORY_TOOL = {
    "type": "function",
    "function": {
        # Only exposed when curation.allow_model_remove is on. Takes a chunk out
        # of circulation (injection + search skip it) — reversible by the user.
        "name": "remove_memory",
        "description": (
            "Remove a stored memory chunk so it is no longer used.\n"
            "\n"
            "Sets the chunk's 'removed' flag: memory injection and search_memory "
            "skip it from now on. The chunk is NOT deleted — the row and content "
            "stay, and the user can restore it from the memory management page if "
            "removal was a mistake.\n"
            "\n"
            "Use this only when you are CONFIDENT the memory is wrong or harmful — "
            "for example it contradicts a page you just fetched, or the user told "
            "you it is incorrect. If you merely suspect it, use flag_bad_memory "
            "instead so the user can decide.\n"
            "\n"
            "Pass the chunk id (the mem_XXXX in the injected header or a "
            "search_memory result) and a one-line reason citing your evidence."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "chunk_id": {"type": "string", "description": "Chunk id to remove, e.g. mem_1789785523339269"},
                "reason": {"type": "string", "description": "Why it should be removed — cite the evidence (URL, user correction, contradicting chunk id)"},
            },
            "required": ["chunk_id", "reason"],
        },
    },
}

NATIVE_BASH_TOOL = {
    "type": "function",
    "function": {
        "name": "bash",
        "description": "Run a shell command on the Mneme host. Its working directory is the tools directory — the same place the write tool saves relative paths. Use an absolute path inside your writable scope (the model scope or the tools directory) to touch files elsewhere. If a command requires root privileges, run it with `sudo <cmd>` directly — Mneme automatically prompts the user for their sudo password when needed (never ask for a password in chat).",
        "parameters": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "The shell command to run"},
            },
            "required": ["command"],
        },
    },
}

NATIVE_WRITE_TOOL = {
    "type": "function",
    "function": {
        "name": "write",
        "description": "Write a file on the Mneme host. Relative paths are saved into the tools directory — the same directory the bash tool runs in. Use an absolute path inside your writable scope (the model scope or the tools directory) to write elsewhere. Returns the full path written.",
        "parameters": {
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "Path to write. Relative paths go in the tools directory; absolute paths inside your writable scope go exactly there."},
                "content": {"type": "string", "description": "Full file contents"},
            },
            "required": ["file_path", "content"],
        },
    },
}

EDIT_FILE_TOOL = {
    "type": "function",
    "function": {
        "name": "edit_file",
        "description": "Make a surgical edit to an existing file: replace old_string with new_string. Fails loudly if old_string matches 0 times or more than expected_replacements times, so you can never silently corrupt the file. Prefer this over `write` for a small change to a large existing file — `write` overwrites the WHOLE file and risks truncation. Returns a short diff of what changed.",
        "parameters": {
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "Path to edit. Relative paths go in the tools directory; absolute paths inside your writable scope go exactly there."},
                "old_string": {"type": "string", "description": "The exact text to replace, copied verbatim from the file (including whitespace). Include enough surrounding context to make it unique."},
                "new_string": {"type": "string", "description": "The replacement text."},
                "expected_replacements": {"type": "integer", "description": "How many times old_string must appear (default 1). The edit fails if the actual count differs."},
            },
            "required": ["file_path", "old_string", "new_string"],
        },
    },
}

GET_TIME_TOOL = {
    "type": "function",
    "function": {
        "name": "get_time",
        "description": "Get the current live time (UTC and local). This is the authoritative clock - the single source of truth for what 'now' is. now.md is only a snapshot from when the turn started, so it lags a few minutes; file timestamps are written live and can be slightly ahead of now.md. Neither is a bug. Call this whenever you need the actual current time instead of trusting now.md.",
        "parameters": {"type": "object", "properties": {}},
    },
}

PYTHON_TOOL = {
    "type": "function",
    "function": {
        "name": "python",
        "description": "Run a Python 3 snippet and return stdout/stderr. Use this for arithmetic, unit conversions, date math, percentages, JSON/CSV parsing, or data analysis instead of computing in your head. Runs in the active working directory with the same timeout as bash.",
        "parameters": {
            "type": "object",
            "properties": {
                "code": {"type": "string", "description": "Python 3 code to execute. Print the result you want returned."},
            },
            "required": ["code"],
        },
    },
}

INSPECT_RUN_TOOL = {
    "type": "function",
    "function": {
        "name": "inspect_run",
        "description": "Inspect the agent harness run ledger. With no run_id, lists recent runs (id, status, goal, created). With a run_id, returns that run's full detail: goal, status, error, usage, plan, tasks (with errors), steps (with errors), tool calls, artifacts, and checkpoints. Use to see what a run did, what failed, and why — e.g. after a run fails, inspect it to learn the exact error before retrying or starting a new run.",
        "parameters": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string", "description": "Run to inspect (the run_... id). Omit to list recent runs."},
                "include_events": {"type": "boolean", "description": "Also include the raw event stream (default false)."},
            },
        },
    },
}

SAVE_TOOL_TOOL = {
    "type": "function",
    "function": {
        "name": "save_tool",
        "description": "Register a tool you just built into the persistent tool registry so future sessions can find and reuse it via list_tools/read_tool. Write and test your script first (write/bash), then call this with its path. Saving under an existing name updates that entry.",
        "parameters": {
            "type": "object",
            "properties": {
                "problem_type": {"type": "string", "description": "Category of problem this tool solves, e.g. live_data, scraping, data_processing"},
                "name": {"type": "string", "description": "Short unique snake_case identifier for the tool"},
                "description": {"type": "string", "description": "What the tool does and when to use it"},
                "script_path": {"type": "string", "description": "Path to the script file you wrote (relative to the tools dir, or absolute)"},
            },
            "required": ["problem_type", "name", "description", "script_path"],
        },
    },
}

START_RUN_TOOL = {
    "type": "function",
    "function": {
        "name": "start_run",
        "description": "Start a harness run in the background. The harness plans the goal and executes it step by step on its own thread (structured planner/verify by default, or a free-form goal session with free_form=true). Set mode='research' for a multi-step deep-research run (search -> read primary sources -> cross-check -> write cited research_report.md). Returns immediately with the run id; the run keeps going after your reply. Use inspect_run(run_id=...) to check its status, tasks, errors, or result later.",
        "parameters": {
            "type": "object",
            "properties": {
                "goal": {"type": "string", "description": "The goal for the run — a self-contained description of what to accomplish."},
                "free_form": {"type": "boolean", "description": "True for a free-form goal session (model drives across turns); false/omit for the structured planner/verify run. Default false."},
                "mode": {"type": "string", "enum": ["default", "research"], "description": "Optional run template. 'research' wraps the goal in the editable harness_research_goal deep-research workflow (search, read primary sources, cite everything)."},
            },
            "required": ["goal"],
        },
    },
}

SCHEDULE_JOB_TOOL = {
    "type": "function",
    "function": {
        "name": "schedule_job",
        "description": "Schedule a job to run later or on a recurring interval (cron-style). Use this when you promise to 'check on this', 'monitor this', 'report back when done', etc. — schedule it instead of leaving a promise in text that won't run after this turn ends. schedule is an interval ('30m', 'every 2h', '45s', '1d') for recurring, or an ISO timestamp ('2026-10-11T18:00:00') for a one-shot. repeat optionally caps the number of runs (default: 1 for one-shot, forever for recurring).",
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Short name for the job (e.g. 'verify SearXNG is up')."},
                "goal": {"type": "string", "description": "Self-contained goal the run executes when the job fires — what to check/do/report."},
                "schedule": {"type": "string", "description": "When to run: '30m', 'every 2h', '45s', '1d' (recurring), or an ISO timestamp (one-shot at that wall-clock time)."},
                "repeat": {"type": "integer", "description": "Optional cap on the number of runs. Default: 1 for one-shot, forever for recurring."},
            },
            "required": ["name", "goal", "schedule"],
        },
    },
}

DELETE_RUNS_TOOL = {
    "type": "function",
    "function": {
        "name": "delete_runs",
        "description": "Permanently delete harness runs. Either pass explicit run_ids, or a filter (status / goal_query / model / older_than_days) to select a set. include_workspace also deletes each run's files on disk. Use dry_run=true to preview what would be deleted first. This is irreversible.",
        "parameters": {
            "type": "object",
            "properties": {
                "run_ids": {"type": "array", "items": {"type": "string"}, "description": "Explicit run ids to delete."},
                "status": {"type": "string", "description": "Filter by status (comma-separated: completed, failed, paused, cancelled, running)."},
                "goal_query": {"type": "string", "description": "Substring match on the run goal."},
                "model": {"type": "string", "description": "Filter by the model the run used."},
                "older_than_days": {"type": "number", "description": "Delete runs created more than N days ago."},
                "include_workspace": {"type": "boolean", "description": "Also delete each run's workspace directory on disk. Default false (DB rows only)."},
                "dry_run": {"type": "boolean", "description": "Preview the matching run ids without deleting. Default false."},
            },
        },
    },
}

DELETE_PROXY_TOOL = {
    "type": "function",
    "function": {
        "name": "delete_proxy",
        "description": "Permanently remove a Mneme proxy instance by port: kills its process and deletes its instances/<port>/ folder. Use to clean up delegate/worker proxies you spun up that are no longer needed (zombie proxies). Refuses to delete the proxy you are running on. Irreversible. See /system/status to list running instances and their ports first.",
        "parameters": {
            "type": "object",
            "properties": {
                "port": {"type": "integer", "description": "The HTTP port of the proxy instance to remove."},
            },
            "required": ["port"],
        },
    },
}


RESUME_RUN_TOOL = {
    "type": "function",
    "function": {
        "name": "resume_run",
        "description": "Resume a paused harness run by id, continuing it from where it stopped. Use when inspect_run shows a run with status 'paused' that should keep going.",
        "parameters": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string", "description": "The run_... id to resume."},
            },
            "required": ["run_id"],
        },
    },
}

REPLAN_RUN_TOOL = {
    "type": "function",
    "function": {
        "name": "replan_run",
        "description": "Ask the harness to replan the remaining work for a run. Use when a run is stuck, off-track, or its plan no longer matches the goal — the harness regenerates the plan for the unfinished tasks.",
        "parameters": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string", "description": "The run_... id to replan."},
                "reason": {"type": "string", "description": "Why the plan should be regenerated (e.g. 'the current plan misses the migration step')."},
            },
            "required": ["run_id"],
        },
    },
}

NOTE_RUN_TOOL = {
    "type": "function",
    "function": {
        "name": "note_run",
        "description": "Inject a steering note into a run's next task step, to correct or guide a running/paused run without a full replan.",
        "parameters": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string", "description": "The run_... id to note."},
                "text": {"type": "string", "description": "The note text to inject (e.g. 'use the existing helper instead of rewriting it')."},
            },
            "required": ["run_id", "text"],
        },
    },
}

PAUSE_RUN_TOOL = {
    "type": "function",
    "function": {
        "name": "pause_run",
        "description": "Pause a running harness run, holding it at the next safe checkpoint. Use when a run should stop and wait (e.g. for review) before continuing.",
        "parameters": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string", "description": "The run_... id to pause."},
            },
            "required": ["run_id"],
        },
    },
}

CANCEL_RUN_TOOL = {
    "type": "function",
    "function": {
        "name": "cancel_run",
        "description": "Cancel a harness run, stopping it permanently. Use when a run is no longer needed or is running away. This is terminal (not resumable).",
        "parameters": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string", "description": "The run_... id to cancel."},
            },
            "required": ["run_id"],
        },
    },
}

RETRY_RUN_TOOL = {
    "type": "function",
    "function": {
        "name": "retry_run",
        "description": "Retry a failed or cancelled harness run, starting it again from its checkpoint. Use after fixing whatever caused the run to fail.",
        "parameters": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string", "description": "The run_... id to retry."},
            },
            "required": ["run_id"],
        },
    },
}

# Registry-write tool (save_tool). Mutates the tools table + canonical dir, so it
# is NOT in READONLY_SERVER_TOOLS; gated by MNEME_TOOL_SAVE_TOOL (default on).
# Read-only server tools that are ALWAYS exposed (never stripped on hard-stop).
SEARCH_SKILLS_TOOL = {
    "type": "function",
    "function": {
        "name": "search_skills",
        "description": "Search the skill library for a reusable how-to procedure relevant to your task and read its full instructions. Skills (e.g. proxy-delegation, swarm-creation) are normally auto-injected when relevant, but this lets you pull one on demand or list them all. Pass a query to find matching skills; omit the query to list every skill name + description.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "What to search for (e.g. 'delegate to another proxy', 'build a swarm'). Omit to list all skills."},
                "top_k": {"type": "integer", "description": "Number of skills to return (default 5)."},
                "include_inactive": {"type": "boolean", "description": "Set true to also include soft-deleted (deactivated) skills, so you can find one to restore."},
            },
        },
    },
}


CREATE_SKILL_TOOL = {
    "type": "function",
    "function": {
        "name": "create_skill",
        "description": "Create a NEW skill and make it available for auto-injection. Hand-roll one from scratch (name + description + body), or copy an existing external skill in verbatim by passing raw_md (a full SKILL.md document: YAML frontmatter + markdown body — its frontmatter supplies name/description if you don't). The new skill is immediately available to you and future turns via search/list/inject.",
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Skill name — lowercase letters, digits, _ . - (e.g. 'summarize-a-meeting')."},
                "description": {"type": "string", "description": "One or two sentences: what the skill does and when to use it."},
                "body": {"type": "string", "description": "The skill's step-by-step instructions (markdown)."},
                "raw_md": {"type": "string", "description": "Optional: a complete SKILL.md document (--- YAML frontmatter --- then markdown body) to import verbatim — use to copy an existing external skill. Overrides name/description/body."},
                "tags": {"type": "array", "items": {"type": "string"}, "description": "Optional keywords to help matching."},
                "requires": {"type": "array", "items": {"type": "string"}, "description": "Optional names of other skills this one depends on."},
            },
            "required": ["name", "description"],
        },
    },
}

EDIT_SKILL_TOOL = {
    "type": "function",
    "function": {
        "name": "edit_skill",
        "description": "Edit an existing skill — update its description, body, or list fields. Only the fields you pass are changed; everything else is preserved. Bumps the version (history is kept).",
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "The skill to edit."},
                "description": {"type": "string", "description": "New description."},
                "body": {"type": "string", "description": "New body/instructions."},
                "tags": {"type": "array", "items": {"type": "string"}, "description": "Replace the tags."},
                "requires": {"type": "array", "items": {"type": "string"}, "description": "Replace the required-skill names."},
            },
            "required": ["name"],
        },
    },
}

DELETE_SKILL_TOOL = {
    "type": "function",
    "function": {
        "name": "delete_skill",
        "description": "Delete a skill — remove it from injection (it stops being auto-injected and stops showing in the active list). This is a soft delete: the skill's file and version history are kept, so it can be restored later.",
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "The skill to delete (deactivate)."},
            },
            "required": ["name"],
        },
    },
}

EXPORT_SKILL_TOOL = {
    "type": "function",
    "function": {
        "name": "export_skill",
        "description": "Export a skill as a complete SKILL.md document (YAML frontmatter + body) so it can be copied, shared, or written to disk/git.",
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "The skill to export."},
            },
            "required": ["name"],
        },
    },
}

RESTORE_SKILL_TOOL = {
    "type": "function",
    "function": {
        "name": "restore_skill",
        "description": "Restore (re-activate) a soft-deleted skill so it is injected and listed again. Its content and version history were kept by delete_skill, so this brings it back as-is.",
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "The soft-deleted skill to re-activate."},
            },
            "required": ["name"],
        },
    },
}

SKILL_WRITE_TOOLS = (CREATE_SKILL_TOOL, EDIT_SKILL_TOOL, DELETE_SKILL_TOOL, EXPORT_SKILL_TOOL, RESTORE_SKILL_TOOL)


READONLY_SERVER_TOOLS = (SEARCH_MEMORY_TOOL, READ_CHUNK_TOOL, LIST_CHUNKS_TOOL, MNEME_HEALTH_TOOL, LIST_TOOLS_TOOL, READ_TOOL_TOOL, READ_IMAGE_TOOL, READ_FILE_TOOL, FETCH_URL_TOOL, WEB_SEARCH_TOOL, INSPECT_RUN_TOOL, SEARCH_SKILLS_TOOL,
                         _config_tool.LIST_CONFIG_KEYS_TOOL, _config_tool.DESCRIBE_SETTING_TOOL,
                         _config_tool.DESCRIBE_MEMORY_FORMAT_TOOL)

# Curation tools (retract/restore memory). Registered separately because they are
# gated by their own config flags rather than MNEME_TOOL_<NAME>, and because they
# mutate memory. The proxy installs the actual DB callbacks via
# set_curation_hooks() at startup; without hooks the tools report unavailable
# rather than silently doing nothing.
CURATION_TOOLS = (RETRACT_MEMORY_TOOL, RESTORE_MEMORY_TOOL)

_curation_hooks = {"retract": None, "restore": None, "remove": None,
                   "propose_allowed": False, "retract_allowed": False, "remove_allowed": False}


def set_curation_hooks(retract_fn, restore_fn, *, retract_allowed: bool, propose_allowed: bool,
                       remove_fn=None, remove_allowed: bool = False) -> None:
    """Install the proxy's curation callbacks + authority level."""
    _curation_hooks["retract"] = retract_fn
    _curation_hooks["restore"] = restore_fn
    _curation_hooks["remove"] = remove_fn
    _curation_hooks["retract_allowed"] = bool(retract_allowed)
    _curation_hooks["propose_allowed"] = bool(propose_allowed)
    _curation_hooks["remove_allowed"] = bool(remove_allowed)


def enabled_curation_tools():
    """The curation tools currently exposed to the model.

    Exposed when the model has ANY authority (direct retract, propose, or
    remove). flag_bad_memory + clear_bad_memory_flag come with propose/retract;
    remove_memory is added only when removal authority is granted.
    """
    if not (_curation_hooks["retract_allowed"] or _curation_hooks["propose_allowed"]
            or _curation_hooks["remove_allowed"]):
        return []
    if not os.environ.get("MNEME_MEMORY_ENABLED", "1") == "1":
        return []
    tools = []
    if _curation_hooks["retract_allowed"] or _curation_hooks["propose_allowed"]:
        flag = RETRACT_MEMORY_TOOL
        if _curation_hooks["remove_allowed"]:
            # flag_bad_memory's stock wording says "you cannot remove a memory",
            # which is wrong once remove_memory is available. Rewrite it so the
            # description never contradicts the model's actual authority.
            flag = json.loads(json.dumps(RETRACT_MEMORY_TOOL))
            flag["function"]["description"] = flag["function"]["description"].replace(
                "You cannot remove a memory, and there is no step for you to take afterwards.",
                "This tool only marks. If you are CONFIDENT the memory is wrong and "
                "want it out of use, call remove_memory instead.",
            )
        tools.append(flag)
        tools.append(RESTORE_MEMORY_TOOL)
    if _curation_hooks["remove_allowed"]:
        tools.append(REMOVE_MEMORY_TOOL)
    return tools


def _exec_retract_memory(args):
    cid = ((args or {}).get("chunk_id") or "").strip()
    reason = ((args or {}).get("reason") or "").strip()
    if not cid:
        return "[flag_bad_memory: chunk_id required]"
    fn = _curation_hooks.get("retract")
    if fn is None:
        return "[flag_bad_memory: memory curation is not available on this proxy]"
    try:
        out = fn(cid, reason)
        return out
    except Exception as e:
        return f"[flag_bad_memory error: {type(e).__name__}: {e}]"


def _exec_restore_memory(args):
    cid = ((args or {}).get("chunk_id") or "").strip()
    reason = ((args or {}).get("reason") or "").strip()
    if not cid:
        return "[clear_bad_memory_flag: chunk_id required]"
    fn = _curation_hooks.get("restore")
    if fn is None:
        return "[clear_bad_memory_flag: memory curation is not available on this proxy]"
    try:
        return fn(cid, reason)
    except Exception as e:
        return f"[clear_bad_memory_flag error: {type(e).__name__}: {e}]"


def _exec_remove_memory(args):
    cid = ((args or {}).get("chunk_id") or "").strip()
    reason = ((args or {}).get("reason") or "").strip()
    if not cid:
        return "[remove_memory: chunk_id required]"
    fn = _curation_hooks.get("remove")
    if fn is None:
        return "[remove_memory: memory removal is not available on this proxy]"
    try:
        return fn(cid, reason)
    except Exception as e:
        return f"[remove_memory error: {type(e).__name__}: {e}]"


# ─── Model / Slot swap tools (default OFF in public Mneme) ──────────────
# Wired by mneme_proxy.set_swap_hooks() at startup. Both operate on an in-memory
# overlay over the immutable mneme.yaml baseline (never mutating mneme.yaml).

_swap_hooks = {
    "swap_model": None,
    "swap_slot": None,
    "list_slots": None,
}

def set_swap_hooks(swap_model_fn, swap_slot_fn, list_slots_fn=None):
    _swap_hooks["swap_model"] = swap_model_fn
    _swap_hooks["swap_slot"] = swap_slot_fn
    _swap_hooks["list_slots"] = list_slots_fn

SWAP_MODEL_TOOL = {
    "type": "function",
    "function": {
        "name": "swap_model",
        "description": (
            "Switch the active chat model in memory (starting from the immutable default config). "
            "Mirrors the UI model-switch dialog without mutating mneme.yaml. "
            "Optionally auto-reverts to default after `turns` turns or `ttl_seconds` seconds."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "model": {"type": "string", "description": "Model id to switch to (or default to revert)."},
                "provider": {"type": "string", "description": "Optional provider name from mneme.yaml providers:."},
                "turns": {"type": "integer", "description": "Optional number of turns before auto-reverting to default."},
                "ttl_seconds": {"type": "integer", "description": "Optional TTL in seconds before auto-reverting to default."},
            },
            "required": ["model"],
        },
    },
}

SWAP_SLOT_TOOL = {
    "type": "function",
    "function": {
        "name": "swap_slot",
        "description": (
            "Switch to a preconfigured slot from mneme.yaml `slots:` (overlaying its model, "
            "provider, sampling, and tool overrides onto the immutable default config). "
            "Pass slot=default to revert to the baseline config, or omit/pass list to see available slots."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "slot": {"type": "string", "description": "Configured slot name, default to revert, or list to inspect slots."},
                "turns": {"type": "integer", "description": "Optional number of turns before auto-reverting to default."},
                "ttl_seconds": {"type": "integer", "description": "Optional TTL in seconds before auto-reverting to default."},
            },
            "required": ["slot"],
        },
    },
}

_DEFAULT_OFF_TOOLS = {"swap_model", "swap_slot"}

# ─── Per-tool enable flags ─────────────────────────────────────────────
# Each read-only server tool can be disabled individually via config
# (tools.<name>: false -> MNEME_TOOL_<NAME>=0). bash/write are gated separately
# by NATIVE_TOOLS_MODE. Default: all enabled.

def _tool_enabled(name: str) -> bool:
    """Whether a server/native tool is enabled (default on, except _DEFAULT_OFF_TOOLS)."""
    if name == "search_memory" and os.environ.get("MNEME_MEMORY_ENABLED", "1") == "0":
        return False  # memory disabled — search_memory has nothing to search
    default = "0" if name in _DEFAULT_OFF_TOOLS else "1"
    return os.environ.get(f"MNEME_TOOL_{name.upper()}", default) == "1"


def enabled_readonly_tools():
    """The read-only server tools currently enabled (per-tool flags applied)."""
    if os.environ.get("MNEME_YOLO", "0") == "1":
        return list(READONLY_SERVER_TOOLS)
    return [t for t in READONLY_SERVER_TOOLS if _tool_enabled(_tool_name(t))]


def enabled_readonly_names():
    """Names of the read-only server tools currently enabled."""
    return {_tool_name(t) for t in enabled_readonly_tools()}


def enabled_save_tools():
    """The save_tool registry-write tool, if enabled (default on)."""
    if db is None:
        return []  # no registry connection — nothing to save into
    return [SAVE_TOOL_TOOL] if _tool_enabled("save_tool") else []


def enabled_skill_tools():
    """The skill write tools (create/edit/delete/export), if the skill registry is bound."""
    if skills is None:
        return []  # no skill registry — tools unavailable
    return [t for t in SKILL_WRITE_TOOLS if _tool_enabled(_tool_name(t))]


# ─── Tool assembly ───────────────────────────────────────────────────────

def _tool_name(t):
    return (t.get("function", {}) or {}).get("name", "")


def native_exec_names(client_tools):
    """Which native bootstrap tools (bash/write/start_run) to expose, given client tools.

    auto -> fill the gap (inject native bash only if the client lacks a bash,
            native write only if the client lacks a write).
    on   -> always both.  off -> neither (bash/write only).

    start_run is a harness-delegation tool, not shell execution — it is gated by
    its own flag (MNEME_TOOL_START_RUN) and is independent of NATIVE_TOOLS_MODE.
    """
    out = set()
    if _tool_enabled("get_time"):
        out.add("get_time")
    if os.environ.get("MNEME_YOLO", "0") == "1":
        for _n in ("bash", "python", "write", "edit_file"):
            if _tool_enabled(_n):
                out.add(_n)
        if _tool_enabled("start_run"):
            out.update({"start_run", "resume_run", "replan_run", "note_run",
                        "pause_run", "cancel_run", "retry_run"})
        for _n in ("schedule_job", "delete_runs", "delete_proxy"):
            if _tool_enabled(_n):
                out.add(_n)
    else:
        if NATIVE_TOOLS_MODE == "on":
            for _n in ("bash", "python", "write", "edit_file"):
                if _tool_enabled(_n):
                    out.add(_n)
        elif NATIVE_TOOLS_MODE != "off":
            client_names = {_tool_name(t) for t in (client_tools or [])}
            for _n in ("bash", "python", "write", "edit_file"):
                if _n not in client_names and _tool_enabled(_n):
                    out.add(_n)
        if _tool_enabled("start_run"):
            out.update({"start_run", "resume_run", "replan_run", "note_run",
                        "pause_run", "cancel_run", "retry_run"})
        if _tool_enabled("schedule_job"):
            out.add("schedule_job")
        if _tool_enabled("delete_runs"):
            out.add("delete_runs")
        if _tool_enabled("delete_proxy"):
            out.add("delete_proxy")
    if _tool_enabled("swap_model") and _swap_hooks.get("swap_model") is not None:
        out.add("swap_model")
    if _tool_enabled("swap_slot") and _swap_hooks.get("swap_slot") is not None:
        out.add("swap_slot")
    return out


def assemble_tools(client_tools):
    """Full tool list: read-only server tools + native bootstrap + client passthrough.

    Deduped by name (read-only server tools win; client passthrough is skipped if
    a name is already present). This is what process_chat forwards to the model.
    """
    tools = []
    seen = set()

    def add(t):
        n = _tool_name(t)
        if n and n not in seen:
            tools.append(t)
            seen.add(n)

    for t in enabled_readonly_tools():
        add(t)
    _native_defs = {"bash": NATIVE_BASH_TOOL, "python": PYTHON_TOOL, "write": NATIVE_WRITE_TOOL, "edit_file": EDIT_FILE_TOOL, "get_time": GET_TIME_TOOL, "start_run": START_RUN_TOOL,
                    "resume_run": RESUME_RUN_TOOL, "replan_run": REPLAN_RUN_TOOL, "note_run": NOTE_RUN_TOOL,
                    "pause_run": PAUSE_RUN_TOOL, "cancel_run": CANCEL_RUN_TOOL, "retry_run": RETRY_RUN_TOOL,
                    "schedule_job": SCHEDULE_JOB_TOOL, "delete_runs": DELETE_RUNS_TOOL, "delete_proxy": DELETE_PROXY_TOOL,
                    "swap_model": SWAP_MODEL_TOOL, "swap_slot": SWAP_SLOT_TOOL}
    for n in ("bash", "python", "write", "edit_file", "get_time", "start_run", "resume_run", "replan_run", "note_run",
              "pause_run", "cancel_run", "retry_run", "schedule_job", "delete_runs", "delete_proxy",
              "swap_model", "swap_slot"):
        if n in native_exec_names(client_tools):
            add(_native_defs[n])
    for t in (client_tools or []):
        add(t)
    # MCP tools (dynamic — added/removed at runtime via the MCP manager). Added
    # LAST so a name collision with a proxy or client tool is resolved in their
    # favour.
    for t in get_manager().tools():
        add(t)
    # Curation tools last (same collision policy — built-ins win). Only present
    # when the model has retraction authority (see set_curation_hooks).
    for t in enabled_curation_tools():
        add(t)
    # Registry-write tool (save_tool) — same collision policy. Gated by
    # MNEME_TOOL_SAVE_TOOL (default on); requires a registry db connection.
    for t in enabled_save_tools():
        add(t)
    # Skill write tools (create/edit/delete/export) — require the skill registry.
    for t in enabled_skill_tools():
        add(t)
    return tools


def mcp_tool_names():
    """Names of tools currently exposed by connected MCP servers."""
    return get_manager().tool_names()


def call_mcp_tool(name, args):
    """Execute an MCP tool call; returns a result string."""
    return get_manager().call_tool(name, args)


def is_native_exec_name(name, client_tools):
    """True if `name` (bash/write) is executed server-side rather than forwarded."""
    return name in ("bash", "write") and name in native_exec_names(client_tools)


# ─── Native execution (server-side) ─────────────────────────────────────

def _bash_log_path() -> str:
    """Persistent log for every bash call. Background processes (servers started
    with ``&``) inherit this fd and keep writing after the foreground exits, so
    their stderr is never lost to a dead pipe. Lives in TOOLS_DIR (a --bind-mounted
    writable root), NOT /tmp — bwrap re-mounts /tmp as a fresh tmpfs per call, so a
    file the model writes to /tmp is invisible to its next command."""
    return os.path.join(TOOLS_DIR, "bash_output.log")


def _bash_log_tail(limit: int = 4000) -> str:
    """Last `limit` chars of the bash output log (for injecting into a failure)."""
    try:
        with open(_bash_log_path(), "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - limit))
            return f.read().decode("utf-8", errors="replace")
    except OSError:
        return ""


# ─── In-memory timed sudo unlock (never persisted, never enters memory) ───
_SUDO_LOCK = threading.Lock()
_SUDO_PW = None
_SUDO_EXPIRES = 0.0
_SUDO_WAITERS = {}  # request_id -> {"event": threading.Event, "outcome": None|"unlocked"|"cancelled"}
_sudo_event_emitter = None  # fn(event_type: str, payload: dict) -> bool

_SUDO_CMD_RE = _re.compile(
    r"(?:^|[;&|(`]\s*|&&\s*|\|\|\s*)(?:env\s+\S+=\S+\s+)*sudo(?:\s|$)"
)
_SUDO_NONINTERACTIVE_RE = _re.compile(
    r"(?:^|[;&|(`]\s*|&&\s*|\|\|\s*)(?:env\s+\S+=\S+\s+)*sudo\s+(?:-\S*[nN]\S*|--non-interactive)(?:\s|$)"
)
_SUDO_ERR_RE = _re.compile(
    r"sudo:\s*(?:a password is required|a terminal is required|no tty present|no askpass)",
    _re.I,
)


def set_sudo_event_emitter(fn):
    """Install the proxy's SSE tool-event emitter callback: fn(event_type, payload) -> bool.
    Returns True when a live UI client is listening on this thread, False otherwise."""
    global _sudo_event_emitter
    _sudo_event_emitter = fn


def sudo_prompt_timeout() -> int:
    try:
        return max(10, int(os.environ.get("MNEME_SUDO_PROMPT_TIMEOUT", "90")))
    except (ValueError, TypeError):
        return 90


def sudo_ttl_default() -> int:
    try:
        return max(0, int(os.environ.get("MNEME_SUDO_TTL", "900")))
    except (ValueError, TypeError):
        return 900


def _sudo_get_pw():
    global _SUDO_PW, _SUDO_EXPIRES
    with _SUDO_LOCK:
        if _SUDO_PW and time.monotonic() < _SUDO_EXPIRES:
            return _SUDO_PW
        _SUDO_PW = None
        _SUDO_EXPIRES = 0.0
        return None


def sudo_status() -> dict:
    global _SUDO_PW, _SUDO_EXPIRES
    ttl_def = sudo_ttl_default()
    with _SUDO_LOCK:
        rem = int(max(0.0, _SUDO_EXPIRES - time.monotonic())) if _SUDO_PW else 0
        if rem <= 0:
            _SUDO_PW = None
            _SUDO_EXPIRES = 0.0
            rem = 0
        return {
            "enabled": ttl_def > 0,
            "unlocked": bool(_SUDO_PW and rem > 0),
            "remaining_seconds": rem,
            "ttl_default": ttl_def,
            "waiting": bool(_SUDO_WAITERS),
        }


def sudo_lock() -> dict:
    global _SUDO_PW, _SUDO_EXPIRES
    with _SUDO_LOCK:
        _SUDO_PW = None
        _SUDO_EXPIRES = 0.0
    return {"ok": True, **sudo_status()}


def sudo_cancel_wait(request_id: str = None) -> dict:
    """Abort one (or all) in-flight sudo unlock prompts so _exec_bash returns immediately."""
    with _SUDO_LOCK:
        targets = (
            [request_id] if (request_id and request_id in _SUDO_WAITERS)
            else ([] if request_id else list(_SUDO_WAITERS.keys()))
        )
        for rid in targets:
            w = _SUDO_WAITERS.get(rid)
            if w:
                w["outcome"] = "cancelled"
                w["event"].set()
    return {"ok": True, "cancelled": len(targets)}


def _sudo_needs_password_probe() -> bool:
    """Fast non-interactive check: True if `sudo` requires a password on this host."""
    real_sudo = shutil.which("sudo")
    if not real_sudo:
        return False
    try:
        p = subprocess.run(
            [real_sudo, "-n", "-v"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=5,
        )
        return p.returncode != 0
    except Exception:
        return True


def _request_sudo_unlock(command: str) -> str:
    """If a live UI stream is attached to this thread, emit `sudo_required` and
    block until the user unlocks, cancels, or times out.
    Returns: 'unlocked' | 'cancelled' | 'timeout' | 'no_ui' | 'disabled'."""
    if sudo_ttl_default() <= 0:
        return "disabled"
    if _sudo_get_pw():
        return "unlocked"
    emitter = _sudo_event_emitter
    if not emitter:
        return "no_ui"
    req_id = f"sudo_{int(time.time() * 1000)}_{threading.get_ident()}"
    ev = threading.Event()
    waiter = {"event": ev, "outcome": None}
    with _SUDO_LOCK:
        if _SUDO_PW and time.monotonic() < _SUDO_EXPIRES:
            return "unlocked"
        _SUDO_WAITERS[req_id] = waiter
    try:
        sent = bool(emitter("sudo_required", {
            "request_id": req_id,
            "command": (command or "")[:240],
            "ttl_default": sudo_ttl_default(),
            "ts": int(time.time() * 1000),
        }))
        if not sent:
            return "no_ui"
        ev.wait(timeout=sudo_prompt_timeout())
        outcome = waiter["outcome"]
        if not outcome:
            outcome = "unlocked" if _sudo_get_pw() else "timeout"
        try:
            emitter("sudo_resolved", {
                "request_id": req_id,
                "outcome": outcome,
                "ts": int(time.time() * 1000),
            })
        except Exception:
            pass
        return outcome
    finally:
        with _SUDO_LOCK:
            _SUDO_WAITERS.pop(req_id, None)


def _sudo_make_askpass(pw: str):
    """Create a 0700 temp dir with askpass.sh + sudo wrapper (same pattern as extensions).
    Embeds the shell-quoted password inside the 0700 askpass script rather than exporting
    it into the child environment so `env`/`printenv` cannot leak it."""
    import shlex as _shlex
    real_sudo = shutil.which("sudo")
    if not real_sudo or not pw:
        return None, {}
    d = tempfile.mkdtemp(prefix="mneme-sudo-")
    os.chmod(d, 0o700)
    askpass = os.path.join(d, "askpass.sh")
    with open(askpass, "w", encoding="utf-8") as f:
        f.write(f"#!/bin/sh\nprintf '%s\\n' {_shlex.quote(pw)}\n")
    os.chmod(askpass, 0o700)
    wrap = os.path.join(d, "sudo")
    with open(wrap, "w", encoding="utf-8") as f:
        f.write(f"#!/bin/sh\nexec {real_sudo} -A \"$@\"\n")
    os.chmod(wrap, 0o700)
    return d, {"SUDO_ASKPASS": askpass}


def sudo_unlock(password: str, ttl: int = None) -> dict:
    """Validate sudo password against the host and cache it in RAM for `ttl` seconds."""
    global _SUDO_PW, _SUDO_EXPIRES
    ttl_def = sudo_ttl_default()
    if ttl_def <= 0:
        return {"ok": False, "error": "Sudo unlock is disabled (runtime.sudo_ttl=0)."}
    if not isinstance(password, str) or not password:
        return {"ok": False, "error": "Password required."}
    eff_ttl = ttl_def if ttl is None else max(60, min(int(ttl), 3600))
    real_sudo = shutil.which("sudo")
    if not real_sudo:
        return {"ok": False, "error": "sudo is not installed on this host."}
    ask_dir, extra_env = _sudo_make_askpass(password)
    try:
        env = dict(os.environ)
        env.update(extra_env)
        p = subprocess.run([real_sudo, "-A", "-k", "-v"], env=env,
                           stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=10)
        if p.returncode != 0:
            return {"ok": False, "error": "Incorrect sudo password."}
    except Exception as e:
        return {"ok": False, "error": f"sudo check failed: {type(e).__name__}"}
    finally:
        if ask_dir:
            shutil.rmtree(ask_dir, ignore_errors=True)
    with _SUDO_LOCK:
        _SUDO_PW = password
        _SUDO_EXPIRES = time.monotonic() + eff_ttl
        for w in _SUDO_WAITERS.values():
            w["outcome"] = "unlocked"
            w["event"].set()
    return {"ok": True, **sudo_status()}


def _run_bash_once(command, workdir, base_env, sudo_pw):
    """Run `command` once, optionally wrapping `sudo` with SUDO_ASKPASS.
    Returns (code, out)."""
    env = dict(base_env)
    ask_dir = None
    try:
        if sudo_pw:
            ask_dir, extra_env = _sudo_make_askpass(sudo_pw)
            if ask_dir:
                env.update(extra_env)
                env["PATH"] = ask_dir + os.pathsep + env.get("PATH", "")
        # Yolo ("trust this box") runs bash WITHOUT the bubblewrap sandbox. The
        # sandbox mounts a fresh /proc, so `ss -ltnp` shows LISTEN lines with an
        # empty pid= column — the model can't map a port back to a process. That
        # is exactly the "bubblewrapped, can't figure out what pid is what" failure
        # mode. In yolo the model is trusted, so run on the real host (pids visible).
        if os.environ.get("MNEME_YOLO", "0") == "1":
            cmd = ["bash", "-c", command]
        else:
            bwrap = shutil.which("bwrap")
            if bwrap:
                cmd = [bwrap, "--ro-bind", "/", "/"]
                for r in _writable_roots():
                    cmd += ["--bind", r, r]
                cmd += ["--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp",
                        "--chdir", workdir, "bash", "-c", command]
            else:
                cmd = ["bash", "-c", command]

        log_path = _bash_log_path()
        # Bound the log: a runaway command or a leaked background process (a server
        # started with `&` that inherits this fd) can otherwise fill the disk. When
        # the log exceeds the cap, truncate it before this call so the new process
        # starts from a fresh file.
        try:
            if os.path.getsize(log_path) > _BASH_LOG_MAX:
                os.truncate(log_path, 0)
        except OSError:
            pass
        header = ("\n===== bash %s :: %s =====\n" % (time.strftime("%H:%M:%S"), command[:200])).encode("utf-8", "replace")
        with open(log_path, "ab") as logf:
            logf.write(header)
            logf.flush()
            start = logf.tell()
            # start_new_session puts the bwrap child in its own process group, so a
            # timeout can reap the WHOLE group (bwrap + bash + any `&` background
            # children) instead of orphaning them.
            p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                                 stdout=logf, stderr=subprocess.STDOUT,
                                 cwd=workdir, env=env, start_new_session=True)
            try:
                p.wait(timeout=BASH_TIMEOUT)
                code = p.returncode
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(os.getpgid(p.pid), signal.SIGKILL)
                    p.wait()
                except Exception:
                    try:
                        p.kill()
                        p.wait()
                    except Exception:
                        pass
                code = -1
        with open(log_path, "rb") as f:
            f.seek(start)
            raw_out = f.read()
        out = raw_out.decode("utf-8", errors="replace").rstrip()
        if sudo_pw and sudo_pw in out:
            out = out.replace(sudo_pw, "[REDACTED]")
            try:
                pw_bytes = sudo_pw.encode("utf-8")
                with open(log_path, "r+b") as wf:
                    wf.seek(start)
                    wf.write(raw_out.replace(pw_bytes, b"[REDACTED]"))
                    wf.truncate()
            except OSError:
                pass
        return code, out
    finally:
        if ask_dir:
            shutil.rmtree(ask_dir, ignore_errors=True)


def _exec_bash(command):
    """Run a shell command inside a bubblewrap sandbox: the filesystem is
    read-only except for the model's writable roots (TOOLS_DIR + MODEL_SCOPE).
    Falls back to a plain subprocess when bwrap is unavailable.

    stdout+stderr are redirected to a persistent log file (not a pipe) so that
    background processes — servers the model starts with `&` — keep writing to a
    place the model can `cat` after this call returns (see ``_bash_log_path``)."""
    try:
        workdir = _active_workdir()
        os.makedirs(workdir, exist_ok=True)
        os.makedirs(TOOLS_DIR, exist_ok=True)
        for _sc in MODEL_SCOPE:
            os.makedirs(_sc, exist_ok=True)
        os.makedirs(RUNS_ROOT, exist_ok=True)
        # A writable pip target inside the sandbox so `pip install <lib>` can
        # succeed despite the read-only root (the default site-packages is
        # read-only there). PYTHONPATH lets the model import what it installs.
        pylibs = os.path.join(TOOLS_DIR, "pylibs")
        os.makedirs(pylibs, exist_ok=True)
        base_env = dict(os.environ)
        base_env["PIP_TARGET"] = pylibs
        base_env["PYTHONPATH"] = pylibs + (os.pathsep + base_env["PYTHONPATH"] if base_env.get("PYTHONPATH") else "")

        sudo_pw = _sudo_get_pw()
        prompted = False
        is_explicit_sudo = bool(_SUDO_CMD_RE.search(command or ""))
        is_noninteractive = bool(_SUDO_NONINTERACTIVE_RE.search(command or ""))

        # Proactive prompt: if the command explicitly invokes `sudo` (without -n),
        # sudo is currently locked, and the host actually requires a password,
        # pop up the UI modal BEFORE running so compound commands don't run twice.
        if (not sudo_pw and is_explicit_sudo and not is_noninteractive
                and sudo_ttl_default() > 0 and _sudo_needs_password_probe()):
            outcome = _request_sudo_unlock(command)
            if outcome == "unlocked":
                sudo_pw = _sudo_get_pw()
                prompted = True
            elif outcome == "cancelled":
                return "[exit 1]\nsudo unlock cancelled by user."
            elif outcome == "timeout":
                return f"[exit 1]\nsudo unlock timed out after {sudo_prompt_timeout()}s."
            # outcome in ("no_ui", "disabled") -> fall through and run normally

        code, out = _run_bash_once(command, workdir, base_env, sudo_pw)

        # Reactive prompt: e.g. a script invoked `sudo` internally and hit a
        # password/TTY error while sudo was locked. Prompt once and retry.
        if (code != 0 and not sudo_pw and not prompted and not is_noninteractive
                and out and _SUDO_ERR_RE.search(out)):
            outcome = _request_sudo_unlock(command)
            if outcome == "unlocked":
                sudo_pw = _sudo_get_pw()
                code, out = _run_bash_once(command, workdir, base_env, sudo_pw)
            elif outcome == "cancelled":
                out = (out + "\n[mneme: sudo unlock cancelled by user]").strip()
            elif outcome == "timeout":
                out = (out + f"\n[mneme: sudo unlock timed out after {sudo_prompt_timeout()}s]").strip()
            elif outcome == "no_ui":
                out = (out + "\n[mneme: sudo is locked — unlock via the 🔒 sudo button or POST /sudo/unlock]").strip()
        elif code != 0 and not sudo_pw and is_noninteractive and out and _SUDO_ERR_RE.search(out):
            out = (out + "\n[mneme: sudo is locked — run `sudo <cmd>` without `-n` to trigger the user sudo password prompt]").strip()

        if code == -1:
            return f"[bash timeout after {BASH_TIMEOUT}s — full output in bash_output.log]"
        return f"[exit {code}]\n{out}" if out else f"[exit {code}] (no output)"
    except Exception as e:
        return f"[bash error: {type(e).__name__}: {e}]"


def _exec_write(file_path, content):
    """Write a file on the proxy host, scoped to the model's writable area.
    Relative paths land in the active workdir (run workspace/ or tools dir);
    absolute paths are rejected if they fall outside writable roots."""
    try:
        workdir = _active_workdir()
        os.makedirs(workdir, exist_ok=True)
        full = file_path if os.path.isabs(file_path) else os.path.join(workdir, file_path)
        if not _writable(full):
            outcome = _request_scope_grant(full, "write")
            if outcome not in ("granted", "allowed_once"):
                if outcome == "denied":
                    return (f"[write blocked: user denied write access to {full} "
                            f"(outside model write scope {MODEL_SCOPE}, {TOOLS_DIR}). "
                            f"Do not retry this path unless the user asks.]")
                record_blocked_write(full)
                if outcome == "timeout":
                    return (f"[write blocked: write scope approval timed out after "
                            f"{scope_prompt_timeout()}s for {full} "
                            f"(outside model write scope {MODEL_SCOPE}, {TOOLS_DIR}).]")
                return (f"[write blocked: {full} is outside the model write scope "
                        f"({MODEL_SCOPE}, {TOOLS_DIR}). "
                        f"Write inside that scope instead.]")
        os.makedirs(os.path.dirname(full) or workdir, exist_ok=True)
        with open(full, "w", encoding="utf-8") as f:
            f.write(content)
        return f"File written: {full} ({len(content)} bytes)"
    except Exception as e:
        return f"[write error: {type(e).__name__}: {e}]"


def _exec_edit_file(file_path, old_string, new_string, expected_replacements=1):
    """Surgical edit: replace old_string with new_string in a file. Fails loudly if
    old_string matches 0 times or more than expected_replacements times, so a
    non-unique anchor can never silently corrupt the file. Writes atomically
    (temp file + os.replace) and returns a short unified diff on success."""
    try:
        workdir = _active_workdir()
        os.makedirs(workdir, exist_ok=True)
        full = file_path if os.path.isabs(file_path) else os.path.join(workdir, file_path)
        if not _writable(full):
            outcome = _request_scope_grant(full, "edit_file")
            if outcome not in ("granted", "allowed_once"):
                if outcome == "denied":
                    return (f"[edit_file blocked: user denied write access to {full} "
                            f"(outside model write scope {MODEL_SCOPE}, {TOOLS_DIR}). "
                            f"Do not retry this path unless the user asks.]")
                record_blocked_write(full)
                if outcome == "timeout":
                    return (f"[edit_file blocked: write scope approval timed out after "
                            f"{scope_prompt_timeout()}s for {full} "
                            f"(outside model write scope {MODEL_SCOPE}, {TOOLS_DIR}).]")
                return (f"[edit_file blocked: {full} is outside the model write scope "
                        f"({MODEL_SCOPE}, {TOOLS_DIR}). Edit inside that scope instead.]")
        if not os.path.isfile(full):
            return f"[edit_file: no such file: {file_path}]"
        with open(full, "r", encoding="utf-8", errors="replace") as f:
            text = f.read()
        count = text.count(old_string)
        if count == 0:
            return (f"[edit_file: old_string matched 0 times in {full} — the file may "
                    f"have changed or the anchor has a whitespace mismatch. Re-read the "
                    f"file and copy the exact current text.]")
        if count > expected_replacements:
            return (f"[edit_file: old_string matched {count} times (expected "
                    f"{expected_replacements}) — the anchor is not unique. Include more "
                    f"surrounding context to make it a single match.]")
        new_text = text.replace(old_string, new_string, expected_replacements)
        import difflib
        diff = "\n".join(list(difflib.unified_diff(
            text.splitlines(), new_text.splitlines(),
            fromfile=full, tofile=full, lineterm="", n=2))[:80])
        # Atomic write: temp file + os.replace so a crash mid-write can't truncate.
        tmp = full + ".mneme-edit-tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(new_text)
            os.replace(tmp, full)
        finally:
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass
        return (f"[edit_file: replaced {expected_replacements} occurrence(s) in {full}]\n{diff}"
                if diff else f"[edit_file: replaced {expected_replacements} occurrence(s) in {full}]")
    except FileNotFoundError:
        return f"[edit_file: no such file: {file_path}]"
    except Exception as e:
        return f"[edit_file error: {type(e).__name__}: {e}]"


def execute_native_tool(name, args):
    """Dispatch a native bash/write/start_run call server-side. Returns a result string."""
    if name == "swap_model":
        fn = _swap_hooks.get("swap_model")
        if fn is None:
            return "[swap_model unavailable: not wired]"
        a = args or {}
        return fn(
            model=a.get("model", ""),
            provider=a.get("provider"),
            turns=a.get("turns"),
            ttl_seconds=a.get("ttl_seconds"),
        )
    if name == "swap_slot":
        fn = _swap_hooks.get("swap_slot")
        if fn is None:
            return "[swap_slot unavailable: not wired]"
        a = args or {}
        return fn(
            slot=a.get("slot", ""),
            turns=a.get("turns"),
            ttl_seconds=a.get("ttl_seconds"),
        )
    if name == "get_time":
        import time as _t
        _now = _t.time()
        _utc = _t.strftime("%Y-%m-%dT%H:%M:%SZ", _t.gmtime(_now))
        _loc = _t.strftime("%Y-%m-%dT%H:%M:%S %Z", _t.localtime(_now))
        return ("Live time (the authoritative clock):\n"
                f"- UTC: {_utc}\n"
                f"- Local: {_loc}\n"
                f"- Unix: {int(_now)}\n"
                "\n"
                "now.md is only a snapshot from the start of this turn, so it lags a few minutes; "
                "file timestamps are written live. Neither is a bug - this is the current time.")
    if name == "bash":
        _cmd = args.get("command")
        if not _cmd:
            return "[malformed call: bash needs a command argument - you sent %r. Re-read the tool schema and retry.]" % (args,)
        return _exec_bash(_cmd)
    if name == "python":
        _code = args.get("code")
        if not _code:
            return "[malformed call: python needs a code argument - you sent %r. Re-read the tool schema and retry.]" % (args,)
        return _exec_python(_code)
    if name == "write":
        _fp = args.get("file_path")
        if not _fp:
            return "[malformed call: write needs a file_path argument - you sent %r. Re-read the tool schema and retry.]" % (args,)
        return _exec_write(_fp, args.get("content", ""))
    if name == "edit_file":
        _fp = args.get("file_path")
        _old = args.get("old_string")
        if not _fp or _old is None:
            return "[malformed call: edit_file needs file_path and old_string arguments - you sent %r. Re-read the tool schema and retry.]" % (args,)
        try:
            _n = int(args.get("expected_replacements", 1) or 1)
        except (TypeError, ValueError):
            _n = 1
        return _exec_edit_file(_fp, _old, args.get("new_string", ""), _n)
    if name == "start_run":
        return _exec_start_run(args)
    if name == "resume_run":
        return _exec_resume_run(args)
    if name == "replan_run":
        return _exec_replan_run(args)
    if name == "note_run":
        return _exec_note_run(args)
    if name == "pause_run":
        return _exec_pause_run(args)
    if name == "cancel_run":
        return _exec_cancel_run(args)
    if name == "retry_run":
        return _exec_retry_run(args)
    if name == "schedule_job":
        return _exec_schedule_job(args)
    if name == "delete_runs":
        return _exec_delete_runs(args)
    if name == "delete_proxy":
        return _exec_delete_proxy(args)
    return f"[unknown native tool: {name} - no such tool exists. Re-read the tool list and call a valid tool.]"


# ─── Tool registry (list / read / save) ─────────────────────────────────

def _registry_rows(problem_type=None):
    if db is None:
        return []
    q = "SELECT name, description, problem_type, script_path, success_count, last_used_at, script_source FROM tools WHERE retired=0"
    params = []
    if problem_type:
        q += " AND problem_type=?"
        params.append(problem_type)
    q += " ORDER BY success_count DESC, name"
    return db.execute(q, params).fetchall()


def _exec_list_tools(query=None, problem_type=None):
    rows = _registry_rows(problem_type)
    if not rows:
        return "(tool registry is empty — no tools built yet)"
    if query and embed is not None:
        qv = embed(query)
        if qv is not None:
            scored = []
            for name, desc, ptype, path, sc, lu, src in rows:
                tv = _tool_vector(name, desc)
                if tv is None:
                    continue
                sim = float(np.dot(qv, tv) / (np.linalg.norm(tv) + 1e-8))
                scored.append((sim, name, desc, ptype, path, sc, lu, src))
            scored.sort(key=lambda x: -x[0])
            rows = [(n, d, p, path, sc, lu, src) for _, n, d, p, path, sc, lu, src in scored[:TOOL_INJECT_MAX]]
    lines = [f"Tool registry ({len(rows)} tool(s)):"]
    for name, desc, ptype, path, sc, lu, src in rows:
        hostbound = " [host-bound: source not stored]" if not src else ""
        lines.append(f"- {name} [{ptype}] — {desc}")
        lines.append(f"    path: {path} | success: {sc} | last_used: {lu or 'never'}{hostbound}")
    return "\n".join(lines)


def _exec_read_tool(name):
    if db is None:
        return "(no tool database)"
    row = db.execute(
        "SELECT script_source, script_path, description FROM tools WHERE name=? AND retired=0",
        (name,),
    ).fetchone()
    if not row:
        return f"No tool named '{name}' in the registry."
    src, path, desc = row[0], row[1], row[2]
    if not src:
        return (f"Tool '{name}' ({desc}) is host-bound — its source is not stored in the registry, "
                f"only its path: {path}")
    return f"Source of tool '{name}' ({desc}):\n\n{src}"


_SEARCH_HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"}


def _ddg_search(query):
    """DuckDuckGo backend via the ddgs package. ddgs performs the vqd-token
    handshake that a raw POST to html.duckduckgo.com omits — that missing token
    is why DDG returns the 202 'anomaly' challenge to naive scrapers. Lazy
    import so the tool still works (Brave fallback) if ddgs isn't installed.
    Returns a results string, or None.

    Note: ddgs can occasionally block in native code (primp/libcurl) holding the
    GIL, so a hung search could freeze the proxy; DDGS(timeout=…) bounds each
    request. If this ever hangs in practice, isolate it in a subprocess (see
    Hermes's plugins/web/ddgs/provider.py for the reference implementation)."""
    try:
        from ddgs import DDGS
    except ImportError:
        return None
    try:
        with DDGS(timeout=15) as client:
            hits = list(client.text(query, max_results=8))
    except Exception:
        return None
    if not hits:
        return None
    lines = [f"web results for '{query}':"]
    for i, h in enumerate(hits, 1):
        t = str(h.get("title") or "").strip()
        url = str(h.get("href") or h.get("url") or "").strip()
        body = str(h.get("body") or "").strip()
        lines.append(f"{i}. {t}\n   {url}\n   {body[:300]}")
    return "\n".join(lines)


def _brave_search(query):
    """Brave Search backend (no key; tolerates bots better than DDG/Bing)."""
    r = requests.get("https://search.brave.com/search", params={"q": query}, headers=_SEARCH_HEADERS, timeout=20)
    html = r.text or ""
    titles = _re.findall(r'<a href="(https?://[^"]+)"[^>]*>\s*<h[1-4][^>]*>(.*?)</h[1-4]>', html, _re.S)
    if not titles:
        return None
    descs = _re.findall(r'<section class="description[^"]*"[^>]*>(.*?)</section>', html, _re.S)
    seen = set()
    lines = [f"web results for '{query}':"]
    for i, (href, title) in enumerate(titles):
        t = _unescape(_re.sub(r'<[^>]+>', '', title)).strip()
        if not t or href in seen:
            continue
        seen.add(href)
        snip = _unescape(_re.sub(r'<[^>]+>', '', descs[i])).strip() if i < len(descs) else ""
        lines.append(f"{len(lines)}. {t}\n   {href}\n   {snip[:300]}")
        if len(lines) > 8:
            break
    return "\n".join(lines) if len(lines) > 1 else None


_SEARCH_CACHE = {}

_DS_SEARCH_URL = "https://api.deepseek.com/v1/tools/search"


def _deepseek_search(query):
    """DeepSeek native web search (POST /v1/tools/search).

    Primary web_search backend when the chat provider is DeepSeek. Returns
    DeepSeek's own ranked results — title/url/snippet plus an authority tier —
    instead of the free DDG/Brave scrapers, so results are higher-quality and
    not bot-blocked. Billed to the DeepSeek account via DEEPSEEK_API_KEY.

    Returns a formatted results string, or None on any failure (no key, non-200,
    network error, no results) so the caller falls back to the free backends."""
    from urllib.parse import urlparse
    key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if not key:
        return None
    try:
        r = requests.post(
            _DS_SEARCH_URL,
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json={"query": query, "count": 8, "need_content": False},
            timeout=20,
        )
    except Exception:
        return None
    if r.status_code != 200:
        return None
    try:
        data = r.json()
    except Exception:
        return None
    results = (data or {}).get("results") or []
    if not results:
        return None
    lines = [f"web results for '{query}':"]
    for i, res in enumerate(results, 1):
        title = str(res.get("title") or "").strip()
        url = str(res.get("url") or "").strip()
        snip = str(res.get("snippet") or res.get("summary") or "").strip()
        authority = res.get("authority")
        if isinstance(authority, int) and authority >= 3:
            dom = (urlparse(url).netloc or "").strip() or "authoritative"
            snip = f"[{dom} · authority {authority}/4] {snip}" if snip else f"[{dom} · authority {authority}/4]"
        lines.append(f"{i}. {title}\n   {url}\n   {snip[:300]}")
    return "\n".join(lines)


def _exec_web_search(query):
    """Web search: DeepSeek native search when provider is DeepSeek, otherwise
    the free backends (DuckDuckGo primary, Brave fallback).

    Free search engines rate-limit bot IPs, so results are best-effort: a failed
    search degrades to a clear message (the model can fall back to bash+curl).
    Repeated queries are served from a small in-process cache to cut load."""
    query = (query or "").strip()
    if not query:
        return "[web_search: empty query]"
    if query in _SEARCH_CACHE:
        return _SEARCH_CACHE[query]
    # DeepSeek chat provider -> use DeepSeek's native search API first (ranked,
    # authoritative, not bot-blocked); fall through to the free scrapers on any
    # failure (missing key, non-200, network error, empty results).
    if os.environ.get("MNEME_PROVIDER", "") == "deepseek":
        try:
            out = _deepseek_search(query)
            if out:
                _SEARCH_CACHE[query] = out
                return out
        except Exception:
            pass
    for backend in (_ddg_search, _brave_search):
        try:
            out = backend(query)
            if out:
                _SEARCH_CACHE[query] = out
                return out
        except Exception:
            continue
    return "[web_search: no results (all backends rate-limited/blocked)]"


def _exec_read_file(path, start=None, end=None):
    """Read a file (optionally a line range), capped at 12000 chars, scoped to
    the browser root (the user's view). Every line is prefixed with its 1-based
    line number so the model can reference exact locations for a later edit."""
    try:
        path = os.path.expanduser(path or "")
        full = os.path.realpath(path)
        if not _within(full, BROWSER_ROOT):
            return f"[read_file blocked: {path} is outside the browser scope ({BROWSER_ROOT})]"
        with open(full, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
        total = len(lines)
        s = max(1, int(start) if start else 1)
        e = min(total, int(end) if end else total)
        if s > e:
            return f"[read_file: empty range (start {s} > end {e} of {total})]"
        body = "".join(f"{i:5d} | {lines[i - 1]}" for i in range(s, e + 1))
        if not body.strip():
            return f"[read_file: empty range (lines {s}-{e} of {total})]"
        header = f"[{full} | lines {s}-{e} of {total}]\n"
        text = header + body
        if len(text) > 12000:
            text = (text[:8000]
                    + f"\n\n[... truncated: {len(text)} chars in lines {s}-{e} of {total}. Read a narrower range for the middle.]\n\n"
                    + text[-4000:])
        return text
    except FileNotFoundError:
        return f"[read_file: no such file: {path}]"
    except Exception as e:
        return f"[read_file error: {type(e).__name__}: {e}]"


def _exec_python(code):
    """Run a Python 3 snippet in the active workdir and return stdout/stderr."""
    import sys as _sys
    wd = _active_workdir()
    os.makedirs(wd, exist_ok=True)
    env = os.environ.copy()
    try:
        r = subprocess.run(
            [_sys.executable, "-c", str(code)],
            cwd=wd,
            env=env,
            capture_output=True,
            text=True,
            timeout=BASH_TIMEOUT,
        )
        out = (r.stdout or "").rstrip()
        err = (r.stderr or "").rstrip()
        if r.returncode != 0:
            body = "\n".join(x for x in (out, err) if x) or "(no output)"
            return f"[exit {r.returncode}]\n{body}"[:20000]
        if out and err:
            return f"{out}\n[stderr]\n{err}"[:20000]
        return (out or err or "(no output)")[:20000]
    except subprocess.TimeoutExpired:
        return f"[python timed out after {BASH_TIMEOUT}s]"
    except Exception as e:
        return f"[python error: {type(e).__name__}: {e}]"


def _exec_fetch_url(url, render_js=False):
    """Fetch a URL and return clean text (HTML/CSS/JS stripped).

    Returns the FULL page text (generous cap for pathological pages). The proxy
    stages the full text into memory as page:<domain> chunks and forwards only a
    bounded head+tail window to the model, so the model isn't flooded but the
    entire page is retrievable via search_memory.

    With render_js=True the page is rendered in a headless Chromium first, so
    JavaScript-only pages (React/Streamlit apps, leaderboards) yield their real
    content instead of an empty shell.
    """
    url = (url or "").strip()
    if not url.lower().startswith(("http://", "https://")):
        return f"[fetch_url: invalid URL: {url}]"
    if render_js:
        return _exec_fetch_url_rendered(url)
    try:
        r = requests.get(url, timeout=20, headers={
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml",
        })
        r.raise_for_status()
        html = r.text or ""
        # Drop script/style blocks first, then strip remaining tags, then unescape.
        html = _re.sub(r"<(script|style|noscript)[^>]*>.*?</\1>", " ", html, flags=_re.IGNORECASE | _re.DOTALL)
        text = _re.sub(r"<[^>]+>", " ", html)
        text = _unescape(text)
        text = _re.sub(r"[ \t\r\f\v]+", " ", text)
        text = _re.sub(r"\n\s*\n+", "\n", text).strip()
        if text and len(text) >= 120:
            return text[:300000]
        # Auto-fallback for empty / JS-shell pages (configurable via tools.fetch_url_auto_fallback)
        if os.environ.get("MNEME_FETCH_URL_AUTO_FALLBACK", "1") != "0":
            rendered = _exec_fetch_url_rendered(url)
            if rendered and not rendered.startswith("[fetch_url") and len(rendered) > len(text):
                return rendered
            ab = _exec_fetch_url_agent_browser(url)
            if ab and not ab.startswith("[fetch_url") and len(ab) > len(text):
                return ab
        return text[:300000] if text else "[fetch_url: empty page]"
    except Exception as e:
        return f"[fetch_url error: {type(e).__name__}: {e}]"


def _exec_fetch_url_agent_browser(url):
    """Fallback renderer using `agent-browser` CLI if installed on PATH."""
    import shutil as _shutil
    if not _shutil.which("agent-browser"):
        return "[fetch_url: agent-browser not installed]"
    try:
        subprocess.run(["agent-browser", "open", url], capture_output=True, text=True, timeout=25)
        r = subprocess.run(
            ["agent-browser", "eval", "document.body ? document.body.innerText : ''"],
            capture_output=True, text=True, timeout=15,
        )
        subprocess.run(["agent-browser", "close"], capture_output=True, text=True, timeout=10)
        text = (r.stdout or "").strip()
        if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
            try:
                text = json.loads(text)
            except Exception:
                pass
        text = _re.sub(r"[ \t\r\f\v]+", " ", text)
        text = _re.sub(r"\n\s*\n+", "\n", text).strip()
        return text[:300000] if text else "[fetch_url: agent-browser page is empty]"
    except Exception as e:
        return f"[fetch_url agent-browser error: {type(e).__name__}: {e}]"


def _exec_fetch_url_rendered(url):
    """Render a URL in headless Chromium (playwright) and return its visible text."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return "[fetch_url: render_js needs playwright — `pip install playwright && playwright install chromium`]"
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                page = browser.new_page()
                page.goto(url, timeout=30000, wait_until="domcontentloaded")
                try:
                    page.wait_for_load_state("networkidle", timeout=12000)
                except Exception:
                    pass  # best-effort: some pages never go idle
                page.wait_for_timeout(1000)
                text = page.inner_text("body")
            finally:
                browser.close()
        text = _re.sub(r"[ \t\r\f\v]+", " ", text)
        text = _re.sub(r"\n\s*\n+", "\n", text).strip()
        return text[:300000] if text else "[fetch_url: rendered page is empty]"
    except Exception as e:
        return f"[fetch_url render error: {type(e).__name__}: {e}]"


def _exec_read_image(ref):
    """Read a stored image and return it as a data URL (so a vision model can see
    it again). `ref` is a hash or a path. Returns a data URL string, or an error."""
    ref = (ref or "").strip()
    if not ref:
        return "[read_image: no image reference]"
    img_dir = os.path.join(
        os.environ.get("MNEME_CHUNK_DIR") or os.path.expanduser("~/mneme/chunks"), "images")
    candidate = None
    if ref.startswith("/"):
        candidate = os.path.expanduser(ref)
    elif "/" in ref:
        candidate = os.path.expanduser(ref)
    else:
        # bare hash — find images/<hash>.*
        if os.path.isdir(img_dir):
            for fn in sorted(os.listdir(img_dir)):
                if fn.startswith(ref + "."):
                    candidate = os.path.join(img_dir, fn)
                    break
    if not candidate or not os.path.isfile(candidate):
        return f"[read_image: image not found: {ref}]"
    try:
        with open(candidate, "rb") as f:
            data = f.read()
    except Exception as e:
        return f"[read_image error: {type(e).__name__}: {e}]"
    mime = _sniff_mime(data) or "image/png"
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


def _format_run_detail(d):
    """Render a ledger.run_detail() dict into a bounded, readable text block."""
    r = d.get("run") or {}
    u = r.get("usage") or {}
    plan = r.get("plan") or {}
    out = [f"RUN {r.get('run_id')}"]
    out.append(f"  goal: {(r.get('goal') or '')[:200]}")
    out.append(f"  status: {r.get('status')}  attempt={r.get('attempt')}"
               f"  plan_source={(plan.get('source') if isinstance(plan, dict) else None)}")
    if r.get("error"):
        out.append(f"  error: {str(r.get('error'))[:300]}")
    out.append(f"  usage: model_calls={u.get('model_calls', 0)} tool_calls={u.get('tool_calls', 0)}"
               f" steps={u.get('steps', 0)} replans={u.get('replans', 0)}"
               f" failures={u.get('failures', 0)} runtime={u.get('runtime_s', 0)}s")
    out.append(f"  created: {(r.get('created_at') or '')[:19]}  updated: {(r.get('updated_at') or '')[:19]}")
    if isinstance(plan, dict) and plan.get("tasks"):
        out.append(f"  plan v{plan.get('version', 0)}: " + "; ".join(str(t) for t in plan["tasks"][:8]))
    tasks = d.get("tasks") or []
    if tasks:
        out.append(f"TASKS ({len(tasks)}):")
        for t in tasks:
            err = f" — {str(t.get('error') or '')[:140]}" if t.get("error") else ""
            out.append(f"  [{t.get('seq')}] {t.get('status')} att={t.get('attempts')} {(t.get('title') or '')[:70]}{err}")
    steps = d.get("steps") or []
    if steps:
        out.append(f"STEPS ({len(steps)}):")
        for s in steps:
            err = f" — {str(s.get('error') or '')[:140]}" if s.get("error") else ""
            out.append(f"  [{s.get('seq')}] {s.get('kind')} {s.get('status')}{err}")
    tcs = d.get("tool_calls") or []
    if tcs:
        out.append(f"TOOL CALLS ({len(tcs)}):")
        for c in tcs[-15:]:
            argstr = json.dumps(c.get("args") or {}, default=str)[:100]
            out.append(f"  {c.get('tool')} [{c.get('status') or 'ok'}] {argstr}")
    arts = d.get("artifacts") or []
    if arts:
        out.append(f"ARTIFACTS ({len(arts)}):")
        for a in arts:
            out.append(f"  {a.get('path')} ({a.get('size', 0)}B)")
    cps = d.get("checkpoints") or []
    if cps:
        out.append(f"CHECKPOINTS ({len(cps)}):")
        for c in cps:
            out.append(f"  [{c.get('seq')}] {str(c.get('reason') or '')[:60]} {(c.get('created_at') or '')[:19]}")
    if d.get("events"):
        evs = d["events"]
        out.append(f"EVENTS ({len(evs)}):")
        for e in evs[-20:]:
            out.append(f"  {(e.get('created_at') or '')[11:19]} {e.get('type')} "
                       f"{json.dumps(e.get('data') or {}, default=str)[:90]}")
    return "\n".join(out)


def _exec_search_skills(args):
    """Search the skill library for relevant procedures; return full bodies."""
    q = (args or {}).get("query") or ""
    include_inactive = bool((args or {}).get("include_inactive"))
    try:
        k = int((args or {}).get("top_k") or 5)
    except (TypeError, ValueError):
        k = 5
    if skills is None:
        return "Skill library is not available (harness disabled or not initialized)."
    if not q.strip():
        all_skills = skills.list(include_inactive=include_inactive)
        if not all_skills:
            return "No skills are loaded."
        return "\n".join(
            f"[{s['name']}] {s['description']}" + ("" if s.get("active", 1) else "  (INACTIVE/soft-deleted)")
            for s in all_skills)
    try:
        picked = skills.select(q, k=k, include_inactive=include_inactive)
    except Exception as e:
        return f"[search_skills error: {type(e).__name__}: {e}]"
    if not picked:
        return f"No skills matched '{q}'."
    parts = []
    for s in picked:
        body = (s.get("body") or "").strip()
        flag = "" if s.get("active", 1) else "  (INACTIVE/soft-deleted)"
        parts.append(f"=== {s['name']} ==={flag}\n{s['description']}\n\n{body}")
    return "\n\n".join(parts)


def _exec_restore_skill(args):
    if skills is None:
        return "Skill library is not available (harness disabled or not initialized)."
    name = ((args or {}).get("name") or "").strip().lower()
    if skills.get(name) is None:
        return f"No skill named '{name}' (not even soft-deleted). Use search_skills with include_inactive=true to list soft-deleted skills."
    if skills.get(name).get("active", 1):
        return f"Skill '{name}' is already active — nothing to restore."
    skills.set_active(name, True)
    return f"Restored skill '{name}' — it is injected and listed again."


def _exec_create_skill(args):
    if skills is None:
        return "Skill library is not available (harness disabled or not initialized)."
    args = args or {}
    name = (args.get("name") or "").strip().lower()
    desc = (args.get("description") or "").strip()
    body = (args.get("body") or "").strip()
    fields = {k: args[k] for k in ("tools", "requires", "strategies", "verify", "failure_modes", "tags")
              if args.get(k) is not None}
    raw = (args.get("raw_md") or "").strip()
    if raw:
        try:
            from mneme.harness.skills import parse_skill_md
            meta = parse_skill_md(raw) or {}
        except Exception:
            meta = {}
        name = str(meta.get("name") or name or "").strip().lower()
        desc = str(meta.get("description") or desc or "")
        body = str(meta.get("body") or body or "")
        for k in ("tools", "requires", "strategies", "verify", "failure_modes", "tags"):
            if meta.get(k) is not None and k not in fields:
                fields[k] = meta[k]
    if not name or not desc:
        return ("create_skill needs a name and a description, or a raw_md with both "
                "(e.g. '---\\nname: x\\ndescription: y\\n---\\n...').")
    try:
        sk = skills.upsert(name, desc, body, actor="model", reason="created by model", source="model", **fields)
        return f"Created skill '{sk['name']}' v{sk['version']}."
    except Exception as e:
        return f"[create_skill error: {type(e).__name__}: {e}]"


def _exec_edit_skill(args):
    if skills is None:
        return "Skill library is not available (harness disabled or not initialized)."
    args = args or {}
    name = (args.get("name") or "").strip().lower()
    cur = skills.get(name)
    if cur is None:
        return f"No skill named '{name}'. Use search_skills with no query to list existing skills."
    desc = (args.get("description") or cur.get("description") or "")
    body = (args.get("body") or cur.get("body") or "")
    fields = {k: (args[k] if args.get(k) is not None else (cur.get(k) or []))
              for k in ("tools", "requires", "strategies", "verify", "failure_modes", "tags")}
    try:
        sk = skills.upsert(name, desc.strip(), body.strip(), actor="model", reason="edited by model",
                           source=cur.get("source") or "model", **fields)
        return f"Edited skill '{sk['name']}' -> v{sk['version']}."
    except Exception as e:
        return f"[edit_skill error: {type(e).__name__}: {e}]"


def _exec_delete_skill(args):
    if skills is None:
        return "Skill library is not available (harness disabled or not initialized)."
    name = ((args or {}).get("name") or "").strip().lower()
    if skills.get(name) is None:
        return f"No skill named '{name}'."
    skills.delete(name)
    return f"Deleted (deactivated) skill '{name}' — it will no longer be injected or listed as active."


def _exec_export_skill(args):
    if skills is None:
        return "Skill library is not available (harness disabled or not initialized)."
    name = ((args or {}).get("name") or "").strip().lower()
    md = skills.export(name)
    if md is None:
        return f"No skill named '{name}'."
    return md


def _exec_inspect_run(args):
    """Inspect the harness run ledger (read-only). No run_id -> list recent runs."""
    if ledger is None:
        return "Harness is disabled or not initialized — there is no run ledger to inspect."
    args = args or {}
    run_id = str(args.get("run_id") or "").strip()
    include_events = bool(args.get("include_events"))
    try:
        if not run_id:
            runs = ledger.list_runs(limit=20)
            if not runs:
                return "No runs yet."
            lines = ["Recent runs (newest first):"]
            for r in runs:
                u = r.get("usage") or {}
                lines.append(f"  [{r.get('run_id')}] {r.get('status')} · calls={u.get('model_calls', 0)}"
                             f" failures={u.get('failures', 0)} · {(r.get('created_at') or '')[:19]}"
                             f" · {(r.get('goal') or '')[:80]}")
            return "\n".join(lines)
        d = ledger.run_detail(run_id, include_events=include_events)
        if d is None:
            return f"No such run: {run_id}"
        return _format_run_detail(d)
    except Exception as e:
        return f"[inspect_run error: {type(e).__name__}: {e}]"


def _exec_save_tool(args):
    """Agent-facing wrapper around save_tool(): register a built script."""
    args = args or {}
    name = (args.get("name") or "").strip()
    problem_type = (args.get("problem_type") or "").strip()
    description = (args.get("description") or "").strip()
    script_path = (args.get("script_path") or "").strip()
    if not name:
        return "[save_tool error: 'name' is required]"
    if not _re.fullmatch(r"[a-z0-9_]{1,64}", name):
        return f"[save_tool error: invalid name '{name}' — use snake_case, a-z/0-9/_ only]"
    if not problem_type:
        return "[save_tool error: 'problem_type' is required]"
    if not description:
        return "[save_tool error: 'description' is required]"
    if not script_path:
        return "[save_tool error: 'script_path' is required — write your script first (write/bash), then pass its path]"
    # Resolve relative paths against TOOLS_DIR (same root the write/bash tools use).
    if not os.path.isabs(script_path):
        script_path = os.path.join(TOOLS_DIR, script_path)
    if not os.path.isfile(script_path):
        return f"[save_tool error: no script at {script_path} — write it first, then save]"
    tool_id = save_tool(problem_type, name, description, script_path)
    if tool_id is None:
        return "[save_tool error: registry unavailable (db not connected)]"
    return f"Saved tool '{name}' (id={tool_id}) for problem_type '{problem_type}'. It is now discoverable via list_tools and readable via read_tool."


def _exec_start_run(args):
    """Start a harness run in the background; return its id immediately."""
    if engine is None:
        return ("Harness is disabled or not initialized — there is no engine to "
                "start a run.")
    args = args or {}
    goal = str(args.get("goal") or "").strip()
    if not goal:
        return "start_run requires a non-empty goal."
    mode = str(args.get("mode") or "default").strip().lower()
    if mode == "research":
        from mneme.instructions import _load_instruction as _load_instr
        goal = _load_instr("harness_research_goal", vars={"goal": goal}) or goal
    free_form = bool(args.get("free_form"))
    try:
        run = engine.create(goal, free_form=free_form, start=True,
                            created_by="model:start_run")
        rid = run.get("run_id")
        status = run.get("status")
        return (f"Run started in the background: {rid} [{status}]. "
                f"The harness is planning and executing it on its own thread. "
                f"Check progress with inspect_run(run_id=\"{rid}\").")
    except Exception as e:
        return f"[start_run error: {type(e).__name__}: {e}]"


def _exec_schedule_job(args):
    """Schedule a job (one-shot or recurring) via the harness scheduler."""
    if engine is None or not getattr(engine, "jobs", None):
        return ("Harness scheduler is disabled or not initialized — cannot schedule a job.")
    args = args or {}
    name = str(args.get("name") or "").strip()
    goal = str(args.get("goal") or "").strip()
    schedule = str(args.get("schedule") or "").strip()
    if not goal:
        return "schedule_job requires a non-empty goal."
    if not schedule:
        return "schedule_job requires a schedule (e.g. '30m', 'every 2h', or an ISO timestamp)."
    from mneme.harness.jobs import parse_schedule
    try:
        parsed = parse_schedule(schedule)
    except Exception as e:
        return f"[schedule_job error: {type(e).__name__}: {e}]"
    max_runs = parsed.get("max_runs")
    if args.get("repeat") is not None:
        try:
            max_runs = int(args.get("repeat"))
        except (TypeError, ValueError):
            return "schedule_job: repeat must be an integer."
        if max_runs < 1:
            return "schedule_job: repeat must be >= 1."
    try:
        job = engine.jobs.create(name, goal, parsed["interval_s"],
                                 start_in_s=parsed["start_in_s"], max_runs=max_runs,
                                 created_by="model:schedule_job")
        return (f"Job scheduled: {job['job_id']} [{job['name'] or goal[:40]}]. "
                f"Next run ~{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(job['next_run_at']))}. "
                f"Each fire starts a harness run — check it with inspect_run(run_id=...).")
    except Exception as e:
        return f"[schedule_job error: {type(e).__name__}: {e}]"


def _exec_delete_runs(args):
    """Delete harness runs by id or filter. Destructive — resolves the filter to
    run ids, then permanently deletes them (and optionally their workspaces)."""
    if engine is None or not getattr(engine, "ledger", None):
        return "Harness is disabled or not initialized — cannot delete runs."
    args = args or {}
    run_ids = [str(x) for x in (args.get("run_ids") or []) if str(x).strip()]
    include_ws = bool(args.get("include_workspace"))
    dry_run = bool(args.get("dry_run"))
    if not run_ids:
        q = (args.get("goal_query") or "").strip() or None
        model = (args.get("model") or "").strip() or None
        status = (args.get("status") or "").strip() or None
        before = None
        if args.get("older_than_days"):
            try:
                from datetime import datetime, timedelta, timezone
                before = (datetime.now(timezone.utc) - timedelta(days=float(args.get("older_than_days")))).isoformat()
            except (TypeError, ValueError):
                return "older_than_days must be a number."
        if not (q or model or status or before):
            return ("delete_runs needs either run_ids or a filter (status / goal_query / "
                    "model / older_than_days) — refusing to delete ALL runs without a condition.")
        status_list = [x.strip() for x in status.split(",") if x.strip()] if status else None
        runs = engine.ledger.list_runs(status=status_list, limit=100000, q=q, model=model, before=before)
        run_ids = [r["run_id"] for r in runs]
    if not run_ids:
        return "No runs matched — nothing deleted."
    if dry_run:
        preview = ", ".join(run_ids[:10]) + (" ..." if len(run_ids) > 10 else "")
        return f"Would delete {len(run_ids)} run(s): {preview}"
    n = engine.ledger.delete_runs(run_ids)
    ws_deleted = 0
    if include_ws:
        for rid in run_ids:
            ws = engine.workspace(rid)
            if ws is not None and os.path.isdir(ws.path):
                shutil.rmtree(ws.path, ignore_errors=True)
                ws_deleted += 1
    return f"Deleted {n} run(s)" + (f" and {ws_deleted} workspace(s)" if include_ws else "") + "."


def _exec_delete_proxy(args):
    """Delete a proxy instance by port: kill its process + remove its folder."""
    port = (args or {}).get("port")
    if port is None:
        return "delete_proxy needs a port (the proxy instance's HTTP port)."
    try:
        port = int(port)
    except (TypeError, ValueError):
        return f"invalid port {port!r} — expected an integer."
    if delete_proxy is None:
        return "Proxy deletion is unavailable here (delete_proxy hook not bound)."
    return delete_proxy(port)


def _exec_resume_run(args):
    """Resume a paused harness run by id."""
    if engine is None:
        return "Harness is disabled or not initialized — there is no engine to resume a run."
    args = args or {}
    run_id = str(args.get("run_id") or "").strip()
    if not run_id:
        return "resume_run requires a run_id."
    try:
        engine.resume(run_id, actor="model:resume_run")
        return f"Resume requested for {run_id}."
    except Exception as e:
        return f"[resume_run error: {type(e).__name__}: {e}]"


def _exec_replan_run(args):
    """Ask the harness to replan the remaining work for a run."""
    if engine is None:
        return "Harness is disabled or not initialized — there is no engine to replan a run."
    args = args or {}
    run_id = str(args.get("run_id") or "").strip()
    reason = str(args.get("reason") or "").strip()
    if not run_id:
        return "replan_run requires a run_id."
    try:
        engine.request_replan(run_id, reason or "requested by model", actor="model:replan_run")
        return f"Replan requested for {run_id}."
    except Exception as e:
        return f"[replan_run error: {type(e).__name__}: {e}]"


def _exec_note_run(args):
    """Inject a steering note into a run's next task step."""
    if engine is None:
        return "Harness is disabled or not initialized — there is no engine to note a run."
    args = args or {}
    run_id = str(args.get("run_id") or "").strip()
    text = str(args.get("text") or "").strip()
    if not run_id:
        return "note_run requires a run_id."
    if not text:
        return "note_run requires text."
    try:
        engine.add_note(run_id, text, actor="model:note_run")
        return f"Note queued for {run_id} — injected into the next task step."
    except Exception as e:
        return f"[note_run error: {type(e).__name__}: {e}]"


def _exec_pause_run(args):
    """Pause a running harness run by id."""
    if engine is None:
        return "Harness is disabled or not initialized — there is no engine to pause a run."
    args = args or {}
    run_id = str(args.get("run_id") or "").strip()
    if not run_id:
        return "pause_run requires a run_id."
    try:
        engine.pause(run_id, actor="model:pause_run")
        return f"Pause requested for {run_id}."
    except Exception as e:
        return f"[pause_run error: {type(e).__name__}: {e}]"


def _exec_cancel_run(args):
    """Cancel a harness run by id (terminal)."""
    if engine is None:
        return "Harness is disabled or not initialized — there is no engine to cancel a run."
    args = args or {}
    run_id = str(args.get("run_id") or "").strip()
    if not run_id:
        return "cancel_run requires a run_id."
    try:
        engine.cancel(run_id, actor="model:cancel_run")
        return f"Cancel requested for {run_id}."
    except Exception as e:
        return f"[cancel_run error: {type(e).__name__}: {e}]"


def _exec_retry_run(args):
    """Retry a failed/cancelled harness run by id."""
    if engine is None:
        return "Harness is disabled or not initialized — there is no engine to retry a run."
    args = args or {}
    run_id = str(args.get("run_id") or "").strip()
    if not run_id:
        return "retry_run requires a run_id."
    try:
        engine.retry(run_id, actor="model:retry_run")
        return f"Retry requested for {run_id}."
    except Exception as e:
        return f"[retry_run error: {type(e).__name__}: {e}]"


_health_provider = None


def _exec_health(args=None):
    """Report the proxy's memory + embedder health. Read-only."""
    if _health_provider is None:
        return "Mneme health unavailable (not bound)."
    try:
        h = _health_provider()
    except Exception as e:
        return f"Mneme health check failed: {type(e).__name__}: {e}"
    c = h.get("chunks", {}) or {}
    total = c.get("total", 0)
    embedded = c.get("embedded", 0)
    pending = c.get("pending", 0)
    pct = c.get("pct_unembedded", 0)
    lines = ["Mneme memory health:"]
    lines.append(f"- chunks: total={total} embedded={embedded} pending={pending} ({pct}% unembedded)")
    for kind, label in (("embed", "embedder"), ("chat", "chat model"), ("label", "labeler")):
        st = h.get(kind, {}) or {}
        model = st.get("model", "")
        ok = st.get("ok")
        err = st.get("error", "")
        if ok is True:
            lines.append(f"- {label}: OK ({model})")
        elif ok is False:
            lines.append(f"- {label}: FAILING ({model}) — {err}")
        else:
            lines.append(f"- {label}: unknown ({model}) — no call yet")
    if pending:
        lines.append(f"- status: DEGRADED — {pending} chunks pending re-embed (invisible to semantic search; keyword search still works)")
    else:
        lines.append("- status: HEALTHY")
    return "\n".join(lines)


def set_health_provider(fn):
    """Install the proxy's health-snapshot callable (returns the memory/backend
    health dict used by the mneme_health tool)."""
    global _health_provider
    _health_provider = fn


def execute_readonly_tool(name, args):
    """Dispatch a read-only registry tool (list_tools/read_tool/read_image/read_file/fetch_url) or web_search."""
    if name == "mneme_health":
        return _exec_health(args)
    if name == "list_config_keys":
        return _config_tool.list_config_keys((args or {}).get("section"), (args or {}).get("query"))
    if name == "describe_setting":
        return _config_tool.describe_setting((args or {}).get("key", ""))
    if name == "describe_memory_format":
        return _config_tool.describe_memory_format()
    if name == "list_tools":
        return _exec_list_tools((args or {}).get("query") or None, (args or {}).get("problem_type") or None)
    if name == "read_tool":
        return _exec_read_tool((args or {}).get("name", ""))
    if name == "read_image":
        return _exec_read_image((args or {}).get("ref", ""))
    if name == "read_file":
        return _exec_read_file((args or {}).get("path", ""), (args or {}).get("start"), (args or {}).get("end"))
    if name == "fetch_url":
        return _exec_fetch_url((args or {}).get("url", ""), bool((args or {}).get("render_js")))
    if name == "web_search":
        return _exec_web_search((args or {}).get("query", ""))
    if name == "flag_bad_memory":
        return _exec_retract_memory(args)
    if name == "clear_bad_memory_flag":
        return _exec_restore_memory(args)
    if name == "remove_memory":
        return _exec_remove_memory(args)
    if name == "search_skills":
        return _exec_search_skills(args)
    if name == "create_skill":
        return _exec_create_skill(args)
    if name == "edit_skill":
        return _exec_edit_skill(args)
    if name == "delete_skill":
        return _exec_delete_skill(args)
    if name == "export_skill":
        return _exec_export_skill(args)
    if name == "restore_skill":
        return _exec_restore_skill(args)
    if name == "inspect_run":
        return _exec_inspect_run(args)
    if name == "save_tool":
        return _exec_save_tool(args)
    return f"[unknown registry tool: {name}]"


def _tool_vector(name, description):
    """Embedding of a tool's identity (name + description), or None."""
    if embed is None or db is None:
        return None
    key = f"{name} {description}"
    row = db.execute("SELECT embedding FROM tools WHERE name=?", (name,)).fetchone()
    if row and row[0]:
        try:
            return np.frombuffer(row[0], dtype=np.float32)
        except Exception:
            return None
    return None


def save_tool(problem_type, name, description, script_path, db_=None, embed_=None):
    """Persist a built tool into the registry (canonical dir + source + embedding).

    Reads the script at `script_path` when reachable (native write, or same-host
    harness) and stores it as the authoritative ``script_source``; materializes a
    copy into the canonical tools dir. Returns the tool_id or None.

    `db_`/`embed_` override the module-level bindings (used by tests).
    """
    _db = db_ if db_ is not None else db
    _embed = embed_ if embed_ is not None else embed
    if _db is None:
        return None
    try:
        os.makedirs(TOOLS_DIR, exist_ok=True)
        source = ""
        canonical = script_path or ""
        try:
            with open(script_path, "r", encoding="utf-8") as f:
                source = f.read()
            # Materialize a canonical copy so native bash can always re-run it.
            canonical = os.path.join(TOOLS_DIR, name)
            with open(canonical, "w", encoding="utf-8") as f:
                f.write(source)
        except Exception:
            # Cross-host / unreachable path: keep the recorded path, no source.
            canonical = script_path or ""

        vec = None
        if _embed is not None:
            try:
                vec = _embed(f"{name} {description}")
            except Exception:
                vec = None
        emb_blob = vec.astype(np.float32).tobytes() if vec is not None else None

        now = _now()
        existing = _db.execute("SELECT tool_id FROM tools WHERE name=?", (name,)).fetchone()
        if existing:
            _db.execute(
                "UPDATE tools SET problem_type=?, description=?, script_path=?, script_source=?, "
                "embedding=?, last_used_at=? WHERE name=?",
                (problem_type, description, canonical, source, emb_blob, now, name),
            )
            tool_id = existing[0]
        else:
            tool_id = f"tool_{int(__import__('time').time() * 1000)}_{os.urandom(3).hex()}"
            _db.execute(
                "INSERT INTO tools (tool_id, problem_type, name, description, script_path, script_source, "
                "tested_at, success_count, retired, embedding, last_used_at) VALUES (?,?,?,?,?,?,?,1,0,?,?)",
                (tool_id, problem_type, name, description, canonical, source, now, emb_blob, now),
            )
        _db.commit()
        print(f"  [TOOL-SAVED] {name} -> {canonical} (for '{problem_type}')", flush=True)
        return tool_id
    except Exception as e:
        print(f"  [TOOL-SAVED][ERR] {e}", flush=True)
        return None


def _now():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()


# ─── Retrieval-gated injection ──────────────────────────────────────────

def _retrieve_relevant_tools(query):
    """Top tools whose embedding is close enough to `query`. List of tuples."""
    if db is None or not query or not str(query).strip():
        return []
    # Check SQLite before calling embed(): when no custom tools exist (the common
    # case), skip the embedding call completely.
    rows = db.execute(
        "SELECT name, description, problem_type, script_path, embedding FROM tools WHERE retired=0 AND embedding IS NOT NULL"
    ).fetchall()
    if not rows or embed is None:
        return []
    qv = embed(query)
    if qv is None:
        return []
    scored = []
    for name, desc, ptype, path, emb in rows:
        if not emb:
            continue
        try:
            v = np.frombuffer(emb, dtype=np.float32)
        except Exception:
            continue
        if v.shape[0] == 0:
            continue
        sim = float(np.dot(qv, v) / (np.linalg.norm(v) + 1e-8))  # qv already normalized
        if sim >= TOOL_INJECT_MIN_SIM:
            scored.append((sim, name, desc, ptype, path))
    scored.sort(key=lambda x: -x[0])
    return scored[:TOOL_INJECT_MAX]


def inject_relevant_tools(query):
    """Injection text for relevant built tools ('' if none above threshold)."""
    tools = _retrieve_relevant_tools(query)
    if not tools:
        return ""
    lines = ["\n[Built tools you can reuse]"]
    budget = TOOL_INJECT_TOKENS
    for sim, name, desc, ptype, path in tools:
        line = f"- {name} ({ptype}): {desc} — bash {path}"
        # rough token cost (~1.3 tok/word); stop before blowing the budget
        if int(len(line.split()) * 1.3) > budget:
            break
        lines.append(line)
        budget -= int(len(line.split()) * 1.3)
    return "\n".join(lines)


# ─── Tool catalog & registry CRUD (used by the Skills & Tools UI + /tools API) ──

_BUILTIN_TOOL_META = {
    # name -> (category, flag_name_or_None, gate_note)
    "search_memory":         ("memory",   "search_memory",   None),
    "read_chunk":            ("memory",   "read_chunk",      None),
    "list_chunks":           ("memory",   "list_chunks",     None),
    "mneme_health":          ("memory",   "mneme_health",    None),
    "flag_bad_memory":       ("curation", None,              "Controlled by curation.allow_model_propose / allow_model_retract"),
    "clear_bad_memory_flag": ("curation", None,              "Controlled by curation.allow_model_propose / allow_model_retract"),
    "remove_memory":         ("curation", None,              "Controlled by curation.allow_model_remove"),
    "read_file":             ("files",    "read_file",       None),
    "read_image":            ("files",    "read_image",      None),
    "bash":                  ("files",    "bash",            None),
    "python":                ("files",    "python",          None),
    "write":                 ("files",    "write",           None),
    "edit_file":             ("files",    "edit_file",       None),
    "get_time":              ("files",    "get_time",        None),
    "web_search":            ("web",      "web_search",      None),
    "fetch_url":             ("web",      "fetch_url",       None),
    "list_config_keys":      ("config",   "list_config_keys", None),
    "describe_setting":      ("config",   "describe_setting", None),
    "describe_memory_format":("config",   "describe_memory_format", None),
    "inspect_run":           ("harness",  "inspect_run",     None),
    "start_run":             ("harness",  "start_run",       None),
    "resume_run":            ("harness",  "start_run",       "Grouped under tools.start_run"),
    "replan_run":            ("harness",  "start_run",       "Grouped under tools.start_run"),
    "note_run":              ("harness",  "start_run",       "Grouped under tools.start_run"),
    "pause_run":             ("harness",  "start_run",       "Grouped under tools.start_run"),
    "cancel_run":            ("harness",  "start_run",       "Grouped under tools.start_run"),
    "retry_run":             ("harness",  "start_run",       "Grouped under tools.start_run"),
    "schedule_job":          ("harness",  "schedule_job",    None),
    "delete_runs":           ("harness",  "delete_runs",     None),
    "search_skills":         ("skills",   "search_skills",   None),
    "create_skill":          ("skills",   "create_skill",    None),
    "edit_skill":            ("skills",   "edit_skill",      None),
    "delete_skill":          ("skills",   "delete_skill",    None),
    "export_skill":          ("skills",   "export_skill",    None),
    "restore_skill":         ("skills",   "restore_skill",   None),
    "list_tools":            ("registry", "list_tools",      None),
    "read_tool":             ("registry", "read_tool",       None),
    "save_tool":             ("registry", "save_tool",       None),
    "delete_proxy":          ("proxy",    "delete_proxy",    None),
    "swap_model":            ("proxy",    "swap_model",      "Opt-in (default off)"),
    "swap_slot":             ("proxy",    "swap_slot",       "Opt-in (default off)"),
}

_ALL_BUILTIN_DEFS = (
    list(READONLY_SERVER_TOOLS)
    + [
        NATIVE_BASH_TOOL, PYTHON_TOOL, NATIVE_WRITE_TOOL, EDIT_FILE_TOOL, GET_TIME_TOOL,
        START_RUN_TOOL, RESUME_RUN_TOOL, REPLAN_RUN_TOOL, NOTE_RUN_TOOL,
        PAUSE_RUN_TOOL, CANCEL_RUN_TOOL, RETRY_RUN_TOOL,
        SCHEDULE_JOB_TOOL, DELETE_RUNS_TOOL, DELETE_PROXY_TOOL,
        SWAP_MODEL_TOOL, SWAP_SLOT_TOOL,
        SAVE_TOOL_TOOL,
        RETRACT_MEMORY_TOOL, RESTORE_MEMORY_TOOL, REMOVE_MEMORY_TOOL,
    ]
    + list(SKILL_WRITE_TOOLS)
)

_SESSION_SCRIPT_EXTS = {".py", ".sh", ".bash", ".js", ".mjs", ".cjs", ".ts", ".rb", ".pl", ".awk"}


def builtin_tool_catalog():
    """All built-in proxy tools with current live enabled state and schema."""
    active_names = {_tool_name(t) for t in assemble_tools([])}
    readonly_names = {_tool_name(t) for t in READONLY_SERVER_TOOLS}
    yolo = os.environ.get("MNEME_YOLO", "0") == "1"
    seen = set()
    out = []
    for t in _ALL_BUILTIN_DEFS:
        fn = t.get("function") or {}
        name = fn.get("name", "")
        if not name or name in seen:
            continue
        seen.add(name)
        cat, flag_name, gate_note = _BUILTIN_TOOL_META.get(name, ("other", name, None))
        is_readonly = name in readonly_names
        yolo_locked = bool(yolo and is_readonly)
        toggleable = bool(flag_name) and not yolo_locked
        out.append({
            "name": name,
            "source": "builtin",
            "category": cat,
            "description": fn.get("description") or "",
            "parameters": fn.get("parameters") or {},
            "active": name in active_names,
            "toggleable": toggleable,
            "flag_name": flag_name,
            "config_key": f"tools.{flag_name}" if flag_name else "",
            "env_var": f"MNEME_TOOL_{flag_name.upper()}" if flag_name else "",
            "gate_note": ("Forced on while runtime.yolo is enabled" if yolo_locked else (gate_note or "")),
            "default_off": name in _DEFAULT_OFF_TOOLS,
        })
    return out


def _is_session_script(path: str, filename: str) -> bool:
    if not os.path.isfile(path) or filename.startswith("."):
        return False
    if filename in ("bash_output.log",):
        return False
    ext = os.path.splitext(filename)[1].lower()
    if ext in _SESSION_SCRIPT_EXTS:
        return True
    # Extensionless executable script (e.g. a saved CLI helper)
    if ext == "" and os.access(path, os.X_OK):
        return True
    return False


def _read_script_preview(path: str, max_bytes: int = 200_000) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read(max_bytes)
    except Exception:
        return ""


def _script_first_comment(source: str) -> str:
    """Pull a short one-line summary from a script's docstring or top comment."""
    if not source:
        return ""
    lines = source.splitlines()[:12]
    for ln in lines:
        s = ln.strip()
        if not s or s.startswith("#!") or s.startswith("-*-"):
            continue
        if s.startswith("#"):
            c = s.lstrip("#").strip()
            if c:
                return c[:160]
        if s.startswith('"""') or s.startswith("'''"):
            q = s[:3]
            c = s[3:].split(q)[0].strip()
            if c:
                return c[:160]
        if s.startswith("//"):
            c = s.lstrip("/").strip()
            if c:
                return c[:160]
        break
    return ""


def list_saved_and_session_tools():
    """Return both DB-registered built tools and unregistered scripts in TOOLS_DIR."""
    items = []
    seen_names = set()
    seen_paths = set()

    if db is not None:
        try:
            rows = db.execute(
                "SELECT tool_id, name, problem_type, description, script_path, script_source, "
                "tested_at, success_count, retired, last_used_at FROM tools "
                "ORDER BY retired ASC, name ASC"
            ).fetchall()
            for r in rows:
                tool_id, name, ptype, desc, spath, src, tested_at, succ, retired, last_used = r
                if not src and spath and os.path.isfile(spath):
                    src = _read_script_preview(spath)
                seen_names.add(name)
                if spath:
                    seen_paths.add(os.path.realpath(spath))
                items.append({
                    "tool_id": tool_id,
                    "name": name,
                    "source": "saved",
                    "category": ptype or "custom",
                    "problem_type": ptype or "custom",
                    "description": desc or "",
                    "script_path": spath or "",
                    "script_source": src or "",
                    "active": not bool(retired),
                    "retired": bool(retired),
                    "registered": True,
                    "success_count": int(succ or 0),
                    "tested_at": tested_at or "",
                    "last_used_at": last_used or "",
                })
        except Exception:
            pass

    # Also surface session-built scripts in TOOLS_DIR not yet registered via save_tool.
    if TOOLS_DIR and os.path.isdir(TOOLS_DIR):
        try:
            for e in sorted(os.scandir(TOOLS_DIR), key=lambda x: -x.stat().st_mtime if x.is_file() else 0):
                if not e.is_file():
                    continue
                if not _is_session_script(e.path, e.name):
                    continue
                rp = os.path.realpath(e.path)
                if rp in seen_paths or e.name in seen_names:
                    continue
                try:
                    st = e.stat()
                    mtime_iso = __import__("datetime").datetime.fromtimestamp(
                        st.st_mtime, tz=__import__("datetime").timezone.utc
                    ).isoformat()
                    size = st.st_size
                except OSError:
                    mtime_iso = ""
                    size = 0
                src = _read_script_preview(e.path, max_bytes=4096)
                summary = _script_first_comment(src) or f"Session script in {os.path.basename(TOOLS_DIR)}/ ({size} B)"
                items.append({
                    "tool_id": "",
                    "name": e.name,
                    "source": "session",
                    "category": "session_script",
                    "problem_type": "session_script",
                    "description": summary,
                    "script_path": e.path,
                    "active": True,
                    "retired": False,
                    "registered": False,
                    "success_count": 0,
                    "tested_at": mtime_iso,
                    "last_used_at": mtime_iso,
                    "size": size,
                })
        except OSError:
            pass
    return items


def list_mcp_tools():
    """Return tools exposed by connected MCP servers."""
    out = []
    for entry in get_manager().tool_entries():
        t = entry.get("tool") or {}
        fn = t.get("function") or {}
        name = fn.get("name", "")
        if not name:
            continue
        out.append({
            "name": name,
            "source": "mcp",
            "server": entry.get("server", ""),
            "category": f"mcp:{entry.get('server', '')}",
            "description": fn.get("description") or "",
            "parameters": fn.get("parameters") or {},
            "active": bool(entry.get("ready")),
            "error": entry.get("error") or "",
        })
    return out


def get_tool_detail(name: str, source: str = ""):
    """Fetch full details for one tool (builtin, saved, session, or mcp)."""
    name = (name or "").strip()
    if not name:
        return None
    if source in ("", "saved"):
        if db is not None:
            try:
                row = db.execute(
                    "SELECT tool_id, name, problem_type, description, script_path, script_source, "
                    "tested_at, success_count, retired, last_used_at FROM tools WHERE name=?",
                    (name,),
                ).fetchone()
                if row:
                    tool_id, rname, ptype, desc, spath, src, tested_at, succ, retired, last_used = row
                    if not src and spath and os.path.isfile(spath):
                        src = _read_script_preview(spath)
                    return {
                        "tool_id": tool_id,
                        "name": rname,
                        "source": "saved",
                        "category": ptype or "custom",
                        "problem_type": ptype or "custom",
                        "description": desc or "",
                        "script_path": spath or "",
                        "script_source": src or "",
                        "active": not bool(retired),
                        "retired": bool(retired),
                        "registered": True,
                        "success_count": int(succ or 0),
                        "tested_at": tested_at or "",
                        "last_used_at": last_used or "",
                    }
            except Exception:
                pass
    if source in ("", "session"):
        cand = os.path.realpath(os.path.join(TOOLS_DIR, os.path.basename(name)))
        if _within(cand, TOOLS_DIR) and os.path.isfile(cand) and os.path.basename(cand) == name:
            src = _read_script_preview(cand)
            st = os.stat(cand)
            mtime_iso = __import__("datetime").datetime.fromtimestamp(
                st.st_mtime, tz=__import__("datetime").timezone.utc
            ).isoformat()
            return {
                "tool_id": "",
                "name": name,
                "source": "session",
                "category": "session_script",
                "problem_type": "session_script",
                "description": _script_first_comment(src) or f"Session script ({st.st_size} B)",
                "script_path": cand,
                "script_source": src,
                "active": True,
                "retired": False,
                "registered": False,
                "success_count": 0,
                "tested_at": mtime_iso,
                "last_used_at": mtime_iso,
                "size": st.st_size,
            }
    if source in ("", "builtin"):
        for item in builtin_tool_catalog():
            if item["name"] == name:
                return item
    if source in ("", "mcp"):
        for item in list_mcp_tools():
            if item["name"] == name:
                return item
    return None


def upsert_custom_tool(name: str, description: str, problem_type: str, script_source: str,
                       register: bool = True, script_path: str = ""):
    """Create or update a saved/session tool script in TOOLS_DIR and (optionally) DB."""
    name = (name or "").strip()
    if not name or not _re.match(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$", name):
        raise ValueError("Invalid tool name — use letters, digits, _, ., -")
    os.makedirs(TOOLS_DIR, exist_ok=True)
    if script_path and _within(script_path, TOOLS_DIR):
        target = os.path.realpath(script_path)
    else:
        target = os.path.realpath(os.path.join(TOOLS_DIR, name))
    if not _within(target, TOOLS_DIR):
        raise ValueError("Script path must stay inside TOOLS_DIR")
    with open(target, "w", encoding="utf-8") as f:
        f.write(script_source or "")
    if not register:
        return get_tool_detail(os.path.basename(target), source="session")
    if db is None:
        raise RuntimeError("Tool registry database is not connected")
    desc = (description or "").strip() or _script_first_comment(script_source or "") or name
    ptype = (problem_type or "").strip() or "custom"
    # Normalize DB name to snake_case-compatible or keep safe name
    tid = save_tool(ptype, name, desc, target)
    if not tid:
        raise RuntimeError("Failed to persist tool to registry")
    # Ensure reactivated if edited
    db.execute("UPDATE tools SET retired=0 WHERE name=?", (name,))
    db.commit()
    return get_tool_detail(name, source="saved")


def set_saved_tool_active(name: str, active: bool) -> bool:
    """Activate (retired=0) or deactivate/retire (retired=1) a DB-registered tool."""
    if db is None:
        return False
    cur = db.execute("UPDATE tools SET retired=? WHERE name=?", (0 if active else 1, name))
    db.commit()
    return cur.rowcount > 0


def delete_custom_tool(name: str, source: str = "") -> bool:
    """Delete a DB-registered tool and/or session script inside TOOLS_DIR."""
    removed = False
    script_paths = set()
    if db is not None and source in ("", "saved"):
        row = db.execute("SELECT script_path FROM tools WHERE name=?", (name,)).fetchone()
        if row:
            if row[0]:
                script_paths.add(row[0])
            db.execute("DELETE FROM tools WHERE name=?", (name,))
            db.commit()
            removed = True
    # Also check canonical file inside TOOLS_DIR
    cand = os.path.realpath(os.path.join(TOOLS_DIR, os.path.basename(name)))
    if _within(cand, TOOLS_DIR) and os.path.basename(cand) == name and os.path.isfile(cand):
        script_paths.add(cand)
    for sp in script_paths:
        try:
            rp = os.path.realpath(sp)
            if _within(rp, TOOLS_DIR) and os.path.isfile(rp):
                os.remove(rp)
                removed = True
        except OSError:
            pass
    return removed
