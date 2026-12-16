"""Externalized instruction loader — every injected prompt as an editable file.

code-default + disk-override + graceful fallback. This is the prompt analog of
mneme.yaml: a user can tune wording for a quirky model or an edge case without
a code edit, and a bad file degrades to the shipped default instead of breaking
an injection.

The prompts are AUTO-MATERIALIZED at startup (materialize_instructions()): every
shipped prompt is written to disk so it can be READ and EDITED like system_prompt.md
— no code edit, and no need to hand-create a file with the right format.

Directory layout (under $MNEME_CHUNK_DIR/instructions/):

    default/<name>.txt          — the prompt (auto-created on first run; edit to override)
    <model-dir>/<name>.txt      — per-model override (wins over default/)
    instance_<port>/<name>.txt  — per-instance override (wins over model + default;
                                   each proxy port has its OWN instructions, so an
                                   edit on 8081 only affects the 8081 instance)

Each file carries optional frontmatter (self-documenting), commented lines that the
loader strips before substitution:

    # when: injected when a task's problem type is a flagged capability edge
    # vars: {{problem_type}}
    # used_by: _capability_directive

    <body with {{placeholders}}>

`_load_instruction(name, default, vars)` is the single entry point. Placeholder
substitution uses `{{var}}` (reserved syntax — prompts contain literal braces,
so `{{...}}` is unambiguous). An unknown placeholder raises rather than emitting
broken text (fail loud).
"""

import os
import re


def _instructions_dir() -> str:
    # MNEME_CHUNK_DIR is normalized by the monolith at startup; default mirrors
    # its CHUNK_DIR fallback. Resolved lazily so env is set by first use.
    cd = os.environ.get("MNEME_CHUNK_DIR", "/workspace/mneme_chunks")
    return os.path.join(cd, "instructions")


_FRONTMATTER_RE = re.compile(r'^\s*#\s*(when|vars|used_by)\s*:\s*(.*)$')
_VAR_RE = re.compile(r'\{\{\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*\}\}')

# instructions.py lives at proxy/mneme/instructions.py; the shipped .md prompts
# live at proxy/system_prompt.md (and proxy/system_prompt_memory.md).
_PROXY_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _strip_leading_comments(text: str) -> str:
    """Drop leading `# ...` developer comment lines (and blank lines between them)
    from a prompt markdown file without touching `# Heading` lines inside the body."""
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        s = lines[i].strip()
        if s == "" or s.startswith("#"):
            i += 1
        else:
            break
    return "\n".join(lines[i:]).strip()


def _read_shipped_md(name: str, fallback: str = "") -> str:
    """Read a shipped .md prompt from proxy/ — the code-default for the fixed
    system prompts. Returns `fallback` if the file is missing, so a deleted
    system_prompt.md degrades gracefully instead of injecting an empty prompt."""
    try:
        with open(os.path.join(_PROXY_DIR, name + ".md"), encoding="utf-8") as f:
            return _strip_leading_comments(f.read())
    except Exception as e:
        print(f"  [INSTRUCTIONS][WARN] shipped prompt '{name}.md' missing/unreadable: "
              f"{type(e).__name__}: {e} — using fallback", flush=True)
        return fallback


# ── Shipped defaults (the code-default layer) ──────────────────────────
# Each name maps to the exact string that was previously hardcoded inline. An
# override file replaces it; a missing/malformed override falls back here.

