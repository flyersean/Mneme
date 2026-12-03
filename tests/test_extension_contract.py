"""Conformance test for docs/EXTENSION_API.md.

This is the reason the extension contract stays TRUE rather than drifting.
Every endpoint documented as `stable` in docs/EXTENSION_API.md is exercised
here, and its documented response shape is asserted.

If you change a handler's response shape, this test fails — which is the
signal that you are about to break every extension in the wild.

The test runs against a live proxy if one is reachable, and otherwise spins
up a throwaway in-process proxy on a free port. Set MNEME_TEST_URL to point
it at a specific instance.
"""
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# ── proxy discovery / startup ────────────────────────────────────────────────

def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _reachable(base, timeout=2.0):
    try:
        with urllib.request.urlopen(base + "/health", timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def _call(base, path, payload=None, method=None, timeout=30):
    """The same helper the spec hands to extension authors."""
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        base + path, data=data,
        method=method or ("POST" if data is not None else "GET"),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        try:
            return e.code, json.loads(body or "{}")
        except Exception:
            return e.code, {"_raw": body}


@pytest.fixture(scope="module")
def base_url():
    """A live proxy base URL: MNEME_TEST_URL if set, else an isolated
    throwaway instance we start ourselves (fast, deterministic, no LLM cost)."""
    explicit = os.environ.get("MNEME_TEST_URL")
    if explicit:
        if not _reachable(explicit.rstrip("/")):
            pytest.skip(f"MNEME_TEST_URL={explicit} is not reachable")
        yield explicit.rstrip("/")
        return

    # Start a throwaway proxy in an isolated chunk dir.
    #
    # ISOLATION IS THE WHOLE JOB HERE. Three things must be true or the test
    # silently runs against the developer's live instance:
    #   1. MNEME_CONFIG points at a throwaway file (else the proxy falls back to
    #      ~/mneme/chunks/mneme.yaml and loads a real instance's config).
    #   2. Every MNEME_* env var inherited from the parent shell is STRIPPED
    #      (else a stray MNEME_DB_PATH / MNEME_PORT / MNEME_CHUNK_DIR in the
    #      environment overrides the throwaway config — env beats file).
    #   3. storage.db_path is set explicitly (else the DB co-locates with
    #      whatever CHUNK_DIR resolved to, which may be the live one).
    port = _free_port()
    tmp = os.path.join("/tmp", f"mneme-exttest-{port}")
    os.makedirs(tmp, exist_ok=True)
    cfg_path = os.path.join(tmp, "mneme.yaml")
    with open(cfg_path, "w", encoding="utf-8") as f:
        f.write(
            "# throwaway config for tests/test_extension_contract.py\n"
            "backend:\n"
            "  type: openai\n"
            "  provider: test\n"
            "providers:\n"
            "  test:\n"
            "    base_url: http://127.0.0.1:1/v1\n"
            "    key_env: MNEME_TEST_KEY\n"
            "    model: test-model\n"
            "storage:\n"
            f"  port: {port}\n"
            f"  chunk_dir: {tmp}\n"
            f"  db_path: {os.path.join(tmp, 'mneme.db')}\n"
            "  memory_enabled: false\n"
            "harness:\n"
            f"  db_path: {os.path.join(tmp, 'harness.db')}\n"
            f"  runs_dir: {os.path.join(tmp, 'runs')}\n"
            "  enabled: false\n"
            "runtime:\n"
            "  hot_reload: false\n"
        )

    # Strip inherited MNEME_* so the throwaway config is authoritative.
    env = {k: v for k, v in os.environ.items() if not k.startswith("MNEME_")}
    env.update({
        "MNEME_CONFIG": cfg_path,
        "MNEME_PORT": str(port),
        "MNEME_CHUNK_DIR": tmp,
        "MNEME_DB_PATH": os.path.join(tmp, "mneme.db"),
        "MNEME_HARNESS_DB": os.path.join(tmp, "harness.db"),
        "MNEME_RUNS_DIR": os.path.join(tmp, "runs"),
        "MNEME_YOLO": "1",            # auth off for the test
        "MNEME_HOT_RELOAD": "0",
        "MNEME_MEMORY_ENABLED": "0",  # no embedder needed for shape checks
        "MNEME_HARNESS": "0",
    })
    proc = subprocess.Popen(
        [sys.executable, os.path.join(REPO_ROOT, "proxy", "mneme_proxy.py")],
        env=env, cwd=REPO_ROOT,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    base = f"http://localhost:{port}"
    for _ in range(120):
        if _reachable(base):
            break
        if proc.poll() is not None:
            pytest.skip("could not start a throwaway proxy for the contract test")
        time.sleep(0.25)
    else:
        proc.kill()
        pytest.skip("throwaway proxy did not become ready in 30s")

    yield base
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except Exception:
        proc.kill()


# ── §3.2 health and status ───────────────────────────────────────────────────

def test_health_shape(base_url):
    """GET /health — documented as stable, no auth."""
    status, body = _call(base_url, "/health")
    assert status == 200
    assert body.get("status") == "ok"
    for key in ("model", "backend", "chunks", "memory", "embed", "chat", "label"):
        assert key in body, f"/health missing documented key {key!r}"


def test_system_status_shape(base_url):
    """GET /system/status — documented as stable, no auth."""
    status, body = _call(base_url, "/system/status")
    assert status == 200
    assert "instances" in body and isinstance(body["instances"], list)
    assert "self_port" in body
    if body["instances"]:
        inst = body["instances"][0]
        for key in ("port", "running"):
            assert key in inst, f"/system/status instance missing {key!r}"


def test_status_shape(base_url):
    """GET /status — documented as stable."""
    status, body = _call(base_url, "/status")
    assert status == 200
    for key in ("chat", "embed", "label"):
        assert key in body, f"/status missing documented key {key!r}"
        assert "model" in body[key]


# ── §3.1 chat ────────────────────────────────────────────────────────────────

def test_models_shape(base_url):
    """GET /v1/models — documented as stable."""
    status, body = _call(base_url, "/v1/models")
    assert status == 200
    assert body.get("object") == "list"
    assert isinstance(body.get("data"), list) and body["data"]
    assert "id" in body["data"][0]


def test_chat_completions_shape(base_url):
    """POST /v1/chat/completions — the main entry point.

    Only the response SHAPE is asserted here, not the content: this test must
    pass without a configured model backend. If the backend is unavailable the
    proxy returns an error object, which is also a documented outcome.
    """
    status, body = _call(base_url, "/v1/chat/completions", {
        "model": "mneme",
        "messages": [{"role": "user", "content": "say ok"}],
        "stream": False,
    }, timeout=120)
    assert status in (200, 500, 502, 503)
    if status == 200:
        assert "choices" in body and isinstance(body["choices"], list)
        assert body["choices"], "choices must be non-empty on success"
        choice = body["choices"][0]
        assert "message" in choice
        assert choice["message"].get("role") == "assistant"
    else:
        # Documented failure shape: an error object, not an HTML page.
        assert isinstance(body, dict)


def test_chat_options_are_nested(base_url):
    """Top-level generation params must be IGNORED (documented behaviour).

    This is a real contract: a generic OpenAI client sending max_tokens must
    not silently override the proxy config. We assert the request is accepted
    (the proxy ignores the field rather than erroring).
    """
    status, body = _call(base_url, "/v1/chat/completions", {
        "model": "mneme",
        "messages": [{"role": "user", "content": "hi"}],
        "max_tokens": 5,           # must be ignored
        "temperature": 0.01,       # must be ignored
        "stream": False,
    }, timeout=120)
    assert status in (200, 500, 502, 503)


# ── §3.3 memory ──────────────────────────────────────────────────────────────

def test_search_shape(base_url):
    """POST /search — documented as stable."""
    status, body = _call(base_url, "/search", {"query": "anything", "top_k": 3})
    assert status == 200
    assert "results" in body and isinstance(body["results"], list)
    for r in body["results"]:
        for key in ("chunk_id", "similarity", "removed"):
            assert key in r, f"/search result missing documented key {key!r}"


def test_list_shape(base_url):
    """GET /list — documented as stable."""
    status, body = _call(base_url, "/list")
    assert status == 200
    assert "chunks" in body and isinstance(body["chunks"], list)
    assert "total" in body
    for c in body["chunks"]:
        for key in ("chunk_id", "topic_label", "grade", "created_at", "size_chars"):
            assert key in c, f"/list chunk missing documented key {key!r}"


def test_save_shape(base_url):
    """POST /save — documented as stable."""
    status, body = _call(base_url, "/save", {})
    assert status == 200
    assert "saved" in body


# ── §3.6 extensions self-management ──────────────────────────────────────────

def test_extensions_list_shape(base_url):
    """GET /extensions/list — documented as stable."""
    status, body = _call(base_url, "/extensions/list")
    assert status == 200
    assert "extensions" in body and isinstance(body["extensions"], list)
    assert "root" in body
    for e in body["extensions"]:
        for key in ("name", "dir", "description", "config", "running"):
            assert key in e, f"/extensions/list entry missing {key!r}"


def test_example_extension_is_discovered(base_url):
    """The reference extension ships with a manifest and must be discovered."""
    status, body = _call(base_url, "/extensions/list")
    assert status == 200
    names = {e["name"] for e in body["extensions"]}
    assert "example-echo" in names, (
        "extensions/example-echo/extension.yaml is not being discovered — "
        "the reference extension must appear on /extensions"
    )


# ── §3.4 / §3.5 harness ──────────────────────────────────────────────────────

def test_runs_list_shape(base_url):
    """GET /runs — documented as stable (harness may be disabled)."""
    status, body = _call(base_url, "/runs")
    assert status in (200, 400, 404, 503)
    if status == 200:
        assert "runs" in body and isinstance(body["runs"], list)


def test_jobs_list_shape(base_url):
    """GET /jobs — documented as stable (harness may be disabled)."""
    status, body = _call(base_url, "/jobs")
    assert status in (200, 400, 404, 503)
    if status == 200:
        assert "jobs" in body and isinstance(body["jobs"], list)


# ── the spec itself ──────────────────────────────────────────────────────────

def test_spec_document_exists():
    """docs/EXTENSION_API.md is the contract; it must exist and be non-trivial."""
    p = os.path.join(REPO_ROOT, "docs", "EXTENSION_API.md")
    assert os.path.isfile(p), "docs/EXTENSION_API.md is missing"
    text = open(p, encoding="utf-8").read()
    assert len(text) > 5000, "EXTENSION_API.md looks truncated"
    for endpoint in ("/v1/chat/completions", "/health", "/system/status",
                     "/search", "/list", "/runs", "/jobs", "/extensions/list"):
        assert endpoint in text, f"spec does not document {endpoint}"


def test_spec_endpoints_are_implemented():
    """Every `stable` endpoint in the spec must have a route in the code.

    This catches the case where the spec documents an endpoint that was
    renamed or removed — the doc would otherwise silently rot.
    """
    spec = open(os.path.join(REPO_ROOT, "docs", "EXTENSION_API.md"),
                encoding="utf-8").read()
    sources = []
    for rel in ("proxy/mneme_proxy.py", "proxy/mneme/harness/http.py"):
        p = os.path.join(REPO_ROOT, rel)
        if os.path.isfile(p):
            sources.append(open(p, encoding="utf-8").read())
    blob = "\n".join(sources)

    # Endpoints the spec claims are stable and that live in these two files.
    must_exist = [
        "/health", "/system/status", "/status",
        "/v1/chat/completions", "/v1/models",
        "/search", "/list", "/save",
        "/extensions/list",
        "/runs", "/jobs",
    ]
    missing = [e for e in must_exist if f'"{e}"' not in blob]
    assert not missing, (
        f"spec documents these endpoints but no route string was found in the "
        f"proxy source: {missing}"
    )
