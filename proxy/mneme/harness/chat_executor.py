"""Step executor that runs a harness task through the proxy's own agent turn.

Reuse, not replacement: one harness step = one ``process_chat`` call, so a run
gets memory retrieval/injection, the server-side tool loop, provenance grading
and archiving exactly as a chat turn does. This module only:

  - builds the step's messages (a short run-context system message + the task),
  - decides success from what the HARNESS observed (grade, done_reason, empty
    output, unexecutable tool calls) — never from the model saying "done",
  - maps the turn's tool trace into ledger tool calls.

``process_chat`` keeps turn-scoped module globals (cancel flag, injected ids,
staging), so harness steps are serialized through one lock. A concurrent chat
request can still interleave with a step (as two chat requests already can);
see docs/harness/00-architecture-audit.md §7.
"""

from __future__ import annotations

import threading
from typing import Callable, Optional

from mneme.harness.engine import PlanContext, StepContext, StepResult
from mneme.harness.planning import MAX_TASKS, PlanResult, find_replan, parse_plan, parse_reflection

_OBS_CHARS = 600
_WATCH_INTERVAL = 0.5
_FAIL_DONE_REASONS = {"cancelled", "error", "timeout"}


def _classify(result_text: str, blocked: bool) -> str:
    if blocked:
        return "blocked"
    try:
        from mneme.tool_trail import _classify_tool_outcome
        cls = _classify_tool_outcome(result_text or "")
    except Exception:
        cls = None
    return {"SUCCESS": "success", "FAILURE": "failure"}.get(cls[0], "") if cls else ""


def _budget_line(remaining: dict) -> str:
    parts = [f"{k.replace('max_', '')}={v:g}" if isinstance(v, float) else f"{k.replace('max_', '')}={v}"
             for k, v in (remaining or {}).items() if v is not None]
    return ", ".join(parts) or "unlimited"


def run_grant(run: dict):
    """The run's tool permission grant (None = unrestricted, same power as chat)."""
    g = (run.get("permissions") or {}).get("grant")
    return set(g) if g is not None else None


def capability_text(engine, run: dict, query: str, brief: bool = False):
    cap = getattr(engine, "capabilities", None)
    if cap is None:
        return "", []
    pinned = (run.get("meta") or {}).get("skills") or []
    text, chosen = cap.build(f"{query}\n{' '.join(pinned)}", grant=run_grant(run), brief=brief)
    return text, chosen


def _artifacts_note(ws) -> str:
    if ws is None:
        return ""
    return (
        f"\nMaster project folder: {ws.path}\n"
        f"  - workspace/  (cwd for bash, relative write/edit_file): {ws.dir('workspace')}\n"
        f"  - _shared/    (stable references, specs, templates): {ws.dir('_shared')}\n"
        f"  - stages/     (numbered task folders with CONTEXT.md, output/, check.md): {ws.dir('stages')}\n"
        f"  - artifacts/  (final deliverables): {ws.dir('artifacts')}"
    )


def _workspace_dir(ws) -> str:
    # Each run is self-contained inside its master project folder (<runs_root>/<run_id>/workspace).
    # Falls back to TOOLS_DIR only when no per-run workspace is configured.
    if ws is not None:
        return ws.ensure().dir("workspace")
    try:
        from mneme.tools import TOOLS_DIR
        return TOOLS_DIR
    except Exception:
        import os
        cd = os.environ.get("MNEME_CHUNK_DIR", "~/mneme/chunks")
        return os.path.join(os.path.expanduser(cd), "tools")