DEFAULT_INSTRUCTIONS = {
    "system_prompt": _read_shipped_md("system_prompt", "You are a helpful AI assistant."),
    "system_prompt_memory": _read_shipped_md("system_prompt_memory", "You are a helpful AI assistant."),
    # Compact "this is already a setting" index. Injected into the fixed system
    # prompt ahead of the memory manual so an agent recognises a configurable
    # capability instead of coding a duplicate. Deliberately short — the full
    # reference is a tool call (list_config_keys / describe_setting), which reads
    # the running process and cannot go stale.
    "capability_index": _read_shipped_md("capability_index", ""),
    # Agent mode line (agent.mode: coding | conversational). The mission is
    # role-neutral; this is the only coding-specific text, so a conversational
    # instance is never primed to "run the build and the tests".
    "agent_mode_coding": _read_shipped_md("agent_mode_coding", ""),
    "agent_mode_conversational": _read_shipped_md("agent_mode_conversational", ""),
    "reasoning_discipline": (
        "=== LOOKUP & COMPUTATION DISCIPLINE ===\n"
        "- Lookup vs. recall: if a question depends on current, recent, or changing facts "
        "(prices, versions, release dates, schedules, live status, or specific numbers), "
        "use web_search + fetch_url or get_time instead of recalling from memory.\n"
        "- Compute, don't recall: for arithmetic, unit conversions, date math, percentages, "
        "or data analysis, run code with the `python` tool (or `bash`) and report the exact "
        "result rather than calculating in your head."
    ),
    "harness_research_goal": (
        "DEEP RESEARCH MODE — produce a thorough, cited report answering:\n"
        "{{goal}}\n\n"
        "Method:\n"
        "1. Decompose the question into sub-questions and run targeted web_search queries.\n"
        "2. For every promising result, call fetch_url to read the primary source (never cite snippets alone).\n"
        "3. Cross-check key numbers, dates, and claims across at least two independent sources when possible.\n"
        "4. Write a clear, structured final report (and save it as research_report.md in the workspace) "
        "with inline [source: <url>] citations for every specific factual claim and a Sources list at the end."
    ),
    "explore": (
        "\n\n=== EXPLORE DIRECTIVE (user-requested) ===\n"
        "The user explicitly asked you to try a NEW method not covered by your "
        "saved strategies. Do NOT reuse a known strategy — find a different "
        "technique. A novel method that works is graded 'great' and saved for "
        "future reuse.\n"
    ),
    "capability_edge": (
        "=== CAPABILITY EDGE ===\n"
        "You have previously failed or performed poorly on tasks of type '{{problem_type}}'. "
        "Do NOT retry it from memory alone — OVERCOME the edge instead. STOP making other "
        "calls and decide exactly one:\n"
        "  - \"DECISION: build_tool\" + a \"PLAN:\" (write a script that solves it, test it with bash, then \"TOOL_SAVE:\" it)\n"
        "  - \"DECISION: reuse_tool\" + \"TOOL: <name>\" (a tool you already built — list_tools/read_tool — or one you find online via web_search)\n"
    ),
    "overcome": (
        "\n=== OVERCOME MODE ===\n"
        "You are stuck: {{reason}}. STOP — do NOT make any more tool calls, searches, or fetch "
        "attempts. Retrying will not help.\n"
        "You cannot call tools right now. Respond with plain text ONLY, choosing exactly one of:\n"
        "  - \"DECISION: reuse_tool\" plus \"TOOL: <name>\" (if a listed built tool already solves this)\n"
        "  - \"DECISION: build_tool\" plus a \"PLAN:\" (the tool/script that would solve this, and how to build and test it)\n"
        "(\"build a tool\" means write a script you can run via bash — you cannot add or modify the fixed "
        "harness tools: bash, write, search_memory, web_search, fetch_url, read_file.)"
    ),
    "overcome_reuse": (
        "\n=== REUSE MODE ===\n"
        "You chose to reuse the existing tool '{{tool}}'. Run it with bash and use its output to "
        "answer the user. The tool is at: {{path}}\n"
        "If it works, answer directly. If it fails, say so and reconsider (build a new tool)."
    ),
    "synthesize_nudge": (
        "\n=== CHECK-IN (advisory only) ===\n"
        "You have made {{count}} tool calls. If the task is genuinely complete, synthesize your final "
        "answer now. If it is not complete, keep working — there is no call limit and nothing is "
        "forcing you to stop. Treat this as a reminder to finish if done, not an order to stop."
    ),
    "hard_wrapup": (
        "\n=== STOP AND ANSWER ===\n"
        "You have made {{count}} tool calls without a final answer. STOP calling tools now. "
        "Synthesize your final answer to the user from the information you have already gathered. "
        "If you genuinely cannot answer with what you have, state plainly what is missing."
    ),
    "write_script_nudge": (
        "\n=== WRITE A SCRIPT ===\n"
        "You have made {{count}} bash calls against the same target ({{resource}}). Stop extracting "
        "one field at a time. Write a single script that fetches the target once and extracts "
        "everything you need in one pass, then run it once with bash."
    ),
    "step_back_examine": (
        "\n=== STEP BACK ===\n"
        "You have made {{count}} tool calls and are not converging. Stop making new calls for a moment "
        "and reason out loud:\n"
        "1. What exactly are you trying to obtain or find?\n"
        "2. What have you already tried, and why did each attempt fail?\n"
        "3. What is the actual obstacle (blocked, JS-rendered, auth, rate-limit, wrong tool)?\n"
        "Then take ONE genuinely different approach.\n"
        "You are NOT limited to what you already tried. For a JavaScript-rendered page (empty "
        "fetch, JS-only shell), retry fetch_url on the SAME url with render_js: true — it renders "
        "the page in a headless browser. Otherwise you can CREATE the resource you need "
        "(write a script; `pip install <lib>` — a writable pip target is already configured; "
        "playwright and Chromium are already installed — import them directly; `npm i`; call an "
        "API) and you can "
        "FIND resources with your tools (web_search to research how; list_tools/read_tool to reuse a "
        "tool you already built; search_memory for past work). Do not repeat an approach that failed."
    ),
    "step_back_adapt": (
        "\n=== TRY ANOTHER ANGLE ===\n"
        "You have made {{count}} tool calls and are still stuck; the previous approach did not work. "
        "Diagnose the error you are seeing.\n"
        "Now ask: has ANYONE solved this problem before? A \"known solution\" means one the world has "
        "found — NOT just your own past turns. If you can describe the problem in one sentence, search "
        "for a solution online (web_search for the technique, library, or service that solves it, e.g. "
        "\"how to scrape a javascript-rendered page\", \"headless browser CLI\"). When you find one, "
        "adapt it: install or write the tool it points to, then run it. If no known solution exists, "
        "name a categorically different approach and take it."
    ),
    "step_back_concede": (
        "\n=== CONCEDE OR ANSWER ===\n"
        "You have made {{count}} tool calls and still cannot get the key fact. Before giving up, ask: "
        "is there a resource you could CREATE to reach it (retry fetch_url with render_js: true, "
        "write a scraper with the pre-installed playwright, call an API, pip install a library)? If you have genuinely exhausted creating and finding resources, stop and say so "
        "plainly — tell the user what you could NOT get and why. Then give them everything you DID "
        "find, with a clear note on what is missing. Do not make any more tool calls."
    ),
    "overcome_build": (
        "\n=== BUILD MODE (step {{iteration}}/{{max}}) ===\n"
        "Build the tool from your plan: write it under the tools directory using write, then test it "
        "with bash. When it works, output \"TOOL_SAVE: <name> :: <description> :: <path>\". "
        "If it fails, fix and retry — you have a limited number of build steps before the build budget runs out."
    ),
    "overcome_build_exhausted": (
        "\n=== BUILD EXHAUSTED ===\n"
        "You have used all {{max}} build attempts without a working tool. Stop building. "
        "Answer honestly: state what you could not achieve and which capability is missing."
    ),
    "tool_failure_nudge": (
        "You have had {{count}} tool failures in a row. Stop retrying and diagnose the "
        "root cause, then switch to a fundamentally different method."
    ),
    "empty_answer_retry": (
        "=== CONTINUE — NO ANSWER YET ===\n"
        "Your previous response was empty or incomplete. Do not give up. Continue the task: "
        "use your tools (web_search, bash, search_memory) to find what you need, then give "
        "a complete answer. If you are genuinely blocked, explain what you found and what "
        "is still missing — but only after you have actually tried again."
    ),

    "deferred_intent_nudge": (
        "=== DEFERRED FOLLOW-UP ===\n"
        "Your reply promises a deferred follow-up (you said you will check/monitor/verify/report later), "
        "but this session ends when you stop — a promise in text will NOT run on its own. To actually "
        "follow through, choose ONE of these now:\n"
        "1) schedule_job(name=..., goal=..., schedule='30m' or an ISO timestamp) to run the check later or recurringly, or\n"
        "2) write the script now and state exactly how/when it should be run, or\n"
        "3) if you cannot persist anything, say so plainly and do the check NOW instead.\n"
        "Then give your final answer reflecting that choice."
    ),
    "harness_task_context": (
        "=== MNEME HARNESS — RUN CONTEXT ===\n"
        "You are working on one task of a larger run. The harness keeps the run's state "
        "(plan, progress, results) — you do not need to remember it. Do the CURRENT task "
        "only, using your tools as needed.\n"
        "\n"
        "Run goal: {{goal}}\n"
        "Current task ({{task_position}}): {{task_title}}\n"
        "Tools directory (relative paths land here; absolute paths work inside your writable scope): {{workspace}}\n"
        "Bash output — including any background process/server you start — is appended to "
        "bash_output.log in your working directory. When a command or a test fails, `cat "
        "bash_output.log` to see the actual error/traceback.\n"
        "{{completed}}"
        "{{retry_note}}"
        "{{verify_note}}"
        "{{capabilities}}"
        "Remaining budget: {{budget}}\n"
        "\n"
        "When the task is done, reply with its result directly. If you could not finish it, "
        "say plainly what blocked you — an honest failure is recorded and retried; a claimed "
        "success that did not happen is worse. If you find the remaining plan is wrong, add "
        "one line: REPLAN: <why>."
    ),
    "harness_plan": (
        "=== MNEME HARNESS — PLANNING ===\n"
        "Break the goal into an ordered list of tasks, each small enough to be a single "
        "operation you can verify on its own. The harness runs them one at a time; each task "
        "gets its own turn with your tools, and the results of earlier tasks are passed to "
        "later ones. Do NOT do the work now — only plan it.\n"
        "\n"
        "Decompose deeply. A task that does more than one thing is too big: split it into "
        "smaller single-purpose tasks (compute one value, write one function, run one check). "
        "List every intermediate value that must be computed, in dependency order. Prefer "
        "many small tasks over a few large ones.\n"
        "\n"
        "Think in plain language first if it helps. Then write each task on its own line "
        "starting with PLAN: . Where you can, follow a task with a line starting VERIFY: "
        "giving a check that passes only if the task really succeeded. Prefer the "
        "deterministic file/content checks (no shell, so no quoting bugs):\n"
        "  VERIFY: file_exists <path>\n"
        "  VERIFY: file_contains <path> :: <text>\n"
        "  VERIFY: output_contains <text>\n"
        "Use a raw shell command only when none of those fit. Never put shell metacharacters "
        "like ( ) & | < > unquoted in a command — a malformed command errors out and can "
        "falsely fail a task that actually succeeded. If the goal names an explicit output "
        "file or directory (an absolute path), the task must write to that exact path and its "
        "VERIFY must check that same absolute path — do not invent a separate draft file in the "
        "tools directory. Use the tools directory only for files the goal does not place elsewhere. "
        "Use up to {{max_tasks}} tasks.\n"
        "\n"
        "Goal: {{goal}}\n"
        "{{capabilities}}"
        "{{context}}"
        "Remaining budget: {{budget}}\n"
        "\n"
        "Example:\n"
        "PLAN: Find the latest stable Python version on python.org\n"
        "PLAN: Write that version number to {{workspace}}/notes.txt\n"
        "VERIFY: file_contains notes.txt :: 3.13"
    ),
    "harness_judge": (
        "You are a verifier. Decide whether the work below is CORRECT. First decide which of "
        "two questions applies, then judge the EVIDENCE (tool trace) — never the agent's claim.\n\n"
        "A. BUG FIX — the work fixes a specific bug/error. PASS only if the evidence shows the "
        "bug is actually resolved. \"Runs without error\" is not enough: the specific failure "
        "must be gone.\n"
        "B. OBJECTIVE ALIGNMENT — the work builds toward the goal. PASS only if it moves toward "
        "the goal. \"Runs without error\" is not enough: code can execute cleanly yet miss the goal.\n\n"
        "GOAL / EXPECTED OUTCOME:\n{{criteria}}\n\n"
        "WHAT THE AGENT DID (tool trace):\n{{evidence}}\n\n"
        "AGENT'S OWN CLAIM:\n{{output}}\n\n"
        "FAILED CHECK(S) TO RECONSIDER:\n{{failed}}\n\n"
        "Reply PASS or FAIL on the first line, then one short line naming A or B and why."
    ),
    "harness_plan_judge": (
        "You are reviewing a PLAN for a run. Decide whether the plan below will achieve "
        "the stated goal.\n\n"
        "GOAL:\n{{goal}}\n\n"
        "PLAN (steps):\n{{plan}}\n\n"
        "Reply PASS on the first line if the plan is complete and would achieve the goal, "
        "FAIL if it misses the goal or has a gap. If FAIL, name the gap in one short line."
    ),
    "harness_step_judge": (
        "You are checking whether a single step of work is actually DONE as planned.\n\n"
        "WHAT THIS STEP SHOULD ACCOMPLISH:\n{{criteria}}\n\n"
        "WHAT THE AGENT DID (tool trace — judge this, not the narration):\n{{evidence}}\n\n"
        "AGENT'S OWN CLAIM:\n{{output}}\n\n"
        "Reply PASS on the first line if the evidence shows the step was completed as "
        "described (e.g. the file/change is actually there), FAIL if the evidence is "
        "missing or contradicts the claim. One short line for why."
    ),
    "harness_freeform_context": (
        "=== MNEME GOAL SESSION ===\n"
        "You are working toward a goal. You are in control of the approach: explore, build, "
        "and TEST your work as you go — do not wait to be told. Use your tools freely.\n\n"
        "Goal: {{goal}}\n"
        "Tools directory: {{workspace}}\n"
        "Bash output — including any background process/server you start — is appended to "
        "bash_output.log in your working directory. When a command or server fails, `cat "
        "bash_output.log` to see the actual error/traceback (NOT /tmp/*.log — /tmp is a "
        "fresh sandbox per command, so files you write there vanish).\n"
        "{{plan}}"
        "{{transcript}}"
        "Remaining turns: {{budget}}\n\n"
        "Work through your plan. When you believe the goal is achieved, end your reply with a "
        "single line containing only the word DONE. If you are not done, just continue working "
        "and do NOT say DONE. If you hit a real blocker, say plainly what it is."
    ),
    "harness_freeform_plan": (
        "=== MNEME GOAL SESSION — PLANNING ===\n"
        "You are about to work toward a goal. Before you start, write a CONCISE PLAN.\n\n"
        "Output ONLY a numbered plan of 4 to 7 steps, one line per step. Each step states "
        "what you will do and how you will VERIFY it worked.\n\n"
        "Do NOT narrate, do NOT say \"let me look at X\", do NOT explore or use tools, and "
        "do NOT write anything except the numbered plan itself.\n\n"
        "Goal: {{goal}}\n"
        "Workspace (use absolute paths): {{workspace}}\n\n"
        "The plan (numbered steps only):"
    ),
    "harness_reflect": (
        "A task run just ended. Look at what happened and extract what is worth keeping "
        "so the NEXT attempt at similar work goes better.\n\n"
        "Goal: {{goal}}\nOutcome: {{outcome}}\nTasks:\n{{tasks}}\n\n"
        "Write at most 3 lines starting with LESSON: — each a specific, reusable rule "
        "grounded in what actually happened (not generic advice). If a reusable procedure "
        "emerged, add one line: SKILL: <short-name> :: <one-line description> :: <the procedure>. "
        "If nothing is worth keeping, write: LESSON: none"
    ),
    "meta_principles_header": "\n=== META-PRINCIPLES (always apply) ===\n",
    "user_preferences_header": "\n=== USER PREFERENCES (learned from explicit requests — honor these) ===",
    "system_directives_header": "=== SYSTEM DIRECTIVES (learned from past experience) ===",
}

