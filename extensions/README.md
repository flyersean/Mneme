# Extensions

Programs that add capability on top of Mneme. They live here, but they are **not part
of the proxy** — nothing in this directory is imported by `proxy/`, and no extension
imports the proxy. The only connection is the network API.

## The contract

An extension talks to a running Mneme proxy over HTTP. That's it.

```text
     ┌────────────────┐   ┌────────────────┐   ┌────────────────┐
     │  Pi extension  │   │  swarm         │   │  your tool     │
     └───────┬────────┘   └───────┬────────┘   └───────┬────────┘
             │                    │                    │
             └────────────────────┼────────────────────┘
                                  │  HTTP
                       ┌──────────┴──────────┐
                       │   Mneme proxy       │
                       │   /v1/chat/...      │
                       │   /search /list     │
                       │   /memory/...       │
                       └─────────────────────┘
```

Useful properties that fall out of an HTTP boundary:

- write it in any language
- run it on a different machine from the proxy
- it cannot break the proxy by changing, and a proxy upgrade cannot break it
- several extensions can share one proxy, or use instances sharing one memory DB

## What the API gives you

Send a normal OpenAI-shaped request to `POST /v1/chat/completions` and the proxy
applies memory retrieval, injection, the tool loop, and provenance grading for you.
That is the reason the memory layer lives in a proxy rather than a library: any client
gets the whole stack without implementing it.

Other endpoints an extension may want:

| Surface | Endpoint | Use it for |
| --- | --- | --- |
| Chat | `POST /v1/chat/completions` | Full agent turns (everything below applied proxy-side) |
| Chat (native) | `POST /api/chat` | Same, in Ollama's native shape |
| Memory search | `GET /search` | Retrieval without spending a generation |
| Recent chunks | `GET /list`, `GET /detail/<chunk_id>` | Browsing what memory contains |
| Memory management | `POST /memory/chunks/<id>/remove` | Taking a chunk out of circulation (or restoring it) |
| Bad chunks | `GET /memory/chunks?proposed=1`, `POST /memory/chunks/<id>/bad` | Chunks flagged as suspected-wrong (by the model or the user) — a marker, not a removal |
| Audit log | `GET /memory/log` | Every curation action, who, and why |
| Prompts | `GET/POST /instructions*` | Reading or editing system prompts |
| Health / models | `GET /health`, `/models` | Discovery, readiness |

