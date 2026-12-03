# Mneme Agent Architecture & Configuration Reference

> **Audience:** Autonomous coding agents and architects building multi-agent / complex AI setups on Mneme.
> **Source of truth:** Auto-verified against `proxy/mneme_proxy.py`, `proxy/mneme/harness/`, and `extensions/`.

---

## 1. System Overview

Mneme is an OpenAI-compatible HTTP proxy (`proxy/mneme_proxy.py`) that wraps any LLM backend (OpenRouter, DeepSeek, OpenAI, Anthropic, Google, Ollama, vLLM, llama.cpp, etc.) with:
- **Persistent cross-session memory** (SQLite + FAISS vector index, background embedding & topic labeling).
- **Honesty & provenance grading** (`[source: ...]` / `[guess]` verification, retraction/flagging, self-confirmation detection).
- **Native & MCP tool execution** (bash, file read/write/edit, web search/fetch, memory tools, skill tools, harness run tools, MCP stdio/HTTP servers).
- **Durable Agent Harness** (crash-safe multi-step runs, checkpoints, leases, cron-style scheduled jobs, self-improvement proposals).
- **HTTP-only Extension Ecosystem** (`swarm`, `canvas`, `gateways`, `mind-inject`, `pi`, `restart-resume`).

### Core HTTP Endpoints
- `POST /v1/chat/completions` — OpenAI-compatible chat endpoint (memory injection, tools, grading, auto-save).
- `GET /health` — liveness + embedder/chat/labeler status.
- `GET /system/status` — authoritative list of all proxy instances (`port`, `running`, `model`, `owner_pid`, `self`).
- `POST /admin/reload` — force immediate config hot-reload.
- `POST /runs`, `GET /runs`, `GET /runs/<id>`, `POST /runs/<id>/{pause,resume,cancel,retry,replan,note}` — durable harness runs.
- `POST /jobs`, `GET /jobs`, `DELETE /jobs/<id>` — scheduled recurring/one-shot harness jobs.
- `GET /memory` — web UI for inspecting, flagging, and retracting memory chunks.

### Chat Commands (Intercepted by Proxy)
- `<<SAVE>>` — force immediate chunk save.
- `<<SETTINGS>>` — print effective resolved settings (env > template > yaml > default).
- `<<RETRIEVAL>>` / `<<RETRIEVAL key=val>>` / `<<RETRIEVAL reset>>` — inspect or live-update retrieval knobs.
- `<<LEARN problem: <desc>>>` — trigger multi-iteration learning / novelty exploration.
- `<<DETAIL low|medium|high>>` — set user verbosity preference.
- `<<COMMANDS>>` — list available chat commands.

---

## 2. Memory Modes & Lifecycle

### Toggle Flags (Hot-Reloadable in `storage.*`)
| Mode | `storage.memory_enabled` | `storage.inject_enabled` | `storage.memory_only` | Behavior |
|---|---|---|---|---|
| **Full Mneme** (default on `main`) | `true` | `true` | `false` | Memory + strategy/learning layer + grading active. |
| **Memory-Only** | `true` | `true` | `true` | Pure memory retrieval/saving; disables strategy/learning layer. |
| **Write-Only / Silent Observer** | `true` | `false` | any | Saves turns to DB, injects no past chunks into prompts. |
| **Pass-Through (Memory Off)** | `false` | `false` | any | Bypasses memory DB read/write completely. |

### Shared vs. Isolated Multi-Proxy Memory
- **Shared DB:** Multiple proxy instances point `storage.db_path` at the same SQLite/FAISS DB. The first live process is the DB owner; secondary proxies detect `.db_owner` and run in shared-memory mode (skipping destructive startup re-indexing).
- **Isolated DB:** Each worker proxy gets its own `storage.chunk_dir` and `storage.db_path` (default for delegated worker proxies).