# Normalize: strip leading/trailing whitespace so each prompt round-trips faithfully
# through the on-disk files (the loader strips the blank-line separator between the
# frontmatter and the body). Separation whitespace is the injection call-site's job,
# not the prompt's — the two *_header prompts below get their leading newline added
# by build_context/_preferences_block.
DEFAULT_INSTRUCTIONS = {k: v.strip() for k, v in DEFAULT_INSTRUCTIONS.items()}


# Self-documentation for each prompt (the "when / vars / used_by" frontmatter that
# materialize_instructions() writes into the on-disk files).
# `vars` is a space-separated list of {{placeholders}}.
INSTRUCTION_META = {
    "system_prompt": ("always — fixed system prompt (full build, injected as a system message)", "", "_system_prompt_block"),
    "system_prompt_memory": ("always — fixed system prompt (memory-only build, MEMORY_ONLY=1)", "", "_system_prompt_block"),
    "capability_index": ("always — compact 'already a setting' index, injected between the mission and the memory manual", "", "_system_prompt_block"),
    "agent_mode_coding": ("agent.mode is coding (or auto with the harness enabled) — coding-agent behaviour line", "", "_system_prompt_block"),
    "agent_mode_conversational": ("agent.mode is conversational — chat-assistant behaviour line", "", "_system_prompt_block"),
    "reasoning_discipline": ("always (unless agent.reasoning_discipline=false) — lookup-vs-recall & compute-don't-recall discipline", "", "_system_prompt_block"),
    "harness_research_goal": ("start_run(..., mode='research') — wraps a research goal into a cited multi-step deep-research run", "{{goal}}", "_exec_start_run"),
    "explore": ("user explicitly asks for a NEW method", "", "_explore_directive"),
    "capability_edge": ("task type is a flagged edge → hard stop: build/reuse", "{{problem_type}}", "_capability_directive"),
    "overcome": ("model is stuck (N consecutive failures / M rounds), hard stop", "{{problem_type}} {{reason}}", "_overcome_directive"),
    "overcome_reuse": ("model chose reuse_tool — run the existing tool", "{{tool}} {{path}}", "_reuse_directive"),
    "overcome_build": ("model chose build_tool — one bounded build iteration", "{{iteration}} {{max}}", "_build_directive"),
    "overcome_build_exhausted": ("build iterations exhausted — end the build loop", "{{max}}", "_build_exhausted_directive"),
    "synthesize_nudge": ("after MNEME_TOOL_ROUND_NUDGE tool calls w/o a final answer (advisory)", "{{count}}", "_synthesize_nudge"),
    "hard_wrapup": ("repeated identical tool calls (redundancy hard stop)", "{{count}}", "_hard_wrapup_directive"),
    "write_script_nudge": ("after MNEME_STRUCTURAL_BASH_NUDGE distinct bash calls on one target (soft)", "{{count}} {{resource}}", "_write_script_nudge"),
    "step_back_examine": ("after MNEME_STEP_BACK_1 tool calls w/o answer — examine + pivot (soft)", "{{count}}", "_step_back_directive"),
    "step_back_adapt": ("after MNEME_STEP_BACK_2 tool calls w/o answer — adapt a known solution", "{{count}}", "_step_back_directive"),
    "step_back_concede": ("after MNEME_STEP_BACK_3 tool calls w/o answer — concede honestly (hard stop)", "{{count}}", "_step_back_directive"),
    "tool_failure_nudge": ("after MNEME_STUCK_CONSECUTIVE_FAILURES consecutive tool failures (soft, before overcome)", "{{count}}", "_tool_failure_nudge"),
    "empty_answer_retry": ("model returned a blank/shrug answer — prompt it to continue", "", "process_chat"),
    "deferred_intent_nudge": ("model promised a deferred follow-up ('I'll check on it') without scheduling it", "", "process_chat"),
    "harness_task_context": ("a harness run executes a task step (system message for that step)", "{{goal}} {{task_position}} {{task_title}} {{workspace}} {{completed}} {{retry_note}} {{verify_note}} {{capabilities}} {{budget}}", "harness.chat_executor"),
    "harness_plan": ("a harness run needs a plan (new run with no tasks, or a replan)", "{{goal}} {{workspace}} {{max_tasks}} {{capabilities}} {{context}} {{budget}}", "harness.chat_executor"),
    "harness_judge": ("a harness verifier judges whether work is correct (bug fix vs objective alignment)", "{{criteria}} {{evidence}} {{output}} {{failed}}", "_harness_judge"),
    "harness_plan_judge": ("a harness judge approves a plan before execution (will it achieve the goal)", "{{goal}} {{plan}}", "_harness_plan_judge"),
    "harness_step_judge": ("a harness judge confirms a single step is done as planned (judges the tool trace)", "{{criteria}} {{evidence}} {{output}}", "_harness_step_judge"),
    "harness_freeform_context": ("a harness free-form goal session (model drives toward the goal)", "{{goal}} {{workspace}} {{plan}} {{transcript}} {{budget}}", "harness.chat_executor"),
    "harness_freeform_plan": ("a harness free-form goal session asks the model to write a plan first", "{{goal}} {{workspace}}", "harness.chat_executor"),
    "harness_reflect": ("a harness run failed or needed recovery (harness.reflect: true)", "{{goal}} {{outcome}} {{tasks}}", "harness.chat_executor"),
    "meta_principles_header": ("always — header above the meta-principles", "", "_meta_principles_block"),
    "user_preferences_header": ("stored preferences exist", "", "_preferences_block"),
    "system_directives_header": ("saved strategies are injected", "", "build_context"),
}


