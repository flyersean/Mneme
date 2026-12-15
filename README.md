# Mneme

**A self-hosted AI architecture layer: persistent memory, real tools, a durable agent harness, and a full web UI for any OpenAI-compatible model.**

[![Mneme overview — the AI workbench you actually own](docs/images/overview.png)](https://flyersean.github.io/Mneme_Landing/)

> **[See the full overview →](https://flyersean.github.io/Mneme_Landing/)** — architecture, the memory lab, multi-proxy control, and the interface, with live screenshots.

> ⚠️ **Experimental / pre-1.0 — under active development.** Built iteratively with AI, reviewed by a human.

Mneme runs both as a **standalone web app** and as a **programmable OpenAI-compatible substrate** you can build other AI projects on top of. It sits between your client and your model backend — remembering conversations with provenance, retrieving relevant context over an absolute similarity floor, exposing real tools and MCP servers, and running durable multi-step agent jobs on disk.

Works with **local Ollama models** or **any hosted OpenAI-compatible provider** — OpenRouter, OpenAI, DeepSeek, Groq, Venice, and the 300+ providers in the [models.dev](https://models.dev) registry. Point any OpenAI SDK, Open WebUI, Pi, or custom script at it.

```text
   Web UI (/chat, /runs, /memory, ...)  or  any OpenAI-compatible client
                                  │
                                  ▼
                    ┌───────────────────────────┐
                    │        Mneme proxy        │
                    │  memory · tools · MCP     │
                    │  provenance · harness     │
                    └───────┬───────────┬───────┘
                            │           │
                            ▼           ▼
                      SQLite + FAISS    model backend
                      (memory DB)       Ollama / hosted API
```

---

## Try it in five minutes

You need Python 3 and either a hosted API key or a local Ollama server.

**1. Install** (on the machine that will run the proxy):

```bash
curl -sSL -o /tmp/install.sh https://raw.githubusercontent.com/flyersean/Mneme/main/scripts/install.sh \
  && MNEME_BRANCH=main bash /tmp/install.sh
```

The installer prompts `y/N` before each large download (Ollama, Chromium, Hound). Answer `n` to all three if you already have a hosted API key.

**2. Configure:**

```bash
curl -sSL -o /tmp/setup.py https://raw.githubusercontent.com/flyersean/Mneme/main/scripts/mneme_setup.py \
  && MNEME_BRANCH=main python3 /tmp/setup.py
```

The wizard sets your provider, API key, and models (chat, embedder, labeler), writes `mneme.yaml`, starts the proxy, and health-checks it.

**3. Open it:** <http://localhost:8080/chat>

Pick a chat model from the picker if you didn't set one, and start talking.

<details>
<summary>Other install options (non-interactive, macOS, custom path, remote GPU pod)</summary>

**Non-interactive** (installs all optional components without prompting):

```bash
curl -sSL https://raw.githubusercontent.com/flyersean/Mneme/main/scripts/install.sh \
  | MNEME_BRANCH=main MNEME_YES=1 bash
```

**macOS** (untested):

```bash
curl -sSL -o /tmp/install_mac.sh https://raw.githubusercontent.com/flyersean/Mneme/main/scripts/install_mac.sh \
  && MNEME_BRANCH=main bash /tmp/install_mac.sh
```

**Read before you run:** `git clone` the repo and run `./scripts/install.sh`.

**Custom install folder:** defaults to `~/mneme/repo`. To install elsewhere, `cd` into an empty directory and answer **y** when prompted, or set `MNEME_REPO_DIR=<path>`.

**Remote GPU pod:** run install + setup on the pod, then from your laptop:

```bash
curl -sSL -o /tmp/mneme_connect.py https://raw.githubusercontent.com/flyersean/Mneme/main/scripts/mneme_connect.py \
  && python3 /tmp/mneme_connect.py
```

This opens a stay-alive SSH tunnel and prints your local URLs.

</details>

### Starting and stopping

Each instance lives in its own directory and runs in the foreground (`Ctrl-C` to stop, re-run to restart):

```bash
cd ~/mneme/chunks/instances/8080 && mneme
```

You can also stop an instance from the dashboard's **Shut down this proxy** button.

---

## Why not just a chat-history database?

Three design choices separate Mneme from "save the transcript and paste it back":

- **Confidence-floored retrieval.** Mneme doesn't inject the nearest chunk just because it's the nearest. A memory must clear an absolute similarity threshold (`retrieval.inject_min_similarity`) to enter context — irrelevant recall is worse than no recall.
- **Provenance on every chunk.** Chunks are tagged as *observed* (user input, fetched pages, tool results) or *claim* (model output). Model-generated content is re-injected as `[UNVERIFIED]` so a saved hallucination cannot quietly bootstrap itself into fact.
- **Correctable memory & belief evolution.** Any chunk can be flagged or removed (reversibly, with an audit log), and belief supersession is evaluated by a dedicated classifier. Models can *flag* suspect memories; only you can remove them.

---

## What you get

| Capability | What it does |
|---|---|
| **Memory** | Topic-aware chunking, LLM topic labeling, FAISS vector search gated by an absolute similarity floor, recency-weighted scoring, full-page chunking for fetched URLs, and self-healing embeddings across machines/embedders. |
| **Tools** | `search_memory`, `read_file`, `bash`, `write`, `edit_file`, `fetch_url` (with optional JS rendering), `web_search`, `read_image`, config introspection, harness control, skills — each individually toggleable in config. Read-only tools run in parallel. |
| **Agent harness** | Durable multi-step runs with an ICM-style project folder on disk, numbered stage folders, verification gates, pause/resume/retry/replan, checkpoints, an append-only event log, and a cron-style job scheduler. |
| **Skills library** | Versioned `SKILL.md` playbooks auto-injected when relevant (`skills/`), manageable at runtime via UI or tool calls. |
| **MCP client** | Connect any stdio or HTTP MCP server; tools hot-add without restarting the proxy. |
| **Provenance grading** | Grades model honesty rather than lucky guesses — citing real sources or admitting uncertainty passes; fabricated citations fail. |
| **Vision** | Images pass through to vision-capable backends and are archived in memory alongside text. |
| **Web UI** | Full browser interface (chat, dashboard, memory, prompts, runs, skills & tools, inspector, strategies, extensions, templates, Ollama, tokens, users) with light/dark/custom themes. |
| **Extensions** | Separate HTTP services governed by a versioned Extension API contract — including the **Canvas IDE**, **Swarms**, **Browser automation**, Pi bridge, and gateways. |

### The web UI

| URL | Page |
|---|---|
| `/` | **Dashboard** — live model/chunk status and links to every page |
| `/chat` | **Chat UI** — main workspace with live model badge, slash-commands, file browser, model switcher, and capped DOM history |
| `/memory` | **Memory management** — search, filter, flag, and reversibly remove stored chunks |
| `/instructions` | **Prompt editor** — inspect and edit every injected prompt inline |
| `/runs/ui` | **Agent harness** — runs, stages, events, skills, profiles, approvals, scheduled jobs |
| `/skills/ui` | **Skills & Tools** — manage versioned skills plus a dedicated **Tools** tab covering built-in tools (live on/off toggles), model-saved registry tools, unregistered session scripts in `tools.dir`, and live MCP tools |
| `/inspector` | **Inspector** — workspace file browser and tabbed artifact viewer/editor with live auto-reload, Markdown preview, inline image viewer (Fit/100%/SVG source), and embedded PDF viewer (`/swarmonitor` redirects here) |
| `/strategies/ui` | **Strategy layer** — inspect learned strategies from past sessions |
| `/extensions` | **Extensions** — discover, configure, start, and stop HTTP extensions |
| `/templates` | **Model templates** — reusable sampling presets and Modelfiles |
| `/ollama` | **Ollama** — browse and pull local models |
| `/tokens` | **API tokens** — mint, list, and revoke tokens for scripts and extensions |
| `/users` | **Accounts** (admin only) — manage accounts and reset passwords |

---

## Built-in tools & shipped skills

### Default tools (40 built-in)

Every tool can be toggled individually in `mneme.yaml` (`tools.<name>: true|false`), and read-only tools execute in parallel. External MCP tools hot-add alongside these at runtime.

| Category | Tools |
|---|---|
| **Memory & curation** | `search_memory`, `read_chunk`, `list_chunks`, `mneme_health`, `flag_bad_memory`, `clear_bad_memory_flag`, `remove_memory` *(curation tools depend on `curation.*` authority)* |
| **Files, shell & clock** | `read_file`, `read_image`, `write`, `edit_file`, `bash`, `get_time` |
| **Web research** | `web_search`, `fetch_url` *(with optional headless-browser JS rendering)* |
| **Config & introspection** | `list_config_keys`, `describe_setting`, `describe_memory_format` |
| **Harness & scheduling** | `start_run`, `inspect_run`, `pause_run`, `resume_run`, `retry_run`, `replan_run`, `note_run`, `cancel_run`, `delete_runs`, `schedule_job` |
| **Skills management** | `search_skills`, `create_skill`, `edit_skill`, `delete_skill`, `restore_skill`, `export_skill` |
| **Saved tool registry** | `list_tools`, `read_tool`, `save_tool` |
| **Proxy & model control** | `delete_proxy`, `swap_model` *(opt-in)*, `swap_slot` *(opt-in)* |

### Shipped skills (`skills/`, 19 playbooks)

Skills are versioned `SKILL.md` procedures auto-injected when relevant to the current task:

- **Mneme & automation (6):** `browser-use`, `proxy-delegation`, `swarm-creation`, `skill-creator`, `find-and-install-skills`, `youtube-transcript`
- **Planning & orchestration (6):** `brainstorming`, `writing-plans`, `executing-plans`, `subagent-driven-development`, `dispatching-parallel-agents`, `writing-skills`
- **Engineering & git discipline (7):** `systematic-debugging`, `test-driven-development`, `verification-before-completion`, `requesting-code-review`, `receiving-code-review`, `using-git-worktrees`, `finishing-a-development-branch`

---

## The agent harness

A **run** is a multi-step goal that outlives a single chat turn. The harness — not the model — owns its state: plans, tasks, steps, tool calls, artifacts, checkpoints, and an append-only event log live in `harness.db`. Each step only completes after the harness verifies it.

### Per-run project workspace (ICM layout)

Every run gets its own self-contained project folder on disk with numbered stage folders and verification gates. During a run, `bash`, `write`, and `edit_file` are automatically scoped to that run's `workspace/` directory:

```text
<runs_root>/<run_id>/
├── PROJECT.md            # High-level index: goal, folder map, and stage table
├── _shared/              # Stable references (specs, schemas, templates) — untouched by retries
├── input/                # Files handed to the run
├── workspace/            # Working project directory (cwd for bash/write/edit_file)
├── stages/               # Numbered stage folders per planned task
│   └── 01_<slug>/
│       ├── CONTEXT.md    # Scoped task contract: goal, inputs, instructions, verify rules
│       ├── output/       # Stage deliverables
│       └── check.md      # Verification gate result (PASS or FAIL: <reason>)
├── artifacts/            # Final deliverables produced by the run
├── logs/                 # Run-specific logs
└── checkpoints/          # Human-readable mirror of ledger checkpoints
```

### Driving runs via HTTP or chat

```bash
curl -s localhost:8080/runs -H 'Content-Type: application/json' -d \
  '{"goal": "Find the latest Python release and write it to notes.txt",
    "tasks": ["Find the latest stable Python version", "Write it to notes.txt"],
    "budget": {"max_steps": 10, "max_failures": 2}}'

curl -s localhost:8080/runs/<run_id>          # status, tasks, steps, artifacts
```

Chat commands (intercepted by the proxy; never sent to the model):

```text
/run <goal>              start a structured (planner/verify) run
/run --free <goal>       start a free-form goal session (model drives)
/runs [status]           list runs
/status [run]            status (default: last)
/plan <run>              current plan
/tasks <run>             tasks + state
/log <run> [n]           last n events
/files <run>             artifacts
/pause|/resume|/cancel|/retry <run>
/replan <run> [reason]   replan the remaining work
/note <run> <text>       steer the next step without a full replan
/approve <run> [note]    approve a waiting task
/reject <run> [reason]   reject a waiting task
/skills [query]  /tools  /profiles  /strategies  /memory <query>
/evolution [status]      self-improvement proposals
/jobs  /config  /models  /metrics  /help
```

Full guide: [`docs/harness/USER_GUIDE.md`](docs/harness/USER_GUIDE.md) · spec: [`docs/harness/SPEC.md`](docs/harness/SPEC.md).

---

## Extensions

Extensions are **separate processes that talk to a Mneme proxy over HTTP only** — they never import proxy internals or touch its database. A versioned v1 contract is documented in [`docs/EXTENSION_API.md`](docs/EXTENSION_API.md) with a working reference service in [`extensions/example-echo/`](extensions/example-echo/). Drop an `extension.yaml` manifest in an extension directory to manage it from `/extensions`.

### Canvas IDE (`extensions/canvas/`)

A full web-based code editor and AI workbench backed by your Mneme proxy (runs standalone, default port `9090`):

- **Modern IDE interface** — midnight + aurora dark theme and full light theme, 43 inline SVG icons, file-type aware explorer, live HTML/asset preview, Python runner, and version history.
- **Project Workspace & scaffolding** — switch to any folder on disk or create a new project directory from the top-bar workspace picker, optionally seed it with non-destructive starter templates (**Web App**, **Python App**, **Full-Stack**), and scaffold nested multi-file structures in one shot from a path list or ASCII tree.
- **Console error capture & Problems panel** — preview iframes automatically capture `console.error/warn/log`, `window.onerror`, and unhandled promise rejections (and Python runs parse tracebacks) into a clickable Problems panel with line jumps and deduplicated counts.
- **High-contrast editor diagnostics** — error and warning lines highlight cleanly in CodeMirror without washing out syntax colors.
- **Context-aware Fix bugs & split-screen diff** — **Fix bugs** and **Fix errors** pass captured runtime errors straight to the model; after any AI edit, an optional side-by-side split-screen diff lets you inspect changed lines and **Keep**, **Revert**, or **Close**.
- **Multi-file AI chat** — chat responses using ```` ```file:<path> ```` blocks can create or update multiple files across the active project root, and live preview serves relative assets from that root.

### Swarms (`extensions/swarm/`)

A declarative multi-agent workflow engine driven by `swarm_config.yaml`. Define steps, models, directories to read/write, branching (`goto` / `if`), retries, and parallel fan-out; agents communicate cleanly through files on disk (a shared blackboard) using either the serial (`swarm_orchestrator.py`) or parallel (`swarm_p_orchestrator.py`) orchestrator. See [`extensions/swarm/README.md`](extensions/swarm/README.md) and [`extensions/swarm/SWARM_REFERENCE.md`](extensions/swarm/SWARM_REFERENCE.md).

### Browser automation (`extensions/browser/` + `skills/browser-use/`)

Two-tier headless/headed browser automation without adding tool-schema bloat to the proxy:

- **Tier 1 (`agent-browser` CLI + skill):** uses Vercel Labs' `agent-browser` CLI over CDP via Mneme's existing `bash` tool with compact accessibility-tree refs (`@e1`, `@e2`, …) and `read_image` for screenshots. Auto-injected only when needed via `skills/browser-use/SKILL.md`.
- **Tier 2 (`browse_task.py`):** optional autonomous Python sub-agent (`browser-use`) pointed at a Mneme proxy `/v1` endpoint to delegate long multi-page web tasks cleanly.

### Other shipped extensions

- **`extensions/gateways/`** — terminal and Telegram chat gateways.
- **`extensions/pi/`** — bridge for the Pi coding agent.
- **`extensions/mind-inject/`** — external context/mind injection bridge.
- **`extensions/restart-resume/`** — restart-and-resume helper for long-running sessions.
- **`extensions/example-echo/`** — minimal reference extension implementing the v1 Extension API contract.

See [`extensions/README.md`](extensions/README.md) for setup details.

---

## Models & seamless model swapping

Mneme runs four model roles against one shared memory store:

- **Chat** — answers you and calls tools. Any OpenAI-compatible model.
- **Embedder** — turns text into vectors (**1024-dim** recommended; sets the similarity scale).
- **Labeler** — tags topics on every turn (must be **non-thinking** so it doesn't stall saving).
- **Decision (classifier)** — answers *typed* yes/no (`noul`), multiple-choice (`choice`), and rubric (`score`) questions with calibrated probabilities via OpenRouter's Decisions API (default `typesafe/jev-1.13`). Powers the harness judge, tool-safety gate, strategy routing, and **belief evolution supersession**. Also exposed to extensions at `POST /decide`.

### Automatic provider & reasoning compatibility

Swapping models works out of the box without hand-tuning payloads:

- **Live `models.dev` metadata:** `proxy/mneme/models_dev.py` automatically fetches and caches `https://models.dev/api.json` (24-hour TTL) so provider base URLs, context limits, and reasoning capabilities stay current.
- **Native reasoning defaults:** `sampling.reasoning_enabled` defaults to **auto** (unset), letting each provider/model use its native default unless you explicitly override `sampling.reasoning_enabled` or `sampling.reasoning_effort` in `mneme.yaml`.
- **Mandatory-reasoning self-heal:** if an explicit disable flag hits a provider HTTP 400 on a model that mandates reasoning (e.g., `minimax/minimax-m4`, `glm`, `deepseek-pro`), Mneme automatically strips the flag, remembers that model at runtime, and retries once.
- **Immutable-base model swaps & optional templates:** switching models or slots cleanly resets transient overrides back to base defaults; optional presets live in [`model_templates.yaml`](model_templates.yaml) (see [`docs/model-switching.md`](docs/model-switching.md)).

---

## Configuration

Everything lives in `~/mneme/chunks/instances/<port>/mneme.yaml` plus environment variables (**env var > config file > default**). Most settings **hot-reload** on the next request; startup-only settings (models, harness, tool enable flags) require a restart.

Agents inside Mneme can inspect the live running config directly via `list_config_keys` and `describe_setting` so they check existing settings instead of duplicating behavior in code.

### Key settings

| Setting | Default | What it does |
|---|---|---|
| `backend.provider` | `openrouter` | Active provider — any `models.dev` provider resolves base URL + key automatically |
| `providers.<name>.model` | *(blank)* | Chat model |
| `providers.<name>.embed_model` | `qwen/qwen3-embedding-8b` | Embedding model (1024-dim) |
| `providers.<name>.label_model` | `meta-llama/llama-3.1-8b-instruct` | Topic labeler (must be non-thinking) |
| `sampling.reasoning_enabled` | *(auto)* | Leave unset for model default; set `1`/`0` or `sampling.reasoning_effort` to override |
| `retrieval.inject_min_similarity` | `0.45` | Minimum similarity floor for memory injection (tune per embedder) |
| `storage.memory_enabled` | `true` | Master switch for memory |
| `storage.inject_enabled` | `true` | `false` = save & search only (no auto-injection) |
| `tools.bash` / `tools.write` / `tools.edit_file` | per profile | Individual on/off flags for every tool |
| `caps.chat_ui_max_messages` | `0` (unlimited) | Cap rendered DOM messages in `/chat` for smooth long sessions |
| `harness.enabled` | `true` | Enable the durable agent harness |
| `runtime.hot_reload` | `true` | `false` locks config and prompts until restart |
| `agent.profile` | *(none)* | Provisioning preset: `coding`, `research`, `conversational`, `story`, `ops` |

> **Tune `inject_min_similarity` per embedder:** every embedding model has its own similarity curve. Reference points: `qwen3-embedding-8b` ~`0.45`, `voyage-4-lite` ~`0.62`, `snowflake-arctic-embed2` ~`0.45`. Keep `strategy_min_similarity` below it.

Full reference: [`mneme.yaml.example`](mneme.yaml.example).

### Agent profiles

`agent.profile` sets a starting posture (defaults only — explicit settings in `mneme.yaml` always win):

| Profile | Mode | Harness | Network | Best for |
|---|---|---|---|---|
| `coding` | coding | on | on | Building, editing, and verifying code |
| `research` | conversational | off | on | Reading, fetching, citing reports |
| `conversational` | conversational | off | on | General chat without coding priming |
| `story` | conversational | off | off | Long-form writing without citation reflex |
| `ops` | coding | on | on | Inspecting and operating systems |

Set with `python3 scripts/mneme_setup.py --profile research` or in `mneme.yaml`.

---

## API

Mneme exposes an OpenAI-compatible API alongside memory, harness, and management endpoints:

| Method | Path | Description |
|---|---|---|
| POST | `/v1/chat/completions` | OpenAI-compatible chat (memory, tools, grading handled proxy-side) |
| GET | `/v1/models`, `/models` | List available models |
| POST | `/search` | Direct semantic/keyword memory search |
| POST | `/decide` | Typed probabilistic decisions via the classifier layer |
| GET | `/health`, `/status` | Health, active backend model, chunk counts, backend connectivity |
| GET | `/list`, `/detail/<chunk_id>` | Browse stored memory chunks |
| POST | `/memory/chunks/<id>/remove`, `/bad` | Reversible memory curation (logged at `GET /memory/log`) |
| GET/POST | `/instructions` | Read or edit injected prompts |
| GET/POST/PUT/DELETE | `/conversations`, `/conversations/<id>` | Persistent chat threads |
| POST/GET | `/runs`, `/runs/<id>` | Create, list, and inspect harness runs |
| GET/POST | `/jobs`, `/jobs/<id>` | Scheduled recurring or one-shot jobs |
| GET/POST/DELETE | `/mcp/servers[/<name>]` | Hot-manage MCP servers |
| POST | `/shutdown` | Gracefully stop the proxy |

Full endpoint contract: [`docs/EXTENSION_API.md`](docs/EXTENSION_API.md) and [`AGENTS.md`](AGENTS.md).

---

## Security — read this first

**Mneme is for local or otherwise trusted environments.** When tools are enabled, a model can run `bash`, read/write/edit files, and call MCP servers on the host. **None of this is sandboxed.**

- **Keep auth and localhost binding tight:** the proxy binds to `127.0.0.1` by default, and auth is off until you create the first user. Opening the UI redirects to a localhost-only first-run account setup (admin username + password); after that, sign in at `/login` or authenticate scripts with `Authorization: Bearer <token>` (or `?token=`). Use `MNEME_BIND=0.0.0.0` only deliberately.
- **Remote access:** use an SSH tunnel (`scripts/mneme_connect.py`), a VPN, or `proxy/gateway.py` (reverse proxy fronting multiple instances behind one `mneme_users.yaml`).
- **Self-editing agents:** set `runtime.hot_reload: false` so an agent cannot modify its own live instructions or config.
- **Shared databases:** if multiple proxies point at the same `storage.db_path`, keep the same embedder everywhere and understand that any user authorized on either proxy can read/write that shared SQLite memory store. Don't archive secrets in chat.

---

## Repository layout

| Path | What it is |
|---|---|
| `proxy/` | `mneme_proxy.py`, `gateway.py`, static UI pages, and `mneme/` modules (tools, curation, decisions, models_dev, templates, auth, config introspection) |
| `proxy/mneme/harness/` | Run engine, ICM project workspace manager, SQLite ledger, scheduler, skills, profiles, evolution |
| `extensions/` | HTTP extensions: `canvas/`, `swarm/`, `browser/`, `gateways/`, `pi/`, `mind-inject/`, `restart-resume/`, `example-echo/` |
| `skills/` | Shipped `SKILL.md` playbooks (including `browser-use`, `swarm-creation`, `proxy-delegation`, `skill-creator`, coding workflows) |
| `scripts/` | `install.sh`, `install_mac.sh`, `mneme`, `mneme_setup.py`, `mneme_connect.py`, `create_instance.py` |
| `docs/` | Extension API contract, harness user guide & spec, agent architecture reference, model switching notes, and [`IDEAS.md`](docs/IDEAS.md) — things to try that are hard to do anywhere else |
| `AGENTS.md` | Repo guide written specifically for AI coding agents |
| `mneme.yaml.example` | Annotated configuration reference |
| `model_templates.yaml` | Optional model presets |

---

## Branch & License

Everything lives on `main` — subsystems that used to be separate branches are plain config flags (`storage.memory_only: true`, `harness.enabled: false`).

Licensed under the **MIT License** — see [LICENSE](LICENSE).