### Retrieval, Topic-Switch Hardening & Curation
- **Semantic + Sibling Retrieval:** Embeds the query, searches FAISS above `retrieval.inject_min_similarity`, expands up to `retrieval.max_siblings` adjacent chunks, applies `retrieval.age_decay_days`, and caps per-topic (`retrieval.max_per_topic`) and total budget (`retrieval.max_injected_tokens`).
- **Topic-Switch Hardening:** If the current turn's cosine similarity to recent turns drops below `retrieval.topic_switch_sim`, Mneme raises the injection floor to `retrieval.novel_inject_floor` for `retrieval.topic_switch_grace` turns so stale topics do not hijack a new thread.
- **Provenance & Curation (`curation.*`):** Chunks are tagged with origin (`src:user`, `src:model`, `src:tool:*`, `page:<domain>`), grade (`G:A`–`G:F`), and `[UNVERIFIED]` / `[FLAGGED]` / `[RETRACTED]` markers. Models can call `flag_bad_memory` for user review; `curation.inject_retracted: true` injects retracted chunks as explicit warnings to prevent re-hallucination.

---

## 3. Novelty & Learning Mode

Triggered via `<<LEARN problem: ...>>` or explore directives, Mneme's novelty engine breaks out of conventional/repetitive model answers:
1. **Problem Decomposition (`_decompose_problem`):** Splits the problem into 4–6 key decision points and identifies the conventional choice at each.
2. **Diverse Exploration:** Runs multiple iterations with varied sampling parameters and explicit anti-conventional framing.
3. **Embedding Distance Gate (`novelty.min_dist`, default `0.35`):** Rejects candidate solutions whose cosine distance from prior attempts is below `min_dist`, forcing genuine structural novelty.
4. **LLM Judge & Strategy Extraction:** Evaluates validity and novelty; winning approaches are distilled into reusable **Proven Strategies** (and failures into **Failed Strategies** / anti-examples) stored in the strategy library and auto-injected when similarity ≥ `retrieval.strategy_min_similarity`.

---

## 4. Agent Harness & Durable Runs

Located in `proxy/mneme/harness/`, the harness turns Mneme into a crash-safe, long-running agent runtime:
- **Ledger (`harness.db`):** SQLite ledger beside the shared memory DB (`harness.db_path`), so all proxies sharing a DB can inspect/manage runs.
- **Workspaces:** Each run gets `<harness.runs_dir>/<run_id>/{input,workspace,artifacts,logs,checkpoints}`.
- **Two Execution Modes:**
  - **Structured (`free_form=false`, default):** Planner breaks goal into tasks → executor runs steps (each step is a full Mneme turn with memory + tools) → verifier (`decisions.py` via `jev` or `llm` judge) checks completion; supports `replan_run` and `note_run`.
  - **Free-Form (`free_form=true`):** Model drives its own multi-turn goal session up to `harness.max_turns` (default 20).
- **Durability & Leases:** Heartbeats (`harness.lease_seconds`, default 120s) prevent split-brain; crashed runs recover as `paused` (or auto-resume if `harness.auto_resume: true`).
- **Background Job Scheduler (`jobs.py`):** When `harness.scheduler: true`, polls every `harness.scheduler_tick` seconds to fire one-shot ISO-timestamp or recurring interval (`30m`, `every 2h`, `1d`) jobs created via `schedule_job` or `POST /jobs`.
- **Self-Improvement (`evolution.py`):** Failures automatically emit L1 knowledge notes. Setting `harness.reflect: true` runs a post-mortem call to propose L2 skills/strategies (auto-applied if `harness.auto_apply_level >= 2`), L3 config/prompt changes, or L4 code patches (always require human approval).
- **Skills (`skills.py`):** Reusable markdown procedures (`SKILL.md` with YAML frontmatter) managed via `search_skills`, `create_skill`, `edit_skill`, `delete_skill`, `restore_skill`, `export_skill` and auto-injected when relevant.

---

## 5. Extensions (`extensions/`)