def build_task_messages(ctx: StepContext, _load_instruction: Optional[Callable] = None) -> list:
    if _load_instruction is None:
        from mneme.instructions import _load_instruction
    tasks = ctx.engine.ledger.list_tasks(ctx.run["run_id"])
    position = f"{ctx.task['seq'] + 1} of {len(tasks)}"
    completed = ""
    if ctx.observations:
        lines = []
        for i, o in enumerate(ctx.observations, 1):
            res = " ".join((o.get("result") or "").split())
            if len(res) > _OBS_CHARS:
                res = res[:_OBS_CHARS] + " …"
            lines.append(f"  {i}. {o['title']} — {res or '(no output)'}")
        completed = "Completed so far:\n" + "\n".join(lines) + "\n"
    retry_note = ""
    if ctx.attempt > 1 and ctx.task.get("error"):
        # Neutral, result-driven wording. "failed" + "Try a different approach"
        # reads as "you messed up, pivot" to the model's connotation, which made
        # it swap a working tool for another on a false grade. State the result
        # and let the model decide.
        retry_note = (f"Attempt {ctx.attempt}. Previous attempt result: "
                      f"{ctx.task['error'][:400]}\n")
        # On a failed step, surface the saved strategies for THIS problem type —
        # a known technique for the class of problem the step belongs to, not
        # strategies for unrelated problems (a web-scrape playbook never injects
        # into a math task). Grade-first, cheapest wins.
        try:
            from mneme.capability import _classify_problem_type, _strategies_for
            ptype = _classify_problem_type(
                (ctx.task.get("title") or "") + "\n" + (ctx.task.get("error") or ""))
            for s in _strategies_for(ptype):
                retry_note += f"\nKnown approach for '{ptype}' problems: {s[:400]}\n"
        except Exception:
            pass
    checks = (ctx.task.get("meta") or {}).get("verify") or []
    verify_note = ""
    if checks:
        what = [c.get("command") or f"{c['type']} {c.get('path') or c.get('text') or c.get('pattern')}"
                for c in checks]
        verify_note = ("The harness will verify this task afterwards with: "
                       + "; ".join(what)[:400] + "\n")
    stage_note = ""
    if ctx.workspace is not None:
        sdir = ctx.workspace.stage_dir(ctx.task.get("seq", 0), ctx.task.get("title") or "task")
        stage_note = (
            f"\nStage contract: {sdir}/CONTEXT.md\n"
            f"Stage output dir: {sdir}/output\n"
            f"Keep all files for this project inside {ctx.workspace.path} "
            f"(working code in workspace/, stage deliverables in {sdir}/output, shared refs in _shared/)."
        )
    system = _load_instruction("harness_task_context", vars={
        "goal": ctx.run["goal"], "task_position": position, "task_title": ctx.task["title"],
        "workspace": _workspace_dir(ctx.workspace) + _artifacts_note(ctx.workspace) + stage_note,
        "verify_note": verify_note,
        "capabilities": capability_text(ctx.engine, ctx.run, ctx.task.get("instructions") or ctx.task["title"])[0],
        "completed": completed, "retry_note": retry_note,
        "budget": _budget_line(ctx.budget_remaining),
    })
    msgs = [{"role": "system", "content": system},
            {"role": "user", "content": ctx.task.get("instructions") or ctx.task["title"]}]
    if ctx.note:
        # A user note injected via /note — steer the model without replanning.
        msgs.append({"role": "user", "content": "Note from the user:\n" + ctx.note})
    return msgs