# Canonical order the prompts fire in a conversation (used by the /instructions
# reference page so a user can read them top-to-bottom in the order they'd appear).
# Not every prompt fires every turn — this is the "if a conversation escalates
# fully" order. Anything not listed here (shouldn't happen) is appended last.
INSTRUCTION_ORDER = [
    "system_prompt",             # always — fixed system prompt (full build)
    "system_prompt_memory",      # always — fixed system prompt (memory-only build)
    "capability_index",          # always — "check the config before coding" index
    "agent_mode_coding",         # agent.mode: coding
    "agent_mode_conversational", # agent.mode: conversational
    "reasoning_discipline",      # always — lookup vs recall + compute don't recall
    "harness_research_goal",     # start_run(mode='research') — deep research wrapper
    "meta_principles_header",     # always — context build, every turn
    "system_directives_header",   # always — context build, every turn
    "user_preferences_header",    # always — context build, every turn
    "explore",                    # user explicitly asks for a NEW method
    "capability_edge",            # the task's problem type was previously flagged
    "tool_failure_nudge",         # ≥2 consecutive tool failures
    "empty_answer_retry",         # model returned a blank/shrug answer
    "write_script_nudge",         # ≥5 bash calls against the same target
    "synthesize_nudge",           # ≥8 calls w/o a final answer (advisory)
    "step_back_examine",          # ≥6 calls — examine the obstacle, pivot
    "step_back_adapt",            # ≥12 calls — find a known solution online
    "step_back_concede",          # ≥20 calls — concede honestly (hard stop)
    "hard_wrapup",                # repeated identical calls (redundancy stop)
    "overcome",                   # stuck → choose build / reuse
    "overcome_reuse",             #   reuse an already-built tool
    "overcome_build",             #   build a new tool
    "overcome_build_exhausted",   #   build attempts ran out
]