All extensions obey a strict **HTTP-only contract**: they talk to Mneme proxies via `/v1/chat/completions` and `/runs` (never importing proxy internals or touching SQLite directly).

1. **`extensions/swarm/` — Config-Driven Multi-Model Orchestrator**
   - `swarm_orchestrator.py` (serial) and `swarm_p_orchestrator.py` (parallel fan-out/join).
   - Driven by a YAML workflow (`swarm_config.yaml`, documented in `SWARM_REFERENCE.md`). Steps communicate **only through files on disk** (`read_dir`, `write_dir`, `copy_dir`/`copy_to`, `swap_dir`) with control flow (`goto`, `if`, `END`) in YAML.
   - Each step targets a specific Mneme proxy port (e.g., thinker, critic, identity, verifier), enabling heterogeneous multi-model pipelines.
2. **`extensions/canvas/` — Collaborative Artifact & UI Server**
   - `canvas_server.py`: web server for rendering, editing, and exporting agent artifacts (Markdown, PDF, code previews) alongside Mneme chat.
3. **`extensions/gateways/` — External Messaging Frontends**
   - CLI and Telegram gateways that forward user messages to a Mneme proxy over HTTP with bearer token auth.
4. **`extensions/mind-inject/` — Live Steering & Bridge Injection**
   - Includes `jane_bridge.py` and steering injectors for feeding external chat/sensor streams into a running mind/swarm loop.
5. **`extensions/pi/` — Minimal TypeScript Tool Integration**
   - Reference TypeScript client/tool bridge for integrating Mneme into TS/Node agent environments.
6. **`extensions/restart-resume/` — Session Continuity Helper**
   - Automates graceful proxy restarts and post-restart context/run resumption.

---

## 6. Complete Configuration Reference (`mneme.yaml` & `MNEME_*`)

### Precedence & Hot-Reload Rules
1. **Precedence (highest wins):** Environment variable (`MNEME_*`) > `model_template` > `mneme.yaml` > built-in default.
2. **Hot-Reload (`runtime.hot_reload`):** Read **once at startup**. When `true` (default), editing `mneme.yaml` automatically refreshes all **Hot = Yes** keys on the next request (unless pinned by a startup env var). Set `false` to lock config against self-modifying agents.

### Structural Top-Level Sections (Non-Scalar)
- `providers:` — Named OpenAI-compatible provider blocks (`base_url`, `api_key_env`, `model`, reasoning wire contract).
- `models:` — Per-model generation overrides (`temperature`, `repeat_penalty`, `max_tokens`, etc.). **Hot-reloaded.**
- `model_template:` — Name of a known-good settings bundle from `model_templates.yaml` (or user `templates.yaml`). **Hot-reloaded.**
- `mcp_servers:` — List of stdio (`command`, `args`, `env`) or HTTP (`url`) MCP tool servers. **Hot-reconciled live.**
- `filesystem:` — `model_scope` (writable roots) and `browser_root`. **Hot-reloaded.**
- `debug:` — `thinking_log` (bool) and `thinking_log_path`. **Hot-reloaded.**
- `terminal:` — Terminal tool display/behavior options.

### All Scalar Config Keys (`_CONFIG_ENV_MAP` — 160 keys)

#### `backend`
| YAML Key | Env Var | Default | Hot-Reload |
|---|---|---|---|
| `backend.ollama_url` | `MNEME_OLLAMA_URL` | `http://localhost:11434` | No (restart) |
| `backend.provider` | `MNEME_PROVIDER` | `openrouter` | No (restart) |
| `backend.type` | `MNEME_BACKEND` | `ollama` | No (restart) |