def make_chat_executor(process_chat: Callable, *, lock: Optional[threading.Lock] = None,
                       _load_instruction: Optional[Callable] = None) -> Callable[[StepContext], StepResult]:
    lock = lock or threading.Lock()

    def execute(ctx: StepContext) -> StepResult:
        messages = build_task_messages(ctx, _load_instruction)
        stop = threading.Event()     # this step's private cancel event (see _scoped_process_chat)
        done = threading.Event()

        def watch():                 # turn a pause/cancel request into a mid-step interrupt
            while not done.wait(_WATCH_INTERVAL):
                try:
                    if ctx.should_stop():
                        stop.set()
                        return
                except Exception:
                    return
        watcher = threading.Thread(target=watch, name="mneme-step-watch", daemon=True)
        with lock:
            watcher.start()
            try:
                if ctx.workspace is not None:
                    from mneme.tools import run_workspace_scope
                    with run_workspace_scope(ctx.workspace.ensure().dir("workspace"), ctx.workspace.path):
                        r = process_chat(messages, session_id=f"run:{ctx.run['run_id']}", tools=None,
                                         cancel_event=stop, tool_grant=run_grant(ctx.run)) or {}
                else:
                    r = process_chat(messages, session_id=f"run:{ctx.run['run_id']}", tools=None,
                                     cancel_event=stop, tool_grant=run_grant(ctx.run)) or {}
            finally:
                done.set()
        content = (r.get("content") or "").strip()
        grade = r.get("_grade", "C")
        done_reason = r.get("done_reason") or ""
        calls = [{
            "tool": t.get("tool", "?"),
            "args": t.get("args") or {},
            "result": t.get("result") or "",
            "status": _classify(t.get("result") or "", bool(t.get("blocked"))),
            "elapsed_ms": t.get("elapsed_ms") or 0,
        } for t in (r.get("tool_trace") or [])]
        meta = {"grade": grade, "done_reason": done_reason,
                "skills": capability_text(ctx.engine, ctx.run, ctx.task.get("instructions") or ctx.task["title"])[1],
                "problem_type": r.get("problem_type", ""),
                "context_injected": bool(r.get("context_injected"))}
        if stop.is_set():
            return StepResult(output=content, ok=False, model_calls=1, tool_calls=calls,
                              meta={**meta, "interrupted": True},
                              error="interrupted by a pause/cancel request")
        unexecuted = [((tc.get("function") or {}).get("name") or "?") for tc in (r.get("tool_calls") or [])]
        if unexecuted:
            return StepResult(output=content, ok=False, model_calls=1, tool_calls=calls, meta=meta,
                              error=f"model called tools the harness cannot execute: {', '.join(unexecuted)}")
        if done_reason in _FAIL_DONE_REASONS:
            return StepResult(output=content, ok=False, model_calls=1, tool_calls=calls, meta=meta,
                              error=f"model turn ended with done_reason={done_reason}")
        if not content:
            return StepResult(output="", ok=False, model_calls=1, tool_calls=calls, meta=meta,
                              error="empty model output")
        if grade == "F" and not calls:
            # Only a PURE-CONTENT turn (no tools used) can fail on provenance. A
            # tool step is judged by its verification, not by whether its narration
            # carried a [source:] tag — the "fabricated" grade was a false positive
            # that made the model (correctly) pivot away from a working approach.
            # Neutral wording too: "un-cited" names the property, where
            # "failed/fabricated" reads as "you lied" to the model's connotation.
            return StepResult(output=content, ok=False, model_calls=1, tool_calls=calls, meta=meta,
                              error="response was un-cited (no [source:] tag for its claims): " + content[:200])
        return StepResult(output=content, ok=True, model_calls=1, tool_calls=calls, meta=meta,
                          replan=find_replan(content))

    return execute


def _plan_context(pctx: PlanContext) -> str:
    if pctx.mode != "replan":
        return ""
    lines = [f"This is a REPLAN. Reason: {pctx.reason}"]
    done = [t for t in pctx.tasks if t["status"] == "completed"]
    failed = [t for t in pctx.tasks if t["status"] == "failed"]
    left = [t for t in pctx.tasks if t["status"] in ("pending", "running")]
    if done:
        lines.append("Completed (do NOT repeat):")
        lines += [f"  - {t['title']} — {' '.join((t['result'] or '').split())[:_OBS_CHARS]}" for t in done]
    if failed:
        lines.append("Failed:")
        lines += [f"  - {t['title']} — {(t['error'] or '')[:300]}" for t in failed]
    if left:
        lines.append("Not yet done (your new plan replaces these):")
        lines += [f"  - {t['title']}" for t in left]
    lines.append("Plan ONLY the remaining work. Decompose it into the smallest possible steps, "
                 "each a single operation. Split any failed task into smaller single-purpose "
                 "steps instead of retrying it as-is.")
    return "\n".join(lines) + "\n"


def build_plan_messages(pctx: PlanContext, _load_instruction: Optional[Callable] = None) -> list:
    if _load_instruction is None:
        from mneme.instructions import _load_instruction
    system = _load_instruction("harness_plan", vars={
        "goal": pctx.run["goal"], "workspace": _workspace_dir(pctx.workspace),
        "max_tasks": str(MAX_TASKS), "context": _plan_context(pctx),
        "capabilities": capability_text(pctx.engine, pctx.run, pctx.run["goal"], brief=True)[0],
        "budget": _budget_line(pctx.budget_remaining),
    })
    return [{"role": "system", "content": system},
            {"role": "user", "content": f"Plan this goal: {pctx.run['goal']}"}]


