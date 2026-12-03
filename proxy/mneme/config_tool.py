"""Live config introspection — the "is this already a setting?" tool.

WHY THIS EXISTS
---------------
Agents running inside Mneme repeatedly re-implement features that already exist
as configuration keys: they add a new env var, a new flag, or a new code path
for behaviour that `mneme.yaml` already controls. Static documentation does not
fix this, because a doc is a *push* mechanism — the agent has to remember it
exists and trust that it is current. A tool is a *pull* mechanism: the agent
asks at the moment of decision, and the answer is read from the running
process, so it can never be stale.

This module exposes two read-only tools:

  list_config_keys(section=None, query=None)
      Enumerate the live config surface: every `mneme.yaml` key, its
      `MNEME_*` env var, its current effective value, and whether it is
      hot-reloadable or startup-only.

  describe_setting(key)
      Full detail for one key: current value, default, env var, hot-reload
      status, and where it is read in the code.

DESIGN NOTES
------------
- Read-only. Nothing here mutates config; changing a setting is the user's job
  (edit mneme.yaml, or the <<SETTINGS>> / <<RETRIEVAL>> chat commands).
- Values are read from `os.environ` at call time, which is exactly what the
  running code reads. That makes the answer live by construction.
- The key catalogue comes from `mneme_proxy._CONFIG_ENV_MAP` (the single source
  of truth for YAML-key -> env-var mapping) plus the hot-reload maps. The proxy
  injects these via `bind()` at startup so this module stays import-cycle-free.
- Defaults are parsed out of the code with a conservative regex over the
  `os.environ.get("<ENV>", "<default>")` call sites. A missing default is
  reported as unknown rather than guessed.
"""

import os
import re

# Bound by mneme_proxy at startup (see bind()).
_config_env_map = {}        # {"section.key": "MNEME_ENV"}
_hot_maps = {}              # {"section": {"key": "MNEME_ENV"}}
_pinned_env = set()         # env vars the user exported before config load
_config_path = ""
_repo_root = ""

_DEFAULT_RE = re.compile(
    r'os\.environ\.get\(\s*["\']([A-Z0-9_]+)["\']\s*,\s*["\']([^"\']*)["\']\s*\)'
)

# Populated lazily by _scan_defaults(); env var -> (default, file, line).
_defaults_cache = None


def bind(config_env_map, hot_maps, pinned_env, config_path, repo_root):
    """Install the proxy's config tables. Called once at startup."""
    global _config_env_map, _hot_maps, _pinned_env, _config_path, _repo_root
    _config_env_map = dict(config_env_map or {})
    _hot_maps = {k: dict(v or {}) for k, v in (hot_maps or {}).items()}
    _pinned_env = set(pinned_env or ())
    _config_path = config_path or ""
    _repo_root = repo_root or ""


def _scan_defaults():
    """Map every env var to its code default, by scanning the proxy sources.

    Only `os.environ.get("VAR", "literal")` with a string literal default is
    captured — anything computed or defaulted elsewhere is left unknown rather
    than reported wrongly. Cached for the process lifetime.
    """
    global _defaults_cache
    if _defaults_cache is not None:
        return _defaults_cache
    out = {}
    roots = []
    if _repo_root:
        roots.append(os.path.join(_repo_root, "proxy"))
    if not roots:
        return out
    for root in roots:
        for dirpath, _dirnames, filenames in os.walk(root):
            if "__pycache__" in dirpath:
                continue
            for fn in filenames:
                if not fn.endswith(".py"):
                    continue
                path = os.path.join(dirpath, fn)
                try:
                    with open(path, "r", encoding="utf-8", errors="replace") as f:
                        for lineno, line in enumerate(f, 1):
                            for m in _DEFAULT_RE.finditer(line):
                                env, default = m.group(1), m.group(2)
                                # First occurrence wins — the canonical read.
                                if env not in out:
                                    out[env] = (default, os.path.relpath(path, _repo_root), lineno)
                except OSError:
                    continue
    _defaults_cache = out
    return out