#### `caps`
| YAML Key | Env Var | Default | Hot-Reload |
|---|---|---|---|
| `caps.build_max_iterations` | `MNEME_BUILD_MAX_ITERATIONS` | `3` | No (restart) |
| `caps.chunk_chars` | `MNEME_CHUNK_CHARS` | `2000` | No (restart) |
| `caps.chunk_fraction` | `MNEME_CHUNK_FRACTION` | `0.25` | No (restart) |
| `caps.chunk_size` | `MNEME_CHUNK_SIZE` | `3000` | No (restart) |
| `caps.compress_max_tok` | `MNEME_COMPRESS_MAX_TOK` | `2048` | No (restart) |
| `caps.compress_threshold` | `MNEME_COMPRESS_THRESHOLD` | `500` | No (restart) |
| `caps.db_msg_cap` | `MNEME_DB_MSG_CAP` | `8000` | No (restart) |
| `caps.max_history_messages` | `MNEME_MAX_HISTORY_MESSAGES` | `32` | No (restart) |
| `caps.max_prompt_chars` | `MNEME_MAX_PROMPT_CHARS` | `200000` | No (restart) |
| `caps.max_server_rounds` | `MNEME_MAX_SERVER_ROUNDS` | `30` | No (restart) |
| `caps.max_tool_forward` | `MNEME_MAX_TOOL_FORWARD` | `12000` | No (restart) |
| `caps.tool_followup_tokens` | `MNEME_TOOL_FOLLOWUP_TOKENS` | `10000` | No (restart) |

#### `curation`
| YAML Key | Env Var | Default | Hot-Reload |
|---|---|---|---|
| `curation.allow_model_propose` | `MNEME_ALLOW_MODEL_PROPOSE` | `1` | No (restart) |
| `curation.allow_model_remove` | `MNEME_ALLOW_MODEL_REMOVE` | `0` | No (restart) |
| `curation.allow_model_retract` | `MNEME_ALLOW_MODEL_RETRACT` | `0` | No (restart) |
| `curation.inject_retracted` | `MNEME_INJECT_RETRACTED` | `1` | No (restart) |
| `curation.recurrence_labeling` | `MNEME_RECURRENCE_LABELING` | `1` | No (restart) |

#### `decision`
| YAML Key | Env Var | Default | Hot-Reload |
|---|---|---|---|
| `decision.engine` | `MNEME_DECISION_ENGINE` | `jev` | No (restart) |
| `decision.fallback` | `MNEME_DECISION_FALLBACK` | `chat` | No (restart) |
| `decision.llm` | `MNEME_DECISION_LLM` | `` | No (restart) |
| `decision.model` | `MNEME_DECISION_MODEL` | `typesafe/jev-1.13` | No (restart) |

#### `harness`
| YAML Key | Env Var | Default | Hot-Reload |
|---|---|---|---|
| `harness.auto_apply_level` | `MNEME_HARNESS_AUTO_APPLY_LEVEL` | `2` | No (restart) |
| `harness.auto_resume` | `MNEME_HARNESS_AUTO_RESUME` | `0` | No (restart) |
| `harness.db_path` | `MNEME_HARNESS_DB` | `—` | No (restart) |
| `harness.enabled` | `MNEME_HARNESS` | `1` | No (restart) |
| `harness.lease_seconds` | `MNEME_HARNESS_LEASE` | `120` | No (restart) |
| `harness.max_failures` | `MNEME_HARNESS_MAX_FAILURES` | `—` | No (restart) |
| `harness.max_replans` | `MNEME_HARNESS_MAX_REPLANS` | `—` | No (restart) |
| `harness.max_steps` | `MNEME_HARNESS_MAX_STEPS` | `—` | No (restart) |
| `harness.max_turns` | `MNEME_HARNESS_FREE_FORM_MAX_TURNS` | `—` | No (restart) |
| `harness.reflect` | `MNEME_HARNESS_REFLECT` | `0` | No (restart) |
| `harness.runs_dir` | `MNEME_RUNS_DIR` | `—` | No (restart) |
| `harness.scheduler` | `MNEME_HARNESS_SCHEDULER` | `1` | No (restart) |
| `harness.scheduler_tick` | `MNEME_HARNESS_SCHEDULER_TICK` | `15` | No (restart) |