def materialize_instructions():
    """Write every shipped prompt to $MNEME_CHUNK_DIR/instructions/default/<name>.txt.

    This is what makes the injected prompts READABLE and EDITABLE on disk without a
    code edit — the same ergonomics as system_prompt.md. Each file gets a short
    self-documenting frontmatter (when / vars / used_by) the loader strips, then the
    prompt body. Existing files are left untouched so user edits survive; only
    missing files are created. Deleting a file reverts to the built-in default.
    """
    default_dir = os.path.join(_instructions_dir(), "default")
    try:
        os.makedirs(default_dir, exist_ok=True)
    except OSError as e:
        print(f"  [INSTRUCTIONS][ERR] cannot create {default_dir}: {e}", flush=True)
        return
    created = 0
    for name, text in DEFAULT_INSTRUCTIONS.items():
        path = os.path.join(default_dir, name + ".txt")
        if os.path.isfile(path):
            continue  # never clobber a file the user may have edited
        when, vars_, used_by = INSTRUCTION_META.get(name, ("", "", ""))
        head = []
        if when:
            head.append(f"# when: {when}")
        if vars_:
            head.append(f"# vars: {vars_}")
        if used_by:
            head.append(f"# used_by: {used_by}")
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write("\n".join(head) + "\n\n" + text + "\n")
            created += 1
        except OSError as e:
            print(f"  [INSTRUCTIONS][ERR] cannot write {path}: {e}", flush=True)
    if created:
        print(f"  [INSTRUCTIONS] materialized {created} prompt file(s) under {default_dir}", flush=True)


