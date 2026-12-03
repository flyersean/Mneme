# Mneme

**Persistent memory, tools, and a durable agent harness for any OpenAI-compatible model.**

> ⚠️ **Experimental / pre-1.0 — under active development.** Built iteratively with AI, reviewed by a human.

Mneme is a proxy that sits between your app and a model backend. It remembers what was
said, retrieves the right parts back later, gives the model real tools, and can run
long multi-step jobs that outlive a single chat turn.

Works with **local Ollama models** or **any hosted OpenAI-compatible provider** —
OpenRouter, OpenAI, DeepSeek, Groq, and the 200+ providers in the
[models.dev](https://models.dev) registry. Point Pi, Open WebUI, a script, or any
OpenAI-compatible client at it.

```text
      any OpenAI-compatible client
                   │
                   ▼
        ┌────────────────────────┐
        │      Mneme proxy       │
        │  memory · tools · MCP  │
        │  provenance · harness  │
        └───────┬────────┬───────┘
                │        │
                ▼        ▼
          SQLite + FAISS   model backend
          (memory DB)      Ollama / hosted API
```

---

## Try it in five minutes

You need Python 3 and a model backend. If you don't have one, the installer can set up
Ollama locally.

**1. Install** (on the machine that will run the proxy):

```bash
curl -sSL -o /tmp/install.sh https://raw.githubusercontent.com/flyersean/Mneme/main/scripts/install.sh \
  && MNEME_BRANCH=main bash /tmp/install.sh
```

It asks `y/N` before each large download (Ollama, Chromium, Hound). Answer `n` to all
three if you already have a hosted API key — the proxy needs none of them.

**2. Configure:**

```bash
curl -sSL -o /tmp/setup.py https://raw.githubusercontent.com/flyersean/Mneme/main/scripts/mneme_setup.py \
  && MNEME_BRANCH=main python3 /tmp/setup.py
```

A wizard asks for your provider, API key, and model for each of the three model roles
(chat, embedder, labeler), then writes the config, starts the proxy, and health-checks it.

**3. Open it:** <http://localhost:8080/chat>

Pick a chat model from the picker if you didn't set one. That's it — start talking, and
Mneme starts remembering.

<details>
<summary>Other ways to install</summary>

**Non-interactive** (installs all optional components without prompting):

```bash
curl -sSL https://raw.githubusercontent.com/flyersean/Mneme/main/scripts/install.sh \
  | MNEME_BRANCH=main MNEME_YES=1 bash
```

**macOS** (⚠ untested — no Mac was available to verify):

```bash
curl -sSL -o /tmp/install_mac.sh https://raw.githubusercontent.com/flyersean/Mneme/main/scripts/install_mac.sh \
  && MNEME_BRANCH=main bash /tmp/install_mac.sh
```

**Read before you run:** `git clone` the repo and run `./scripts/install.sh`.

**Install somewhere else:** the code goes to `~/mneme/repo` by default. To use a
different folder, `cd` into an empty directory and answer **y** to the installer's
"Install into the current directory instead?" prompt (or set `MNEME_REPO_DIR=<path>`).

**Remote GPU pod:** run the installer and setup on the pod, then from your laptop:

```bash
curl -sSL -o /tmp/mneme_connect.py https://raw.githubusercontent.com/flyersean/Mneme/main/scripts/mneme_connect.py \
  && python3 /tmp/mneme_connect.py
```

That opens a stay-alive SSH tunnel and prints the local URLs.

</details>

### Starting and stopping

The installer puts a `mneme` command on your PATH. Each instance lives in its own
directory and runs in the foreground (Ctrl-C to stop; re-running restarts it cleanly):

```bash
cd ~/mneme/chunks/instances/8080 && mneme
```

You can also use the dashboard's **Shut down this proxy** button.

---

## Why not just a chat-history database?

Three decisions separate Mneme from "store the transcript, paste it back":

**Retrieval has a confidence floor.** Mneme doesn't inject the nearest memory just
because it's the nearest. A chunk must clear an absolute similarity threshold to be used
at all — irrelevant context is worse than no context.

**Memory carries provenance, not just content.** Every chunk is tagged *observed* (user
input, a fetched page, a tool result) or *claim* (model output). Model-generated content
is re-injected with an `[UNVERIFIED]` marker so the model can't quietly re-assert its own
earlier output as fact — which is how a hallucination, once saved, becomes permanent.

**Bad memories are correctable.** Any chunk can be flagged or taken out of circulation,
with every action in an audit log. A model can *propose* that a chunk is wrong; only you
can act on it.

---

## What you get

| Feature | What it does |
|---|---|
| **Memory** | Topic-aware chunking, LLM labeling, FAISS vector search gated by an absolute similarity floor, recency-weighted scoring, full-page chunking for fetched URLs. Embeddings self-heal across machines and embedders. |
| **Tools** | `search_memory`, `read_file`, `fetch_url` (with JS rendering), `web_search`, `bash`, `write` — each with an on/off flag. Read-only tools run in parallel. |
| **Agent harness** | Durable multi-step runs that survive restarts: planning, verification, pause/resume/retry, checkpoints, an append-only event log, and a cron-style job scheduler. |
| **MCP client** | Install any tool by pointing at an MCP server (stdio or HTTP). Tools hot-add with no restart. |
| **Provenance grading** | The model's sources are graded on *honesty*, not correctness — "I don't know" beats fabrication; fabricated citations fail. |
| **Vision** | Images pass through to vision-capable backends and are remembered like articles. |
| **Swarms** | A declarative multi-agent workflow engine — see [Swarms](#swarms). |
| **Extensions** | Separate HTTP programs: swarm, Pi bridge, terminal/Telegram gateways, canvas, mind-inject. |
| **Web UI** | Dashboard, chat, memory browser, prompt editor, runs, strategies, extensions, tokens, users. Light/dark/custom themes. |

### The web UI

| URL | Page |
|---|---|
| `/` | **Dashboard** — live status (model, chunk count) + links to every page |
| `/chat` | **Chat UI** — the main interface: chat, slash-commands, file browser, model switcher |
| `/memory` | **Memory management** — review, filter, flag and remove stored chunks (reversible) |
| `/instructions` | **Prompt editor** — every injected prompt, editable inline |
| `/runs` | **Agent harness** — runs, events, skills, profiles, approvals, scheduled jobs |
| `/strategies` | **Strategy layer** — the self-improving memory's learned strategies |
| `/extensions` | **Extensions** — discover, configure, run and stop HTTP extensions |
| `/templates` | **Model templates** — known-good settings and Modelfiles |
| `/ollama` | **Ollama** — browse and pull local models |
| `/tokens` | **API tokens** — mint, list, and revoke tokens for agents and extensions |
| `/users` | **Accounts** (admin only) — add and remove accounts, reset passwords |

The UI is responsive down to phone width. The mobile layout is newer and still rough
around the edges; desktop is the polished reference.

---

## The agent harness

A **run** is a goal that outlives a single chat turn. The harness — not the model — owns
its state: tasks, steps, tool calls, artifacts, checkpoints and an append-only event log
live in `harness.db`. Each step is an ordinary Mneme turn, and only counts as done when
the harness verifies it.

```bash
curl -s localhost:8080/runs -H 'Content-Type: application/json' -d \
  '{"goal": "Find the latest Python release and write it to notes.txt",
    "tasks": ["Find the latest stable Python version", "Write it to notes.txt"],
    "budget": {"max_steps": 10, "max_failures": 2}}'

curl -s localhost:8080/runs/<run_id>          # status, tasks, steps, artifacts
```

Or drive it from chat — these commands are typed by **you** and never seen by the model:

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

Full guide: [`docs/harness/USER_GUIDE.md`](docs/harness/USER_GUIDE.md) ·
spec: [`docs/harness/SPEC.md`](docs/harness/SPEC.md).

---

## Swarms

`extensions/swarm` is a declarative agent-workflow engine. You describe a workflow in
`swarm_config.yaml` — which agents run, what each reads, where it writes, how it branches,
retries and parallelizes — and the orchestrator drives it. Agents communicate through
files on disk (a shared blackboard) rather than by negotiating with each other.

It exists to test one hypothesis, honestly stated: *can several small locally-runnable
models, given memory, tools, roles and a structured workflow, do work that would normally
need one large model?* **That has not been demonstrated quantitatively yet**, and the
system is sensitive to configuration — some combinations work well, some don't work at
all. Tuning is part of using it.

See [`extensions/swarm/README.md`](extensions/swarm/README.md) and
[`SWARM_REFERENCE.md`](extensions/swarm/SWARM_REFERENCE.md).

---

## Configuration

Everything lives in one file — `~/mneme/chunks/instances/<port>/mneme.yaml` — plus a few
env vars. Precedence: **env var > config file > default**. The proxy logs a `[CONFIG]`
line at startup showing the final value of every setting.

Most settings **hot-reload** on the next request; the ones that can't (models, the
harness, tool enablement) need a restart. An agent running inside Mneme can ask the live
process directly with the `list_config_keys` and `describe_setting` tools, so it checks
the config surface instead of coding a feature that already exists as a setting.

### The settings that matter most

| Setting | Default | What it does |
|---|---|---|
| `backend.provider` | `openrouter` | which `providers:` entry to use — any models.dev provider resolves base URL + key automatically |
| `providers.<name>.model` | *(blank)* | chat model |
| `providers.<name>.embed_model` | `qwen/qwen3-embedding-8b` | embedding model — must be **1024-dim** |
| `providers.<name>.label_model` | `meta-llama/llama-3.2-3b-instruct` | topic labeling — must be **non-thinking** |
| `retrieval.inject_min_similarity` | `0.45` | **the main knob** — minimum similarity for a memory to be injected |
| `storage.memory_enabled` | `true` | master switch — `false` disables all memory |
| `storage.inject_enabled` | `true` | `false` = save-only (no auto-injection; saving + search still work) |
| `harness.enabled` | `true` | the agent harness (runs) |
| `runtime.hot_reload` | `true` | `false` = lock config and prompts until restart |
| `agent.profile` | *(none)* | provisioning preset: `coding`, `research`, `conversational`, `story`, `ops` |

Full reference: [`mneme.yaml.example`](mneme.yaml.example) — every key, annotated.

### Tune `inject_min_similarity` per embedder

This is the one setting you must not copy blindly — every embedding model has its own
similarity scale. Reference points: `qwen3-embedding-8b` noise ~0.39 → use ~0.45;
`voyage-4-lite` → ~0.62; `snowflake-arctic-embed2` → ~0.45.
`strategy_min_similarity` must stay below it.

### Agent profiles

`agent.profile` picks a starting posture for an instance — it supplies **defaults only**,
so anything you set explicitly in `mneme.yaml` wins:

| Profile | Mode | Harness | Network | For |
|---|---|---|---|---|
| `coding` | coding | on | on | building and verifying things (the default posture) |
| `research` | conversational | off | on | reading, fetching, citing — the deliverable is a report |
| `conversational` | conversational | off | on | a chat instance, no coding priming |
| `story` | conversational | off | off | long-form writing, no citation reflex |
| `ops` | coding | on | on | operating and inspecting, no code authoring |

Set it at install time with `python3 scripts/mneme_setup.py --profile research`, or in
`mneme.yaml`. It is resolved once at boot; switching it live changes the prompt but not
the harness default.

---

## Models

Mneme runs four model roles against one shared memory store:

- **Chat** — answers you. Any OpenAI-compatible model; pick for capability.
- **Embedder** — turns text into vectors. Must be **1024-dim**; it also fixes the
  similarity scale (see `inject_min_similarity` above).
- **Labeler** — tags topics on every turn. Must be **non-thinking** (a thinking labeler
  stalls the pipeline).
- **Decision (classifier)** — answers *typed* yes/no / multiple-choice / rubric questions
  with calibrated probabilities instead of generating text. Powers the harness judge, the
  tool-safety gate, and routing.

**Thinking models** (Gemma 3/4, etc.) are handled for you: reasoning is **off by
default** (`think: false`), so the model answers directly. If a model hangs or times out,
suspect the proxy's config before the model. Opt back in with `MNEME_REASONING_ENABLED=1`.

**Model templates** package known-good settings (sampling, thinking mode, output caps,
per-model overrides, optional corrected Modelfiles) — but they're **optional**. A model
switch clears any active template and falls back to built-in defaults. See
[`model_templates.yaml`](model_templates.yaml) and
[docs/model-switching.md](docs/model-switching.md).

### Decision models (classifier layer)

A small **decision layer** runs *typed* decisions instead of ad-hoc LLM calls with
PASS/FAIL regexes. Dedicated classifier models (the System One family — Jev,
gpt-6-luna-decisions, …) do **not** generate text; they answer questions about a `state`
and return **calibrated probabilities**:

| Type | Question | Answer |
|---|---|---|
| `noul` | "Is this a bug report?" | yes/no probability (0.0–1.0) |
| `choice` | "Which category?" | one option + a probability per option |
| `score` | "Where on this rubric?" | probability-weighted position |

Used for the **harness judge** (verification, plan approval, drift checks), the
**tool-safety gate** before destructive actions, and **routing/grading** for the strategy
layer. These call OpenRouter's Decisions API, not chat-completions — output tokens are
free, a round-trip is ~130–160 ms. The default model is `typesafe/jev-1.13`; the key comes
from `MNEME_DECISION_API_KEY` (falls back to `OPENROUTER_API_KEY`).

Extensions use it without importing Mneme via **`POST /decide`**
(`{state, questions, model?}` → calibrated answers).

The **labeler** is deliberately *not* a decision model: memory labels are open-vocabulary
*generation*, which a fixed option set can't produce.

---

## API

Mneme speaks the OpenAI chat-completions API, so most clients work by changing the base URL.

| Method | Path | Description |
|---|---|---|
| POST | `/v1/chat/completions` | OpenAI-compatible chat (memory, tools, grading all happen proxy-side) |
| POST | `/search` | Direct memory retrieval without a generation |
| GET | `/health` | `{"status": "ok", "backend": "<real chat model>", "model": "text-mneme:<N>k", "chunks": N}` |
| GET | `/status` | chat / embedder / labeler connectivity (feeds the header status dots) |
| GET | `/list`, `/detail/<chunk_id>` | Browse stored memory |
| POST | `/memory/chunks/<id>/remove`, `/bad` | Curation — set the removed/bad flags (reversible) |
| GET | `/memory/log` | Audit log of curation actions |
| GET/POST | `/instructions` | Read/edit the injected prompts |
| GET/POST/PUT/DELETE | `/conversations`, `/conversations/<id>` | Persistent chat history |
| POST | `/runs`, GET `/runs`, `/runs/<id>` | Create / list / inspect agent runs |
| GET/POST | `/jobs`, GET `/jobs/<id>` | Scheduled jobs (recurring or one-shot) |
| POST | `/jobs/<id>/trigger`, `/enable`, `/disable`, `/delete` | Run a job now, re-enable, pause, delete |
| GET | `/models`, `/v1/models` | List models |
| GET | `/mcp/servers`, POST/DELETE `/mcp/servers[/<name>]` | MCP server management |
| POST | `/shutdown` | Shut down this proxy |

> **Note:** the `model` field in `/health` is `text-mneme:<N>k` — a fake
> Hermes-compatibility id whose suffix is the context-window size in thousands of tokens
> (e.g. `195k` ≈ 200k). It is not a real model; the model the proxy actually serves is the
> `backend` field.

The full endpoint list lives in [`AGENTS.md`](AGENTS.md).

---

## Security — read this first

**Mneme is for local or otherwise trusted environments.** It's a tool proxy, not a
hardened service. When enabled, it can expose capabilities equivalent to giving a model a
shell on the host — `bash`, `write`, `read_file`, configured MCP servers, and
model-directed tool use. **None of this is sandboxed.**

**Auth is off until you create a user, and the proxy binds to `127.0.0.1` by default —
keep both that way.** Multi-user auth comes from one static `mneme_users.yaml` (in
`~/mneme/gateway/` by default) that both the proxy and the gateway enforce. On first use,
opening the proxy redirects to a **create-account** page (username + password, no email);
after that you sign in at `/login`. Scripts and agents authenticate with a user's token
(`Authorization: Bearer <token>` or `?token=<token>`), or add users from the CLI with
`python3 proxy/mneme/auth.py adduser`. Until a user exists, the API is open.

For remote access, use an SSH tunnel (`mneme_connect.py` does this), a VPN, or the gateway
(`proxy/gateway.py`), which fronts every instance on one port. Binding the proxy itself
wider is a deliberate opt-out:

```bash
MNEME_BIND=0.0.0.0   # reachable from the network; starts with a warning
```

**Accounts: one admin, then as many users as you need.** The first account you create is
the admin; only it can add or revoke other accounts (via `/users` or the CLI `deluser` /
`resetpw`). Every account gets a `/tokens` page to mint, list, and revoke API tokens.
Deleting an account revokes all of its tokens immediately. Account creation is
localhost-only, so the first-run page can't be claimed by a remote client even if the port
is later exposed.

**Multiple proxies sharing a database.** Users are global (one `mneme_users.yaml`), but
each proxy's memory DB is separate by default. If you point two proxies at the *same*
`storage.db_path`, anyone who can authenticate to either can read and write that shared
memory — the DB has no access control of its own. Keep one users file per shared DB, or
keep the DBs separate.

**Running a self-editing agent? Lock the config** so it can't rewrite its own instructions
on a live proxy:

```yaml
runtime:
  hot_reload: false
```

**What Mneme does *not* protect against:** memory is retrievable by anything that can
reach the proxy, and the memory DB is a plain SQLite file. Don't put secrets in
conversations you intend to archive. Provenance grading and the similarity floor reduce
the risk of a bad memory being treated as fact — they aren't a security boundary.

---

## Extensions, gateway, multiple instances

- **Extensions** — separate programs that talk to the proxy over HTTP (never import it).
  `extensions/` ships the `swarm` engine, a Pi coding-agent bridge, terminal/Telegram
  gateways, `canvas`, `mind-inject`, and `restart-resume`. An optional `extension.yaml`
  manifest makes an extension manageable from the `/extensions` page. See
  [`extensions/README.md`](extensions/README.md).
- **Gateway** — `proxy/gateway.py` is an optional reverse proxy that fronts every instance
  on one port and enforces the same multi-user auth: a static `mneme_users.yaml`,
  accepting a Bearer token, HTTP Basic, `?token=`, or a `mneme_token` cookie.
- **Multiple instances** — several proxies can share one memory DB, each on its own port
  with its own chat model. Rule: **same embedder everywhere** (vectors live in one
  semantic space), and cross-machine sharing needs a real shared filesystem (NFSv4+).

---

## Testing

Deterministic tests — no live model or network. A scripted model stands in, against the
real SQLite/FAISS paths:

```bash
python3 tests/test_tool_loop.py                    # tool loop, retrieval, provenance
for t in tests/test_*.py; do python3 "$t"; done    # full suite (49 files, ~600 tests)
```

---

## Repository layout

| Path | What it is |
|---|---|
| `proxy/` | The proxy — `mneme_proxy.py` + the `mneme/` modules (tools, curation, templates, models_dev, chat commands, auth, config introspection) |
| `proxy/mneme/harness/` | The run engine, ledger, scheduler, skills, profiles, evolution |
| `scripts/` | `install.sh`, `install_mac.sh`, `mneme` (start an instance), `mneme_setup.py` (wizard), `mneme_connect.py` (SSH tunnel), `create_instance.py`, `fetch_models_dev.sh` |
| `extensions/` | HTTP clients: `swarm/`, `pi/`, `gateways/`, `canvas/`, `mind-inject/`, `restart-resume/` |
| `docs/` | Harness guide/spec, agent architecture, model notes, provenance + strategy specs |
| `tests/` | The deterministic suite |
| `AGENTS.md` | Instructions *for AI coding agents* — give it to any agent you point at this repo |
| `docs/AGENT_ARCHITECTURE.md` | Architecture reference written for agents: config surface, memory modes, harness, extensions |
| `mneme.yaml.example` | Annotated reference config — every setting explained |
| `model_templates.yaml` | Shipped model templates |

---

## Branch

One branch: `main`. The full build — memory, provenance grading, the full toolset, the
agent harness, and the experimental strategy layer — all live here. Subsystems that used
to be gated behind separate branches are now plain config toggles:

- `storage.memory_only: true` — turn off the experimental strategy layer
- `harness.enabled: false` — disable the agent harness

---

## License

MIT — see [LICENSE](LICENSE).