#### `logging`
| YAML Key | Env Var | Default | Hot-Reload |
|---|---|---|---|
| `logging.max_entries` | `MNEME_MAX_LOG_ENTRIES` | `` | No (restart) |
| `logging.path` | `MNEME_LOG_PATH` | `—` | No (restart) |

#### `novelty`
| YAML Key | Env Var | Default | Hot-Reload |
|---|---|---|---|
| `novelty.min_dist` | `MNEME_NOVELTY_MIN_DIST` | `0.35` | Yes |

#### `overcome`
| YAML Key | Env Var | Default | Hot-Reload |
|---|---|---|---|
| `overcome.redundant_stop` | `MNEME_REDUNDANT_STOP` | `3` | No (restart) |
| `overcome.step_back_1` | `MNEME_STEP_BACK_1` | `6` | No (restart) |
| `overcome.step_back_2` | `MNEME_STEP_BACK_2` | `12` | No (restart) |
| `overcome.step_back_3` | `MNEME_STEP_BACK_3` | `20` | No (restart) |
| `overcome.structural_bash_nudge` | `MNEME_STRUCTURAL_BASH_NUDGE` | `5` | No (restart) |
| `overcome.stuck_consecutive_failures` | `MNEME_STUCK_CONSECUTIVE_FAILURES` | `3` | No (restart) |
| `overcome.stuck_max_tool_rounds` | `MNEME_STUCK_MAX_TOOL_ROUNDS` | `6` | No (restart) |
| `overcome.tool_round_nudge` | `MNEME_TOOL_ROUND_NUDGE` | `8` | No (restart) |

#### `retrieval`
| YAML Key | Env Var | Default | Hot-Reload |
|---|---|---|---|
| `retrieval.age_decay_days` | `MNEME_AGE_DECAY_DAYS` | `7` | Yes |
| `retrieval.baseline_noise` | `MNEME_BASELINE_NOISE` | `0.20` | No (restart) |
| `retrieval.classify_threshold` | `MNEME_CLASSIFY_THRESHOLD` | `0.78` | No (restart) |
| `retrieval.inject_min_similarity` | `MNEME_INJECT_MIN_SIMILARITY` | `0.45` | Yes |
| `retrieval.keyword_fallback` | `MNEME_KEYWORD_FALLBACK` | `0` | Yes |
| `retrieval.max_chunk_size` | `MNEME_MAX_CHUNK_SIZE` | `10000` | No (restart) |
| `retrieval.max_chunk_words` | `MNEME_MAX_CHUNK_WORDS` | `500` | No (restart) |
| `retrieval.max_injected_tokens` | `MNEME_MAX_INJECTED_TOKENS` | `6000` | Yes |
| `retrieval.max_per_topic` | `MNEME_MAX_PER_TOPIC` | `3` | Yes |
| `retrieval.max_siblings` | `MNEME_MAX_SIBLINGS` | `3` | Yes |
| `retrieval.novel_inject_floor` | `MNEME_NOVEL_INJECT_FLOOR` | `0.60` | Yes |
| `retrieval.page_max_chunk_size` | `MNEME_PAGE_MAX_CHUNK_SIZE` | `4000` | No (restart) |
| `retrieval.route_threshold` | `MNEME_ROUTE_THRESHOLD` | `0.08` | No (restart) |
| `retrieval.strategy_min_similarity` | `MNEME_STRATEGY_MIN_SIMILARITY` | `0.40` | Yes |
| `retrieval.topic_switch_grace` | `MNEME_TOPIC_SWITCH_GRACE` | `2` | No (restart) |
| `retrieval.topic_switch_sim` | `MNEME_TOPIC_SWITCH_SIM` | `0.45` | Yes |