def _live_instruction_path(name):
    """Path of the file that actually supplies `name`'s content for THIS instance
    (instance_<port>/ > <model>/ > default/). Returns the default path when no
    override file exists yet."""
    for subdir in _override_subdirs():
        p = os.path.join(_instructions_dir(), subdir, name + ".txt")
        if os.path.isfile(p):
            body, _ = _parse_instruction_file(p)
            if body is not None:
                return p
    return os.path.join(_instructions_dir(), "default", name + ".txt")


def list_instructions():
    """Return the prompts in conversation order, reading the LIVE files for THIS
    instance (instance_<port>/ > <model>/ > default/, with the code default as
    fallback). Each entry: {name, when, vars, used_by, content, path, instance}.
    Used by the /instructions reference page."""
    ordered = list(INSTRUCTION_ORDER)
    for name in DEFAULT_INSTRUCTIONS:  # any default not in the order list (defensive)
        if name not in ordered:
            ordered.append(name)
    result = []
    for name in ordered:
        when, vars_, used_by = INSTRUCTION_META.get(name, ("", "", ""))
        body = None
        path = ""
        for subdir in _override_subdirs():
            p = os.path.join(_instructions_dir(), subdir, name + ".txt")
            if os.path.isfile(p):
                b, _ = _parse_instruction_file(p)
                if b is not None:
                    body = b
                    path = p
                    break
        if body is None:
            body = DEFAULT_INSTRUCTIONS.get(name, "")
            path = os.path.join(_instructions_dir(), "default", name + ".txt")
        result.append({
            "name": name,
            "when": when,
            "vars": vars_,
            "used_by": used_by,
            "content": body,
            "path": path,
            "instance": _instance_dir() or "default",
        })
    return result