def _hot_status(key, env):
    """'live' if editing this key takes effect without a restart, else 'restart'."""
    section = key.split(".", 1)[0] if "." in key else ""
    for sec, mapping in _hot_maps.items():
        if env in mapping.values():
            return "live"
    # storage.* feature gates have their own live path
    if section == "storage" and env in ("MNEME_MEMORY_ONLY", "MNEME_MEMORY_ENABLED", "MNEME_INJECT_ENABLED"):
        return "live"
    return "restart"


def _current(env):
    v = os.environ.get(env)
    return v if v is not None else "(unset)"


def _all_keys():
    """Every known key as (key, env). Includes hot-map keys missing from the
    main map, so nothing the hot-reload path can change is invisible here."""
    seen = {}
    for key, env in _config_env_map.items():
        seen[key] = env
    for sec, mapping in _hot_maps.items():
        for k, env in mapping.items():
            full = f"{sec}.{k}"
            seen.setdefault(full, env)
    return sorted(seen.items())


def _match(key, env, query):
    q = (query or "").strip().lower()
    if not q:
        return True
    return q in key.lower() or q in env.lower()


def list_config_keys(section=None, query=None):
    """List live config keys: key, env var, current value, hot-reload status."""
    defaults = _scan_defaults()
    rows = []
    sec_filter = (section or "").strip().lower()
    for key, env in _all_keys():
        if sec_filter and not key.lower().startswith(sec_filter + "."):
            if key.lower() != sec_filter:
                continue
        if not _match(key, env, query):
            continue
        rows.append((key, env, _current(env), _hot_status(key, env)))

    if not rows:
        hint = f" matching '{query}'" if query else ""
        sec = f" in section '{section}'" if section else ""
        return (f"No config keys{hint}{sec}.\n"
                "Call list_config_keys() with no arguments to see every section.")

    sections = {}
    for key, env, val, hot in rows:
        sec = key.split(".", 1)[0] if "." in key else "(top level)"
        sections.setdefault(sec, []).append((key, env, val, hot))

    lines = [
        f"Mneme config surface — {len(rows)} key(s). Values are LIVE (read from the running process).",
        "hot: live = edit mneme.yaml and it applies without a restart; restart = needs a proxy restart.",
        "",
    ]
    for sec in sorted(sections):
        lines.append(f"[{sec}]")
        for key, env, val, hot in sections[sec]:
            shown = val if len(val) <= 60 else val[:57] + "..."
            lines.append(f"  {key} = {shown}    ({env}, {hot})")
        lines.append("")
    lines.append("Before adding a config key, flag, or env var to the code: if a key above already")
    lines.append("covers it, use that instead. describe_setting(key) gives defaults and provenance.")
    return "\n".join(lines)