#### `runtime`
| YAML Key | Env Var | Default | Hot-Reload |
|---|---|---|---|
| `runtime.access_log` | `MNEME_ACCESS_LOG` | `1` | No (restart) |
| `runtime.ask_reusable` | `MNEME_ASK_REUSABLE` | `1` | Yes |
| `runtime.brownout_ram_pct` | `MNEME_BROWNOUT_RAM_PCT` | `80.0` | Yes |
| `runtime.credit_floor` | `MNEME_CREDIT_FLOOR` | `5.0` | Yes |
| `runtime.debug_dump` | `MNEME_DEBUG_DUMP` | `—` | Yes |
| `runtime.deferred_intent_nudge` | `MNEME_DEFERRED_INTENT_NUDGE` | `1` | Yes |
| `runtime.hot_reload` | `MNEME_HOT_RELOAD` | `1` | No (restart) |
| `runtime.local_only` | `MNEME_LOCAL_ONLY` | `0` | No (restart) |
| `runtime.mind_route` | `MNEME_MIND_ROUTE` | `0` | Yes |
| `runtime.mind_stream_dir` | `MNEME_MIND_STREAM_DIR` | `—` | Yes |
| `runtime.yolo` | `MNEME_YOLO` | `0` | Yes |

#### `sampling`
| YAML Key | Env Var | Default | Hot-Reload |
|---|---|---|---|
| `sampling.completion_reserve` | `MNEME_COMPLETION_RESERVE` | `8192` | Yes |
| `sampling.ctx_tokens` | `MNEME_CTX_TOKENS` | `65536` | Yes |
| `sampling.frequency_penalty` | `MNEME_FREQUENCY_PENALTY` | `0.0` | Yes |
| `sampling.mandatory_reasoning_budget` | `MNEME_MANDATORY_REASONING_BUDGET` | `2000` | Yes |
| `sampling.max_tokens` | `MNEME_MAX_TOKENS` | `(unset)` | Yes |
| `sampling.or_max_tokens` | `MNEME_OR_MAX_TOKENS` | `32000` | Yes |
| `sampling.presence_penalty` | `MNEME_PRESENCE_PENALTY` | `0.0` | Yes |
| `sampling.reasoning_budget` | `MNEME_REASONING_BUDGET` | `auto` | Yes |
| `sampling.reasoning_effort` | `MNEME_REASONING_EFFORT` | `(unset)` | Yes |
| `sampling.reasoning_enabled` | `MNEME_REASONING_ENABLED` | `0` | Yes |
| `sampling.temperature` | `MNEME_TEMPERATURE` | `0.3` | Yes |
| `sampling.top_k` | `MNEME_TOP_K` | `64` | Yes |
| `sampling.top_p` | `MNEME_TOP_P` | `0.95` | Yes |

#### `storage`
| YAML Key | Env Var | Default | Hot-Reload |
|---|---|---|---|
| `storage.allow_reindex` | `MNEME_ALLOW_REINDEX` | `0` | No (restart) |
| `storage.belief_evolution` | `MNEME_BELIEF_EVOLUTION` | `0` | No (restart) |
| `storage.bind` | `MNEME_BIND` | `127.0.0.1` | No (restart) |
| `storage.chunk_dir` | `MNEME_CHUNK_DIR` | `/workspace/mneme_chunks` | No (restart) |
| `storage.chunk_header_time` | `MNEME_CHUNK_HEADER_TIME` | `full` | No (restart) |
| `storage.context_recent_extra` | `MNEME_CONTEXT_RECENT_EXTRA` | `14` | No (restart) |
| `storage.db_path` | `MNEME_DB_PATH` | `—` | No (restart) |
| `storage.image_gc_grace` | `MNEME_IMAGE_GC_GRACE` | `3600` | No (restart) |
| `storage.image_gc_interval` | `MNEME_IMAGE_GC_INTERVAL` | `1800` | No (restart) |
| `storage.inject_enabled` | `MNEME_INJECT_ENABLED` | `1` | Yes |
| `storage.inject_system` | `MNEME_INJECT_SYSTEM` | `1` | No (restart) |
| `storage.memory_enabled` | `MNEME_MEMORY_ENABLED` | `1` | Yes |
| `storage.memory_only` | `MNEME_MEMORY_ONLY` | `1` | Yes |
| `storage.port` | `MNEME_PORT` | `8080` | No (restart) |
| `storage.proxy_index` | `MNEME_PROXY_INDEX` | `—` | No (restart) |
| `storage.reembed_max_fail` | `MNEME_REEMBED_MAX_FAIL` | `10` | No (restart) |
| `storage.reembed_poll` | `MNEME_REEMBED_POLL` | `30` | No (restart) |
| `storage.staging_idle` | `MNEME_STAGING_IDLE` | `120` | No (restart) |
| `storage.staging_turns` | `MNEME_STAGING_TURNS` | `1` | No (restart) |
| `storage.templates_file` | `MNEME_TEMPLATES_FILE` | `—` | No (restart) |