def make_chat_planner(process_chat: Callable, *, lock: Optional[threading.Lock] = None,
                      _load_instruction: Optional[Callable] = None) -> Callable[[PlanContext], PlanResult]:
    """Planner that asks the model (through process_chat) for PLAN:/VERIFY: lines.
    Share the executor's lock so planning and task steps never overlap."""
    lock = lock or threading.Lock()

    def plan(pctx: PlanContext) -> PlanResult:
        messages = build_plan_messages(pctx, _load_instruction)
        with lock:
            r = process_chat(messages, session_id=f"run:{pctx.run['run_id']}", tools=None,
                             cancel_event=threading.Event(), tool_grant=run_grant(pctx.run)) or {}
        content = (r.get("content") or "").strip()
        calls = [{"tool": t.get("tool", "?"), "args": t.get("args") or {},
                  "result": t.get("result") or "", "elapsed_ms": t.get("elapsed_ms") or 0,
                  "status": _classify(t.get("result") or "", bool(t.get("blocked")))}
                 for t in (r.get("tool_trace") or [])]
        tasks = parse_plan(content)
        meta = {"grade": r.get("_grade", "C"), "done_reason": r.get("done_reason") or ""}
        if not tasks:
            return PlanResult(ok=False, error="no PLAN: lines in the model's reply", output=content,
                              tool_calls=calls, meta=meta)
        return PlanResult(tasks=tasks, output=content, tool_calls=calls, meta=meta)

    return plan


def make_chat_reflector(process_chat: Callable, *, lock: Optional[threading.Lock] = None,
                        _load_instruction: Optional[Callable] = None) -> Callable:
    """on_finish hook: one reflection turn after a run that failed or needed
    recovery. LESSON: lines become L1 knowledge; SKILL: lines become L2 skill
    proposals (auto-applied, versioned). Costs one model call per such run."""
    lock = lock or threading.Lock()
    if _load_instruction is None:
        from mneme.instructions import _load_instruction

    def reflect(engine, run: dict) -> None:
        evo = getattr(engine, "evolution", None)
        if evo is None:
            return
        failures = engine.ledger.events(run["run_id"], types=["task_failed", "verification_failed"])
        if run["status"] == "completed" and not failures:
            return
        tasks = engine.ledger.list_tasks(run["run_id"])
        summary = "\n".join(f"- [{t['status']}] {t['title']}" + (f" — {t['error'][:200]}" if t["error"] else "")
                            for t in tasks)
        prompt = _load_instruction("harness_reflect", vars={
            "goal": run["goal"], "outcome": run["status"] + (f": {run['error'][:300]}" if run.get("error") else ""),
            "tasks": summary})
        with lock:
            r = process_chat([{"role": "user", "content": prompt}], session_id=f"run:{run['run_id']}",
                             tools=None, cancel_event=threading.Event(), tool_grant=set()) or {}
        lessons, skills = parse_reflection(r.get("content") or "")
        for text in lessons:
            evo.propose("knowledge", f"lesson:{run['run_id']}", text, reason="reflection",
                        evidence=[run["run_id"]], created_by=f"run:{run['run_id']}")
        if "skill" in evo.appliers:
            import json as _json
            for sk in skills:
                cur = engine.skills.get(sk["name"]) if getattr(engine, "skills", None) else None
                body = (cur["body"] + "\n\n" if cur and cur.get("body") else "") + sk["body"]
                evo.propose("skill", sk["name"], _json.dumps({"description": sk["description"], "body": body}),
                            reason="reflection", evidence=[run["run_id"]], created_by=f"run:{run['run_id']}")
        engine.ledger.emit(run["run_id"], "reflected", {"lessons": len(lessons), "skills": len(skills)})

    return reflect