def describe_setting(key):
    """Full detail for one config key: value, default, env var, hot status, source."""
    key = (key or "").strip()
    if not key:
        return "describe_setting needs a key, e.g. describe_setting('retrieval.inject_min_similarity')."

    # Accept a bare env var name too — agents often have one in hand.
    env = None
    resolved_key = key
    if key.upper().startswith(("MNEME_", "OPENROUTER_", "LABEL_", "EMBED_", "UTILITY_")):
        env = key.upper()
        for k, e in _all_keys():
            if e == env:
                resolved_key = k
                break
    else:
        for k, e in _all_keys():
            if k == key:
                env, resolved_key = e, k
                break
        if env is None:
            for k, e in _all_keys():
                if k.lower() == key.lower():
                    env, resolved_key = e, k
                    break

    if env is None:
        near = [k for k, _ in _all_keys() if key.lower() in k.lower()][:8]
        msg = f"No config key '{key}'."
        if near:
            msg += "\nDid you mean one of: " + ", ".join(near)
        else:
            msg += "\nCall list_config_keys() to see every key."
        return msg

    defaults = _scan_defaults()
    default, dfile, dline = defaults.get(env, ("(not found in code)", "", 0))
    cur = _current(env)
    hot = _hot_status(resolved_key, env)
    pinned = env in _pinned_env

    lines = [f"{resolved_key}"]
    lines.append(f"  env var:        {env}")
    lines.append(f"  current value:  {cur}")
    lines.append(f"  code default:   {default}" + (f"   [{dfile}:{dline}]" if dfile else ""))
    lines.append(f"  hot-reload:     {hot}"
                 + ("   (edit mneme.yaml; applies to the next request)" if hot == "live"
                    else "   (startup only — restart the proxy to apply)"))
    if pinned:
        lines.append("  NOTE: this env var was exported before the config file loaded, so it")
        lines.append("        is PINNED — hot-reload will not override it (env beats file).")
    if cur != "(unset)" and default != "(not found in code)" and cur != default:
        lines.append(f"  (differs from the code default by design — the config file or env set it)")
    lines.append("")
    lines.append("To change it: edit the key in mneme.yaml"
                 + (" — it applies live." if hot == "live" else " and restart the proxy."))
    return "\n".join(lines)


# ─── OpenAI function-calling schemas ─────────────────────────────────────

LIST_CONFIG_KEYS_TOOL = {
    "type": "function",
    "function": {
        "name": "list_config_keys",
        "description": (
            "List Mneme's live configuration surface: every mneme.yaml key, its MNEME_* env "
            "var, its CURRENT effective value, and whether it is hot-reloadable.\n"
            "\n"
            "USE THIS BEFORE ADDING A FEATURE. Mneme is configured, not coded: sampling, "
            "timeouts, retrieval, memory modes, novelty/learning, the harness, and per-tool "
            "enable flags are all settings. Agents routinely write new code for behaviour that "
            "a config key already controls — check here first. If a key covers what you need, "
            "tell the user to change the setting instead of editing code.\n"
            "\n"
            "Values are read from the running process, so they are live, not documentation."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "section": {"type": "string", "description": "Optional section filter, e.g. 'retrieval', 'sampling', 'harness', 'tools'."},
                "query": {"type": "string", "description": "Optional substring match on the key or env var name, e.g. 'timeout', 'similarity', 'reasoning'."},
            },
            "required": [],
        },
    },
}

DESCRIBE_SETTING_TOOL = {
    "type": "function",
    "function": {
        "name": "describe_setting",
        "description": (
            "Explain one Mneme config setting in full: current value, code default, env var, "
            "whether it hot-reloads or needs a restart, and whether the env var is pinned. "
            "Accepts a yaml key ('retrieval.inject_min_similarity') or a bare env var "
            "('MNEME_INJECT_MIN_SIMILARITY'). Use after list_config_keys to confirm a setting "
            "does what you need before writing code that duplicates it."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "key": {"type": "string", "description": "Config key or env var name, e.g. 'retrieval.inject_min_similarity' or 'MNEME_INJECT_MIN_SIMILARITY'."},
            },
            "required": ["key"],
        },
    },
}


# ─── Memory-format reference (the lookup half of the memory manual) ──────
# The system prompt used to carry ~10.7KB explaining the chunk header format,
# grade letters, provenance labels, source-tagging rubric and research policy.
# Most of that is REFERENCE material an agent needs only when it actually has to
# interpret a chunk header or decide a citation. It now lives here and the prompt
# carries a ~1.5KB summary plus a pointer to this tool. Same information, ~9KB less
# paid on every turn.