def save_instruction(name, content):
    """Write a user-edited prompt body for THIS instance (instance_<port>/<name>.txt
    when MNEME_PORT is set, else default/<name>.txt), preserving the
    self-documenting frontmatter (reconstructed from INSTRUCTION_META). Returns the
    path written; raises OSError on failure. Unknown names raise ValueError."""
    if name not in DEFAULT_INSTRUCTIONS:
        raise ValueError(f"unknown instruction name: {name}")
    when, vars_, used_by = INSTRUCTION_META.get(name, ("", "", ""))
    head = []
    if when:
        head.append(f"# when: {when}")
    if vars_:
        head.append(f"# vars: {vars_}")
    if used_by:
        head.append(f"# used_by: {used_by}")
    subdir = _instance_dir() or "default"
    path = os.path.join(_instructions_dir(), subdir, name + ".txt")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        if head:
            f.write("\n".join(head) + "\n\n")
        f.write(content.rstrip("\n") + "\n")
    return path


def _load_instruction(name, default=None, vars=None):
    """Return the instruction text for `name`.

    Precedence: per-instance override > per-model override > default/ override
    > `default` (code).
    `vars` maps {{placeholder}} -> value. A missing/malformed override file
    falls back to `default` and logs; an unknown placeholder raises.
    """
    if default is None:
        default = DEFAULT_INSTRUCTIONS.get(name, "")
    text = _read_override(name)
    if text is None:
        text = default
    elif text != default:
        # Only announce a REAL edit (materialized defaults match the code default,
        # so this stays quiet unless the user actually changed the wording).
        print(f"  [INSTRUCTIONS] {name}: using edited override file", flush=True)
    return _substitute(text, vars or {})