def build_freeform_messages(engine, run, transcript, turn: int, budget_remaining, note: str = "",
                            plan_text: str = "", _load_instruction: Optional[Callable] = None) -> list:
    """Free-form goal session: the model drives toward the goal across turns. Each
    turn gets the goal + the plan + the accumulated progress transcript, so it remembers
    what it already tried without the harness prescribing tasks or verification."""
    if _load_instruction is None:
        from mneme.instructions import _load_instruction
    ws = engine.workspace(run["run_id"])
    plan_block = ("Your plan:\n" + plan_text.strip() + "\n\n") if plan_text else ""
    transcript_text = ""
    if transcript:
        lines = []
        for t in transcript:
            content = " ".join((t.get("content") or "").split())
            if len(content) > 700:
                content = content[:700] + " …"
            lines.append(f"Turn {t['turn']}: {content}")
            if t.get("tool_summary"):
                lines.append(f"  (you ran: {t['tool_summary']})")
            if t.get("repeated"):
                lines.append("  ⚠ you repeated the same actions as the previous turn — stop and change approach.")
            if t.get("judge_feedback"):
                lines.append(f"  (verifier: {t['judge_feedback'][:400]})")
        transcript_text = "Progress so far:\n" + "\n".join(lines) + "\n\n"
    system = _load_instruction("harness_freeform_context", vars={
        "goal": run["goal"],
        "workspace": _workspace_dir(ws) + _artifacts_note(ws),
        "plan": plan_block,
        "transcript": transcript_text,
        "budget": _budget_line(budget_remaining),
    })
    msgs = [{"role": "system", "content": system},
            {"role": "user", "content": f"Goal: {run['goal']}"}]
    if note:
        msgs.append({"role": "user", "content": "Note from the user:\n" + note})
    return msgs


def build_freeform_plan_messages(engine, run, _load_instruction: Optional[Callable] = None) -> list:
    """The one-shot planning turn: ask the model to write a concise plan (read-only
    exploration allowed, no editing yet) before any execution turns."""
    if _load_instruction is None:
        from mneme.instructions import _load_instruction
    ws = engine.workspace(run["run_id"])
    system = _load_instruction("harness_freeform_plan", vars={
        "goal": run["goal"],
        "workspace": _workspace_dir(ws),
    })
    return [{"role": "system", "content": system},
            {"role": "user", "content": f"Goal: {run['goal']}\n\nWrite your plan now."}]


def make_chat_freeform_executor(process_chat: Callable, *, lock: Optional[threading.Lock] = None,
                                _load_instruction: Optional[Callable] = None) -> Callable:
    """Free-form turn executor: one process_chat call per turn (the full agent turn
    with its own tool loop), sharing the executor's lock. `plan=True` runs the planning
    turn instead of an execution turn."""
    lock = lock or threading.Lock()

    def turn(engine, run, transcript, turn_num: int, budget_remaining, note: str = "",
             cancel_event=None, plan: bool = False, plan_text: str = "") -> dict:
        if plan:
            messages = build_freeform_plan_messages(engine, run, _load_instruction)
        else:
            messages = build_freeform_messages(engine, run, transcript, turn_num,
                                               budget_remaining, note, plan_text, _load_instruction)
        grant = run_grant(run)
        if plan:
            # Planning is read-only: intersect the run's grant with read + network
            # so the planner physically cannot write files or run commands (the
            # "no editing yet" promise is enforced, not just prompt text).
            read_grant = {"read-only", "network"}
            grant = read_grant if grant is None else (read_grant & grant)
        ws = engine.workspace(run["run_id"])
        with lock:
            if ws is not None:
                from mneme.tools import run_workspace_scope
                with run_workspace_scope(ws.ensure().dir("workspace"), ws.path):
                    return process_chat(messages, session_id=f"run:{run['run_id']}", tools=None,
                                        cancel_event=cancel_event or threading.Event(),
                                        tool_grant=grant) or {}
            return process_chat(messages, session_id=f"run:{run['run_id']}", tools=None,
                                cancel_event=cancel_event or threading.Event(),
                                tool_grant=grant) or {}
    return turn