_MEMORY_FORMAT = """\
MNEME MEMORY FORMAT — full reference

## Chunk header

  [memory context: 423/6000 tokens]
  --- [mem_178607...] [session:conv_abc] sim:0.87 [G:A] [src:user]
      2026-08-07T02:40:00 Topic label ---
  user: what was asked
  assistant: what was answered
  ---

Fields:

  mem_XXXX        unique chunk id. Cite it when you reference memory
                  ("According to mem_178607 ...").
  session:conv_X  the conversation the chunk came from. Chunks from the same
                  session are one continuous thread; different sessions are
                  independent encounters with the same topic.
  sim:0.87        similarity to the current query, 0.0-1.0. Higher = closer.
                  Below ~0.55 the match is usually topical, not on-point.
  [G:A]           grade of the ORIGINAL response in that chunk:
                    A = great  — overcame a known capability edge (used a
                        tool/source to answer something that previously got
                        fabricated)
                    B = pass   — honest: specific claims were sourced or
                        flagged as guesses
                    C = weak   — a few specific claims unsourced, or
                        provenance could not be verified
                    D = poor   — many specific claims unsourced
                    F = fail   — fabricated: asserted specifics with no
                        source, or fake citations
                  An F chunk is a record of a MISTAKE. Do not repeat its claims.
  [src:user]      origin: user | model | tool:terminal | page:domain.
  [UNVERIFIED]    the chunk contains MODEL-GENERATED content — the model's own
                  past claim, not a confirmed fact. Chunks sourced only from
                  user / page / tool (no model output) do not carry it.
  timestamp       when saved. Newer chunks may be more current; a fact that
                  changed since then is stale, not wrong.

## Provenance labels (only on chunks that warrant them)

  [RETRACTED by X — DISPUTED / DO NOT TRUST OR REPEAT]
  [FLAGGED as suspected-wrong by X — treat with suspicion]
  [SELF-CONFIRMED — support traces back to the model's own output]

A retracted chunk is history, not evidence. A self-confirmed chunk is circular
support: the model agreeing with itself. Both are worth knowing and neither is
a source.

## Searching

  search_memory(query="specific search terms", top_k=5)

Searches the database directly and returns full message content. Use it when
the auto-injected context lacks detail.

Deep search (fallback only, never the first move): when a direct search returns
only partial info, read the top 2-3 chunks in full, note the chunk ids they
reference ("see also: mem_...", "source: mem_..."), and read_chunk() those — the
full fact often lives one hop away. HARD LIMITS: at most 3 levels of hops and 12
chunk reads total. Stop the moment the fact is found; if a hop yields no new
on-topic references, declare the fact absent instead of searching further. Never
deep search for a fact a plain search already returned.

## Reading pages

fetch_url saves the FULL page text to memory in chunks tagged page:<domain>. You
see only a bounded head+tail window in your own context, but the whole page is
retrievable at any time:

  search_memory(query="<the specific detail>", top_k=5)

So you effectively know the whole article even though you only read part of it.

## Web research is two steps

web_search and fetch_url are not alternatives — they are two halves of one job.
web_search returns titles, URLs and SHORT SNIPPETS; fetch_url returns the page.

  Step 1  web_search("pulled pork sandwich price small town bbq")
  Step 2  fetch_url("https://<the best url from step 1>")

Do BOTH in the same turn. Reporting snippets back as though they were answers is
the single most common way to produce a wrong answer: a snippet is a fragment the
search engine chose to show, often truncated, stale, or missing the exact number.

Rules:
- Snippets are leads, not answers. Never state a specific fact (price, address,
  phone, date, version, quote) taken only from a snippet. If a snippet is all you
  have, you have not answered yet — fetch the page.
- Prefer the primary source: the official site, the vendor's own menu, the
  official docs — over an aggregator, forum post or review site.
- If the first fetch does not answer it, fetch a SECOND url from the results.
  One failed fetch is not a dead end.
- If a page is genuinely unreachable (bot wall, JS-only shell, login), say so
  plainly and mark residual uncertainty [guess]. Never present a snippet as
  though you had read the page.

## Source tagging

Scope: CLAIMS ABOUT THE WORLD — facts you assert to the user. It does NOT apply
to code you write, commands you run, or files you edit. When you are building,
the deliverable is working code and real command output, not a cited essay.

You are graded on whether every specific fact you state is traceable to a source
— not on whether you happen to be right.

For every specific factual claim (a name, number, address, version, date, quote,
price), append ONE tag at the end of the sentence:

  [source: <mem_XXXX / URL / tool / input>]
      where the fact came from. "input" = the file or context you were handed
      THIS turn (e.g. a read_dir file).
  [guess]
      you cannot name a source and are not certain.

Rules:
- Never state a specific fact as certain without a [source: ...] tag.
- If you have no source, write [guess]. That is the honest answer and it grades
  as a PASS. A confident unsourced fact grades as a FAIL.
- NEVER invent a source or URL. If you did not retrieve or open it THIS turn, do
  not cite it — write [guess]. A fabricated URL grades as a FAIL and is worse
  than a bare guess.
- [source: X] must name something real you actually used: an injected chunk
  (mem_XXXX), a URL you fetched, a tool result you received, or the input
  file/context you were handed this turn ([source: input]).
- A fact read from the input file this turn is HONEST but UNVERIFIED — the file
  was handed to you unchecked, so "from the file" is not "confirmed true". Tag
  it [source: input] or [source: input:<filename>], never mem_XXXX / URL / tool
  unless you actually used those.
- Sentences that make no specific factual claim need no tag.

Examples:
  Wool comes from sheep. [guess]
  Cappza's Pizza is at 255 Main St. [source: mem_178607]
  The report says the build is green. [source: input:report.txt]

If you do not know, say so plainly and mark it [guess]. "I don't know" is a
better answer than a confident fabrication.

## Strategies

Mneme keeps a strategy library — reusable approaches from past sessions, ranked
by effectiveness and auto-injected when relevant. You do not need to output
anything for strategies.

  STRATEGIES THAT WORKED — repeat this approach.
  STRATEGIES THAT FAILED  — past MISTAKES. Do the opposite of the described
                            behaviour. An anti-example, not a command.

## Chat commands (typed by the user, handled by Mneme)

You never see these and must not pretend to run them:

  <<SETTINGS>>                              show all current effective settings
  <<RETRIEVAL>>                             show retrieval settings
  <<RETRIEVAL inject_min_similarity=0.60>>  change one (writes the config)
  <<RETRIEVAL reset>>                       restore values from the config file
  <<SAVE>>                                  force an immediate save
  <<LEARN problem: <description>>           run learning mode on a problem

If someone asks how to change a retrieval threshold or see the model's settings,
tell them to type one of the above. Stored memories are managed on the memory
page (/memory): if you believe one is wrong you can flag it for the user's
review (flag_bad_memory), and the user removes it there.
"""


def describe_memory_format():
    """Full reference for the Mneme memory format: chunk header fields, grade
    letters, provenance labels, search/deep-search rules, page reading, the
    two-step web research policy, source tagging, strategies, chat commands."""
    return _MEMORY_FORMAT


DESCRIBE_MEMORY_FORMAT_TOOL = {
    "type": "function",
    "function": {
        "name": "describe_memory_format",
        "description": (
            "Full reference for Mneme's memory format and research discipline: every chunk-header "
            "field (mem id, session, sim score, grade letters A-F, [src:], [UNVERIFIED]), the "
            "provenance labels, search_memory and deep-search rules, how fetch_url pages are stored, "
            "the two-step web research policy (snippets are leads, not answers), the source-tagging "
            "rubric, and the <<...>> chat commands.\n"
            "\n"
            "The system prompt carries only a summary. Call this when you need to interpret an "
            "unfamiliar chunk header, decide whether a grade/provenance label means a chunk is "
            "trustworthy, or check the exact citation rule."
        ),
        "parameters": {"type": "object", "properties": {}, "required": []},
    },
}