See the main [README](../README.md#extensions) for the same table with more context.

## Authenticating (API tokens)

A running proxy is either **open** or **guarded**:

- **Open** — no users have been created yet. Every endpoint works with no credential.
- **Guarded** — at least one user exists. Every request must present a credential or it
  returns `401`. (`/health` and `/system/status` stay open so an extension can poll
  readiness without auth.)

The model is deliberately boring: **your extension is a user.** Mneme mints an API token
for it, and the extension presents that token on every request — exactly the way a
browser presents its session cookie. There is no login flow and no handshake; the token
*is* the credential.

### Getting a token

1. **UI (recommended).** Log in to the dashboard, open **Tokens**, enter a label for
   what the token is for, and press **Generate**. Copy the value — it is shown only once.
2. **CLI (server-side).** `python3 proxy/mneme/auth.py addtoken -u <username> -l "my-extension"`.

### Presenting the token

Send it as a Bearer header on every request. This is the one canonical mechanism and it
is identical from every language — set a single HTTP header:

```text
Authorization: Bearer <token>
```

The same token is also accepted as `?token=<token>` or a `mneme_token` cookie, and HTTP
Basic (`username:password`) works too. Use the Bearer header as your default; the others
exist for clients that cannot set a header.

Treat the token like a password — keep it in the extension's own config or environment,
never commit it or paste it into chat. Any env-var name works (the swarm uses
`MNEME_API_TOKEN`); read whatever name your extension uses at startup.

### In any language

Your extension only ever adds a header. Same idea everywhere:

```bash
curl http://localhost:8080/search?query=... -H "Authorization: Bearer $TOKEN"
```

```python
# Python (requests)
requests.get("http://localhost:8080/list", headers={"Authorization": f"Bearer {TOKEN}"})
```

```javascript
// Node (fetch)
await fetch("http://localhost:8080/list", { headers: { Authorization: `Bearer ${TOKEN}` } })
```

```go
// Go (net/http)
req, _ := http.NewRequest("GET", "http://localhost:8080/list", nil)
req.Header.Set("Authorization", "Bearer "+token)
```

### In an `extension.yaml` manifest

If the Extensions page manages your extension, declare the token as a `secret` config
field and the page injects it as an env var when it runs you:

```yaml
config:
  - key: MNEME_API_TOKEN
    label: API token
    type: secret
    required: true
```

The person who runs it pastes the token from **Tokens**; your extension just reads the
env var at startup. When the proxy is open (no users), leave the field empty and send no
header.

## The included extensions

### `gateways/` — CLI and Telegram access

HTTP-only gateways that map a terminal or a Telegram chat onto the harness:
`/commands`, chat turns, and notifications when a watched run finishes or needs
approval. See [`gateways/README.md`](gateways/README.md).

### `swarm/` — the reference example

A declarative agent workflow engine, and the intended template for writing your own.
Start with `swarm_orchestrator.py` and read `call_mneme()` — that method (~20 lines) is
the entire integration with Mneme. Everything else in the file is orchestration logic
that is independent of the proxy.

- [`swarm/README.md`](swarm/README.md) — what it does, plus a "writing your own
  extension" walkthrough
- [`swarm/SWARM_REFERENCE.md`](swarm/SWARM_REFERENCE.md) — field-by-field config spec
- [`swarm/swarm_config.yaml`](swarm/swarm_config.yaml) — a worked example config

### `pi/` — a minimal integration

Pi coding-agent tools that let Pi call Mneme's memory and web tools. Much smaller than
the swarm, and useful for seeing how little is required to integrate: it is a couple of
TypeScript files calling the proxy's endpoints directly.

### `canvas/` — the code workspace IDE

A self-contained HTTP server (default port `9090`) that serves a full editor UI: project
workspace picker with starter templates, file tree, CodeMirror editor, live preview with
console-error capture, a Problems panel, split-screen AI diff, version history, export,
and a run console. It talks to the proxy only over HTTP.

It ships an `extension.yaml`, so it is discovered on the **Extensions** page — press
**Run**, then **Open Canvas** (a manifest action button, see below) to launch the IDE in
a browser tab. See [`canvas/README.md`](canvas/README.md).

## Writing your own

1. **Pick what the proxy should own.** Anything sent to `/v1/chat/completions` arrives
   with memory, tools, provenance, and the tool loop already applied. Don't
   reimplement those.
2. **Call it over HTTP.** No imports, no shared code, any language.
3. **Keep your own state outside Mneme.** The swarm uses the filesystem as a shared
   board between steps; that's a choice, not a requirement. Your extension can hold
   state however it likes.
4. **Use the read-only endpoints for control.** `/health` to wait for a proxy to be
   ready, `/search` to retrieve without a generation, `/memory/*` to correct bad
   memories programmatically.

Nothing needs to be registered with Mneme, and no proxy restart is required to add or
remove an extension — you just point a new client at the port.

## The `extension.yaml` manifest (optional standard)

By default an extension is just a program you run in the terminal. If you add an
`extension.yaml` to its directory, the proxy's **Extensions** page (`/extensions`)
will discover, configure, run and kill it. The standard is **opt-in and non-enforced**:
a directory without a manifest is skipped by the page and still runs the terminal way.

A minimal manifest:

```yaml
name: telegram-gateway              # shown on the Extensions page
description: Reach Mneme from Telegram
command: ["python3", "telegram.py"] # run from this directory
args: ["--url", "http://localhost:{port}", "--plain", "run"]  # {port}/{url} are substituted
config:                             # -> rendered as a form, injected as env vars at run time
  - key: MNEME_TELEGRAM_TOKEN
    label: Bot token
    type: secret
    required: true
  - key: MNEME_TELEGRAM_ALLOWED
    label: Allowed user IDs
    type: string
    required: true
```

Fields:

| Field | Meaning |
| --- | --- |
| `name` | identifier shown on the page (defaults to the directory name) |
| `description` | one-line summary |
| `instructions` | optional multi-line help text rendered in a collapsible banner at the top of the Configure dialog (alias: `help`) |
| `command` | the executable + fixed args, run from the manifest's directory (or `cwd`) |
| `args` | trailing args; `{port}`, `{url}`, and config `{TOKENS}` are substituted |
| `cwd` | optional working directory for `command` (supports `{TOKENS}`, e.g. `"{SWARM_PATH}"`) |
| `config` | a list of `{key, label, type, required, default, options, description}` — each `key` is exported into the process env |
| `config_file` | optional path to a YAML file in this directory; the page shows it as a raw editor instead of a form |
| `actions` | a list of programmable buttons — see [Action buttons](#action-buttons) |
| `health` | optional endpoint the page could poll (reserved for v2) |

`config` types: `secret` (password), `string`, `number`, `select` (needs `options`).

Config values are saved per-proxy to `<chunk_dir>/extensions_runtime/<name>.env`
and injected into the process environment when you press **Run**. Pidfiles live
alongside them, so **Kill** targets the exact process the page started. Logs go to
`<chunk_dir>/extensions_runtime/<name>.log` (the **Log** button).

### Action buttons

A manifest can declare **actions** — buttons rendered on the extension card and in the
Configure dialog. This is how an extension tells the page how to be *used*: without it
the page can start and stop a process but has no idea where its UI lives.

```yaml
actions:
  - id: open
    label: "Open Canvas"
    type: open_url
    url: "http://localhost:{CANVAS_PORT}"
    when: running
    primary: true
    description: "Open the Canvas IDE in a new browser tab"
```

| Field | Meaning |
| --- | --- |
| `id` | unique within the manifest |
| `label` | button text |
| `type` | `open_url` (new tab), `http_post` (POST a JSON body), `run_command` (run a command) |
| `url` | target for `open_url` / `http_post` |
| `method` | HTTP method for `http_post` (default `POST`) |
| `body` | JSON object sent with `http_post` |
| `command` | argv list for `run_command`, run from the manifest's directory |
| `then_open` | optional URL to open in a new tab after `run_command` exits `0` (supports `{TOKENS}`, e.g. `"/inspector?path={SWARM_PATH}"`) |
| `when` | `always` (default) or `running` — `running` disables the button until the extension is up |
| `primary` | render as the highlighted button |
| `confirm` | confirmation prompt shown before running |
| `description` | tooltip / help text |

**Token substitution.** Any `{TOKEN}` in `url`, `command`, or `body` strings is resolved
server-side before the button is rendered, so the page never has to know your config:

- `{port}` — the managing proxy's port
- `{url}` — the managing proxy's base URL
- `{name}`, `{dir}`, `{path}` — this extension's name, directory name, and absolute path
- **any `config` key**, e.g. `{CANVAS_PORT}` — the saved value, falling back to the
  manifest default

`open_url` actions render as plain `<a target="_blank">` links with the URL already
resolved, so they never trip a popup blocker. The other two call
`POST /extensions/<name>/action` with `{"action_id": "..."}`; `run_command` output is
shown in the log pane, `http_post` returns the status and a truncated body.