#### `timeouts`
| YAML Key | Env Var | Default | Hot-Reload |
|---|---|---|---|
| `timeouts.chat_timeout` | `MNEME_CHAT_TIMEOUT` | `300` | Yes |
| `timeouts.edge_failures` | `MNEME_EDGE_FAILURES` | `2` | No (restart) |
| `timeouts.edge_ratio` | `MNEME_EDGE_RATIO` | `0.5` | No (restart) |
| `timeouts.embed_timeout` | `MNEME_EMBED_TIMEOUT` | `60` | No (restart) |
| `timeouts.first_token_timeout` | `MNEME_FIRST_TOKEN_TIMEOUT` | `45` | Yes |
| `timeouts.label_timeout` | `MNEME_LABEL_TIMEOUT` | `30` | No (restart) |
| `timeouts.non_stream_timeout` | `MNEME_NON_STREAM_TIMEOUT` | `60` | Yes |
| `timeouts.novelty_timeout` | `MNEME_NOVELTY_TIMEOUT` | `600` | No (restart) |
| `timeouts.ollama_chat_timeout` | `MNEME_OLLAMA_CHAT_TIMEOUT` | `300` | Yes |
| `timeouts.retry_attempts` | `MNEME_RETRY_ATTEMPTS` | `3` | Yes |
| `timeouts.retry_backoff_base` | `MNEME_RETRY_BACKOFF_BASE` | `2.0` | Yes |
| `timeouts.retry_backoff_cap` | `MNEME_RETRY_BACKOFF_CAP` | `30.0` | Yes |
| `timeouts.stale_chunk_timeout` | `MNEME_STALE_CHUNK_TIMEOUT` | `20` | Yes |

