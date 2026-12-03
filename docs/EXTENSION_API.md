# Mneme Extension API

**The contract between a Mneme proxy and anything that talks to it.**

An extension is a **separate process** that talks to a running Mneme proxy over
HTTP. Nothing else. It is not imported by the proxy, it does not import the
proxy, and it shares no memory, no database handle, and no files with it.

That single constraint is what makes extensions language-agnostic, crash-isolated,
and upgrade-safe. This document is the list of HTTP endpoints an extension is
allowed to depend on, and the guarantees attached to each.

> **Status:** v1. Everything marked `stable` is covered by
> `tests/test_extension_contract.py`, which fails if a response shape changes.
> If you need something not listed here, it is not part of the contract — ask
> for it to be added rather than depending on it.

---

## Contents

1. [Why HTTP](#1-why-http)
2. [Auth](#2-auth)
3. [Endpoint reference](#3-endpoint-reference)
4. [Extension manifests](#4-extension-manifests)
5. [Adding a UI page (link-out)](#5-adding-a-ui-page-link-out)
6. [Reference extension](#6-reference-extension)
7. [Stability policy](#7-stability-policy)

---

## 1. Why HTTP

```text
   ┌──────────────┐   ┌──────────────┐   ┌──────────────┐
   │ your tool    │   │  swarm       │   │  canvas      │
   │ (any lang)   │   │  (python)    │   │  (python)    │
   └──────┬───────┘   └──────┬───────┘   └──────┬───────┘
          │                  │                  │
          └──────────────────┼──────────────────┘
                             │  HTTP
                  ┌──────────┴───────────┐
                  │    Mneme proxy       │
                  │  /v1/chat/...        │
                  │  /search  /list      │
                  │  /runs    /jobs      │
                  └──────────────────────┘
```

Consequences you get for free:

- **Any language.** If it has an HTTP client, it can be an extension.
- **Any machine.** The proxy can be remote; only the base URL changes.
- **No coupling.** A proxy upgrade cannot break your extension, and your
  extension cannot corrupt the proxy.
- **Shared memory.** Several extensions can point at one proxy and therefore
  share one memory database, one model config, and one tool loop.

The reason the memory layer lives in a proxy rather than a library is exactly
this: any client gets retrieval, injection, the tool loop, and provenance
grading without reimplementing any of it.

---

## 2. Auth

The proxy has an auth guard (`proxy/mneme/auth_ui.py`). Its behaviour:

| Condition | Behaviour |
|---|---|
| No users exist yet | API is **open** (backwards compatible) |
| `MNEME_YOLO=1` | Auth **off** entirely |
| Users exist | Every request needs a credential |

**Public paths** — no credential required, always: `/health`, `/system/status`,
`/login`, `/create-account`, `/logout`, and anything under `/static/`.

**Accepted credentials** (any one):

```http
Authorization: Bearer <token>
Authorization: Basic <base64(user:pass)>
GET /path?token=<token>
Cookie: mneme_token=<signed session>
```

### The extension token

When the proxy launches an extension from the `/extensions` page, it injects a
machine token into the process environment:

```bash
MNEME_API_TOKEN=<token for the 'gateway' user>
```

Read it from the environment and send it as a Bearer token. The proxy mints the
`gateway` user on demand, so the token is always valid.

```python
import os, urllib.request, json

BASE = os.environ.get("MNEME_URL", "http://localhost:8080")
TOKEN = os.environ.get("MNEME_API_TOKEN", "")

def call(path, payload=None, method=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        BASE + path, data=data,
        method=method or ("POST" if data else "GET"),
        headers={"Content-Type": "application/json",
                 **({"Authorization": f"Bearer {TOKEN}"} if TOKEN else {})},
    )
    with urllib.request.urlopen(req, timeout=300) as r:
        return json.loads(r.read())
```

If you launch your extension by hand (not from the UI), either pass `?token=`,
use Basic auth, or run with no users created.

---

## 3. Endpoint reference

Stability: **stable** = safe to depend on, covered by the contract test.
**experimental** = works, may change. **internal** = do not depend on it.

### 3.1 Chat — the main entry point

#### `POST /v1/chat/completions` — **stable**

OpenAI-compatible. This is the endpoint that gives you the whole Mneme stack:
memory retrieval, injection, the tool loop, provenance grading, and the
configured model — without implementing any of it.

Aliases: `/chat/completions`, `/api/chat/completions`.

**Request**

```json
{
  "model": "mneme",
  "messages": [{"role": "user", "content": "hello"}],
  "stream": false,
  "options": {"temperature": 0.7, "top_p": 0.9, "max_tokens": 1024}
}
```

| Field | Required | Notes |
|---|---|---|
| `messages` | yes | OpenAI message array. `content` may be a string or a list of parts. |
| `model` | no | Ignored for routing; the proxy uses its configured model. Send anything. |
| `stream` | no | `true` → SSE stream. Default `false`. |
| `options` | no | **The only way to override generation settings.** |

> **Important — `options` is nested on purpose.** Bare top-level `temperature` /
> `max_tokens` are deliberately **ignored**. A generic OpenAI client's defaults
> must not silently override the proxy's config (this truncated reasoning-model
> tool calls when a client sent `max_tokens`). Put overrides under `options`.

**Response (non-streaming)** — standard OpenAI shape:

```json
{
  "id": "chatcmpl-...",
  "object": "chat.completion",
  "created": 1700000000,
  "model": "mneme",
  "choices": [{
    "index": 0,
    "message": {"role": "assistant", "content": "..."},
    "finish_reason": "stop"
  }],
  "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
}
```

**Response (streaming)** — SSE, `data: {...}` lines, terminated by
`data: [DONE]`. Each chunk carries `choices[0].delta`.

#### `GET /v1/models` — **stable**

```json
{"object": "list", "data": [{"id": "mneme", "object": "model", "owned_by": "text-mokv"}]}
```

Aliases: `/models`, `/api/tags` (Ollama-style). `GET /v1/models/<id>` returns a
single model object.

### 3.2 Health and status

#### `GET /health` — **stable**, no auth

```json
{
  "status": "ok",
  "model": "mneme",
  "backend": "openrouter",
  "chunks": 1234,
  "memory": 1234,
  "embed": {"ok": true, "error": "", "at": "..."},
  "chat":  {"ok": true, "error": "", "at": "..."},
  "label": {"ok": true, "error": "", "at": "..."}
}
```

Use this as your readiness probe. `status` is `"ok"` when the proxy is serving.

#### `GET /system/status` — **stable**, no auth

Machine-readable instance inventory. This is the authoritative way to enumerate
proxies on a host — do **not** probe each port with `curl /health`, because a
gateway may forward a dead port's request to a healthy peer and return 200.

```json
{
  "instances": [{"port": 8080, "running": true, "model": "...", "owner_pid": 1234, "self": true}],
  "self_port": 8080,
  "self_code_path": "/path/to/repo",
  "credit": {...},
  "processes": [...]
}
```

`instances[].running` is a real probe the proxy makes. Trust it over any
per-port HTTP check.

#### `GET /status` — **stable**

Live connectivity for the chat header: chat provider, embedder, labeler.

### 3.3 Memory

#### `POST /search` — **stable**

Semantic + keyword hybrid search over memory.

```json
{"query": "what did we decide about auth", "top_k": 10, "session": "", "include_removed": false}
```

Response:

```json
{"results": [{
  "chunk_id": "mem_178607...",
  "topic_label": "...",
  "grade": "B",
  "created_at": "2026-08-07T02:40:00",
  "outcome": "...",
  "source": "user",
  "session_id": "conv_abc",
  "cycle": 0,
  "similarity": 0.87,
  "method": "faiss",
  "removed": "injectable",
  "removed_reason": ""
}]}
```

`include_removed: true` also returns chunks the user retracted. Default is
`false` — retracted chunks stay out of circulation.

#### `GET /list` — **stable**

Newest 50 chunks, no search.

```json
{"chunks": [{"chunk_id": "...", "topic_label": "...", "grade": "A",
             "created_at": "...", "size_chars": 812}], "total": 50}
```

#### `POST /save` — **stable**

Force an immediate archive of the current staging buffer.

```json
{"saved": true, "chunks": 1}
```

#### `GET /memory/chunks/<chunk_id>` — **stable**

Full chunk body by id.

#### `POST /memory/retract` / `POST /memory/restore` — **stable**

Mark a chunk false / undo it. Body: `{"chunk_id": "mem_...", "reason": "..."}`.
Retraction is reversible; it is not deletion.

#### `POST /memory/chunks/<chunk_id>/bad` — **stable**

Flag a chunk as suspected-wrong for user review. Does not change what is used.

### 3.4 Harness — runs

Registered by `proxy/mneme/harness/http.py`. All require the harness to be
enabled (`harness.enabled: true`); otherwise they return an error object.

#### `POST /runs` — **stable**

```json
{
  "goal": "write tests for the parser and run them",
  "tasks": null,
  "free_form": false,
  "budget": {"max_turns": 20},
  "profile": "",
  "session_id": "",
  "permissions": {},
  "start": true
}
```

Response `201`: `{"run": {...}}`.

- `free_form: false` (default) → structured planner/verify run.
- `free_form: true` → free-form goal session driven across turns.
- `start: true` (default) → begin immediately in the background.

#### `GET /runs` — **stable**

Query: `status` (comma-separated), `limit`, `offset`, `parent`, `q`, `model`,
`after`, `before`. Response: `{"runs": [...]}`.

#### `GET /runs/<run_id>` — **stable**

Full run detail: goal, status, error, usage, plan, tasks, steps, tool calls,
artifacts, checkpoints.

#### `GET /runs/<run_id>/events` — **stable**

The raw event stream.

#### `GET /runs/<run_id>/stream` — **stable**

SSE live tail of a running run.

#### Run control — **stable**

All `POST`, all return the updated run:

```
/runs/<id>/pause      /runs/<id>/resume     /runs/<id>/cancel
/runs/<id>/retry      /runs/<id>/status     /runs/<id>/artifacts
```

`cancel` is terminal. `retry` restarts from the last checkpoint.

#### `GET /runs/<run_id>/checkpoints` — **stable**

List checkpoints; `GET .../checkpoints/<checkpoint_id>` returns one.

### 3.5 Harness — jobs (scheduled runs)

#### `GET /jobs` — **stable**

`{"jobs": [...]}`

#### `POST /jobs` — **stable**

```json
{
  "name": "nightly audit",
  "goal": "check the repo for new TODOs and summarise",
  "interval_s": 86400,
  "tasks": null,
  "profile": "",
  "budget": {},
  "start_in_s": 0,
  "overlap": false
}
```

Response `201`: `{"job": {...}}`.

#### `GET /jobs/<job_id>` — **stable**

`{"job": {...}, "log": "..."}`

#### `POST /jobs/<job_id>/trigger|enable|disable` — **stable**

Run now / enable / disable.

### 3.6 Extensions (self-management)

#### `GET /extensions/list` — **stable**

```json
{"extensions": [{"name": "canvas", "dir": "canvas", "description": "...",
                 "config": [...], "config_file": null, "health": null,
                 "running": true}],
 "root": "/path/to/repo/extensions"}
```

#### `POST /extensions/<name>/run|kill` — **stable**

Start / stop the extension process. `run` returns `{"ok": true, "pid": 1234}`.

#### `GET /extensions/<name>/log` — **stable**

`{"output": "..."}` — the extension's captured stdout/stderr.

#### `GET|POST /extensions/<name>/config` — **stable**

Read / write the extension's saved env config (the form values from the UI).

### 3.7 Internal — do not depend on these

These exist and are used by the built-in UI. They are **not** part of the
extension contract and may change without notice:

`/ui/*`, `/memory/*` management endpoints beyond those listed, `/evolution/*`,
`/providers/*`, `/models/*` beyond `/v1/models`, `/steer/*`, `/graph/*`,
`/novelty/*`, `/curator/*`, `/swarm/*`, `/canvas/*`.

If you need one of these, say so and it can be promoted to `stable`.

---

## 4. Extension manifests

An extension becomes manageable from the `/extensions` UI page by adding an
`extension.yaml` in its directory:

```yaml
# extensions/my-tool/extension.yaml
name: my-tool
description: "One line shown on the extensions page"

command: ["python3", "server.py"]
args: ["--proxy-url", "{url}"]

# Optional: a config file the UI opens in a YAML editor
config_file: my_config.yaml

# Optional: form fields rendered on the page; each `key` is injected into the
# process environment when the extension runs.
config:
  - key: MY_TOOL_PORT
    label: "Port"
    type: number
    required: true
    default: 9091
  - key: MY_TOOL_THEME
    label: "Theme"
    type: string
    required: false
    default: "dark"
```

| Field | Meaning |
|---|---|
| `name` | Display name. Defaults to the directory name. |
| `description` | Shown under the name. |
| `command` | Argv prefix. Run from the extension's own directory. |
| `args` | Appended to `command`. |
| `config_file` | A file the UI opens in a YAML editor. |
| `config` | Form fields → environment variables. |

**Token substitution in `args`:**

| Token | Becomes |
|---|---|
| `{port}` | The managing proxy's port |
| `{url}` | `http://localhost:<port>` |

**Environment the proxy injects at launch:**

| Variable | Value |
|---|---|
| `MNEME_API_TOKEN` | Bearer token for the `gateway` user |
| *(your `config` keys)* | The values from the form |

**Directories without `extension.yaml` are skipped.** They remain
"run it in a terminal" extensions. The manifest is opt-in, not required.

**Runtime state** (pidfile, log, saved env) lives in
`<chunk_dir>/extensions_runtime/<name>.*`, not in the extension directory.

---

## 5. Adding a UI page (link-out)

**An extension cannot add a page to the proxy's own UI.** The built-in pages are
a fixed set of static HTML files served by the proxy. There is no registration
endpoint and no plugin loader.

The supported pattern is **link-out**: the extension serves its own HTML on its
own port, and the user reaches it directly (or via a link you add to the
`description` in `extension.yaml`).

```text
proxy  :8080   /extensions        ← lists your extension, Run/Kill/Log
your ext :9091 /                 ← your own UI, your own chrome
```

Why this and not embedding:

- The proxy never proxies third-party HTML into its own origin, so there is no
  XSS or cookie-scope problem.
- Your extension stays a fully independent process in any language.
- You control your own UI completely — no template constraints.

The trade-off is that your page has its own chrome rather than the proxy's
theme. `canvas` is the reference implementation of this pattern: it serves a
complete UI on `CANVAS_PORT` and the proxy only lists and supervises it.

If you want the proxy's theme variables, `GET /static/theme.css` and
`/static/theme.js` are public and stable — link them from your page.

---

## 6. Reference extension

`extensions/example-echo/` is a ~70-line, dependency-free Python extension that
demonstrates the whole contract:

- reads `MNEME_API_TOKEN` and `MNEME_URL` from the environment
- calls `POST /v1/chat/completions`
- checks `GET /health` before starting
- serves its own page on its own port
- ships an `extension.yaml`

Copy it as the starting point for a new extension. It deliberately uses only
`urllib` so there is nothing to install.

---

## 7. Stability policy

- **`stable`** endpoints are covered by `tests/test_extension_contract.py`.
  Changing a documented response shape fails the test suite. That test is the
  reason this document stays true rather than drifting.
- **`experimental`** endpoints work but may change between releases.
- **`internal`** endpoints are not a contract. Depending on them is unsupported.

Additive changes (new fields, new endpoints) are not breaking and do not bump
the version. Removing or renaming a documented field is breaking.

**If you need an endpoint that is not here**, the right move is to ask for it to
be added to the contract — not to depend on an internal one. An endpoint that is
documented and tested is worth more than one that merely happens to work today.