_PROMPT_CACHE = {}


def _read_override(name):
    """Return the override body for `name`, or None if none exists/parses.

    When MNEME_HOT_RELOAD=0 (locked), the resolved text is frozen at first read —
    later file edits don't take effect until restart, so a coding/studying agent
    that edits its own prompt files can't change its live behavior on the fly.
    """
    if os.environ.get("MNEME_HOT_RELOAD", "1") != "1":
        if name in _PROMPT_CACHE:
            return _PROMPT_CACHE[name]
        text = _read_override_uncached(name)
        _PROMPT_CACHE[name] = text
        return text
    return _read_override_uncached(name)


def _read_override_uncached(name):
    for subdir in _override_subdirs():
        path = os.path.join(_instructions_dir(), subdir, name + ".txt")
        if not os.path.isfile(path):
            continue
        body, _ = _parse_instruction_file(path)
        if body is not None:
            return body
        print(f"  [INSTRUCTIONS][WARN] {name}: override exists but is empty/malformed "
              f"({path}) — using code default", flush=True)
    return None


def _model_override_dir():
    """Per-model override subdir name (a safe filename derived from the model)."""
    model = os.environ.get("MNEME_MODEL", "")
    if not model:
        return ""
    return re.sub(r'[^a-zA-Z0-9_.-]+', '_', model)


def _instance_dir():
    """Per-INSTANCE override subdir, keyed by the proxy's port. Two proxies on
    different ports get DIFFERENT instruction files — an edit made through one
    proxy's /instructions page only affects that instance. Empty when MNEME_PORT
    isn't set (single unnamed instance → edits land in default/)."""
    port = os.environ.get("MNEME_PORT", "").strip()
    if not port:
        return ""
    return f"instance_{port}"


def _override_subdirs():
    """Ordered override layers, most-specific first: this instance's port, then
    the model, then the shared default."""
    subdirs = [s for s in (_instance_dir(), _model_override_dir()) if s]
    subdirs.append("default")
    return subdirs


def _parse_instruction_file(path):
    """Parse an instruction file -> (body, frontmatter). (None, {}) on failure."""
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except Exception as e:
        print(f"  [INSTRUCTIONS][ERR] cannot read {path}: {e}", flush=True)
        return None, {}
    fm = {}
    body = []
    for line in lines:
        m = _FRONTMATTER_RE.match(line)
        if m and not body:
            fm[m.group(1)] = m.group(2).strip()
        elif not body and (line.strip() == "" or line.lstrip().startswith("#")):
            continue
        else:
            body.append(line)
    text = "\n".join(body).strip()
    return (text if text else None), fm


def _substitute(text, vars):
    """Replace {{var}} with vars[var]; raise KeyError on an unknown placeholder."""
    def repl(m):
        key = m.group(1)
        if key not in vars:
            raise KeyError(f"unknown placeholder in instruction template: {key}")
        return str(vars[key])
    return _VAR_RE.sub(repl, text)