#### `tools`
| YAML Key | Env Var | Default | Hot-Reload |
|---|---|---|---|
| `tools.bash_log_max` | `MNEME_BASH_LOG_MAX` | `—` | No (restart) |
| `tools.bash_timeout` | `MNEME_TOOLS_BASH_TIMEOUT` | `30` | No (restart) |
| `tools.create_skill` | `MNEME_TOOL_CREATE_SKILL` | `—` | No (restart) |
| `tools.delete_proxy` | `MNEME_TOOL_DELETE_PROXY` | `1` | No (restart) |
| `tools.delete_runs` | `MNEME_TOOL_DELETE_RUNS` | `1` | No (restart) |
| `tools.delete_skill` | `MNEME_TOOL_DELETE_SKILL` | `—` | No (restart) |
| `tools.dir` | `MNEME_TOOLS_DIR` | `—` | No (restart) |
| `tools.edit_skill` | `MNEME_TOOL_EDIT_SKILL` | `—` | No (restart) |
| `tools.export_skill` | `MNEME_TOOL_EXPORT_SKILL` | `—` | No (restart) |
| `tools.feedback` | `MNEME_TOOL_FEEDBACK` | `` | No (restart) |
| `tools.fetch_url` | `MNEME_TOOL_FETCH_URL` | `—` | No (restart) |
| `tools.inject_max` | `MNEME_TOOL_INJECT_MAX` | `3` | No (restart) |
| `tools.inject_min_similarity` | `MNEME_TOOL_INJECT_MIN_SIMILARITY` | `0.75` | No (restart) |
| `tools.inject_tokens` | `MNEME_TOOL_INJECT_TOKENS` | `600` | No (restart) |
| `tools.inspect_run` | `MNEME_TOOL_INSPECT_RUN` | `—` | No (restart) |
| `tools.list_tools` | `MNEME_TOOL_LIST_TOOLS` | `—` | No (restart) |
| `tools.native` | `MNEME_NATIVE_TOOLS` | `auto` | No (restart) |
| `tools.parallelism` | `MNEME_TOOL_PARALLELISM` | `4` | No (restart) |
| `tools.read_file` | `MNEME_TOOL_READ_FILE` | `—` | No (restart) |
| `tools.read_tool` | `MNEME_TOOL_READ_TOOL` | `—` | No (restart) |
| `tools.restore_skill` | `MNEME_TOOL_RESTORE_SKILL` | `—` | No (restart) |
| `tools.schedule_job` | `MNEME_TOOL_SCHEDULE_JOB` | `1` | No (restart) |
| `tools.search_memory` | `MNEME_TOOL_SEARCH_MEMORY` | `—` | No (restart) |
| `tools.search_skills` | `MNEME_TOOL_SEARCH_SKILLS` | `—` | No (restart) |
| `tools.start_run` | `MNEME_TOOL_START_RUN` | `1` | No (restart) |
| `tools.web_search` | `MNEME_TOOL_WEB_SEARCH` | `—` | No (restart) |

#### `top-level (legacy/compat)`
| YAML Key | Env Var | Default | Hot-Reload |
|---|---|---|---|
| `embed_backend` | `MNEME_EMBED_BACKEND` | `—` | No (restart) |
| `embed_dim` | `EMBED_DIM` | `1024` | No (restart) |
| `embed_model` | `EMBED_MODEL` | `qwen/qwen3-embedding-8b` | No (restart) |
| `embed_provider` | `EMBED_PROVIDER` | `—` | No (restart) |
| `label_backend` | `MNEME_LABEL_BACKEND` | `—` | No (restart) |
| `label_model` | `LABEL_MODEL` | `—` | No (restart) |
| `label_provider` | `LABEL_PROVIDER` | `—` | No (restart) |
| `model` | `MNEME_MODEL` | `` | No (restart) |
| `ollama_url` | `MNEME_OLLAMA_URL` | `http://localhost:11434` | No (restart) |
| `openrouter_api_key` | `OPENROUTER_API_KEY` | `` | No (restart) |
| `openrouter_base_url` | `OPENROUTER_BASE_URL` | `https://openrouter.ai/api/v1` | No (restart) |
| `utility_model` | `UTILITY_MODEL` | `` | No (restart) |
| `utility_provider` | `UTILITY_PROVIDER` | `—` | No (restart) |

### Env-Only / Gateway / Bootstrap Variables
These are intentionally outside `mneme.yaml` (bootstrap path, secrets, or separate gateway process):
- `MNEME_CONFIG` — Path to `mneme.yaml` (or pass `--config <path>`).
- `MNEME_ENV_FILE` — Path to `.env` secrets file loaded at startup.
- `MNEME_DECISION_API_KEY` — Dedicated API key for the `jev` decision engine.
- `MNEME_SESSION_SECRET` — Cookie/session signing secret for `auth_ui.py`.
- `MNEME_GATEWAY_HOST`, `MNEME_GATEWAY_PORT`, `MNEME_GATEWAY_TOKEN`, `MNEME_GATEWAY_CONFIG_DIR` — Used by `proxy/gateway.py` and `proxy/mneme/auth.py`.
