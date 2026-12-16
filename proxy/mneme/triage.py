"""Deterministic, lossless outbound context triage.

Reduces prompt token bloat without LLM summarization or mutating archived
conversation history. Applied only to the outbound `messages` list sent to
the model when `caps.context_triage` (`MNEME_CONTEXT_TRIAGE=1`) is enabled.

Rules:
1. Superseded `read_file` outputs: when the same file (and line range) is read
   more than once in the conversation, only the latest read is kept in full;
   earlier copies are replaced with a one-line stub.
2. Large tool outputs from *completed prior turns* (before the latest user
   message): outputs exceeding `min_chars` are folded to a compact head + tail
   with a one-line marker, while the active turn's tool outputs are never
   folded.
"""

from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Tuple

_DEFAULT_MIN_CHARS = 1200
_HEAD_CHARS = 300
_TAIL_CHARS = 200


def _parse_tool_call_index(messages: List[dict]) -> Dict[str, Tuple[str, dict]]:
    """Map tool_call_id -> (tool_name, parsed_args) from assistant tool_calls."""
    index: Dict[str, Tuple[str, dict]] = {}
    for m in messages:
        if m.get("role") != "assistant":
            continue
        for tc in m.get("tool_calls") or []:
            if not isinstance(tc, dict):
                continue
            tc_id = tc.get("id")
            fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
            name = fn.get("name") or tc.get("name") or ""
            raw_args = fn.get("arguments") if "arguments" in fn else tc.get("arguments")
            args: dict = {}
            if isinstance(raw_args, dict):
                args = raw_args
            elif isinstance(raw_args, str) and raw_args.strip():
                try:
                    parsed = json.loads(raw_args)
                    if isinstance(parsed, dict):
                        args = parsed
                except Exception:
                    args = {}
            if tc_id:
                index[tc_id] = (name, args)
    return index


def _read_file_key(name: str, args: dict) -> Any:
    """Return a hashable key for a read_file call, or None for other tools."""
    if name != "read_file":
        return None
    path = args.get("path")
    if not path:
        return None
    return (str(path), args.get("start"), args.get("end"))


def triage_messages(
    messages: List[dict],
    min_chars: int | None = None,
) -> Tuple[List[dict], Dict[str, int]]:
    """Return a triaged shallow copy of `messages` and a stats dict.

    Never mutates the input list or its message dicts.
    """
    if min_chars is None:
        try:
            min_chars = int(os.environ.get("MNEME_TRIAGE_MIN_CHARS", str(_DEFAULT_MIN_CHARS)))
        except ValueError:
            min_chars = _DEFAULT_MIN_CHARS
    min_chars = max(200, min_chars)

    if not messages:
        return [], {"saved_chars": 0, "superseded_reads": 0, "folded_outputs": 0}

    tc_index = _parse_tool_call_index(messages)

    # Locate the latest user message — tool outputs after it belong to the
    # active turn and are never folded (only superseded read_file duplicates
    # are collapsed).
    last_user_idx = -1
    for i, m in enumerate(messages):
        if m.get("role") == "user":
            last_user_idx = i

    # Pass 1: find the latest occurrence of each read_file(path, start, end)
    latest_read: Dict[Any, int] = {}
    for i, m in enumerate(messages):
        if m.get("role") != "tool":
            continue
        tc_id = m.get("tool_call_id")
        if tc_id and tc_id in tc_index:
            name, args = tc_index[tc_id]
            key = _read_file_key(name, args)
            if key is not None:
                latest_read[key] = i

    # Pass 2: build triaged copy
    out: List[dict] = []
    saved_chars = 0
    superseded_reads = 0
    folded_outputs = 0

    for i, m in enumerate(messages):
        if m.get("role") != "tool" or not isinstance(m.get("content"), str):
            out.append(m)
            continue

        content = m["content"]
        orig_len = len(content)
        tc_id = m.get("tool_call_id")
        name, args = tc_index.get(tc_id, (m.get("name") or "tool", {}))

        # Rule 1: superseded read_file
        rf_key = _read_file_key(name, args)
        if rf_key is not None and latest_read.get(rf_key, i) > i and orig_len > 120:
            path, start, end = rf_key
            rng = f":{start}-{end}" if (start or end) else ""
            stub = (
                f"[triage: superseded read_file({path}{rng}) — "
                f"newer read appears later in this conversation; omitted {orig_len} chars]"
            )
            if len(stub) < orig_len:
                new_m = dict(m)
                new_m["content"] = stub
                out.append(new_m)
                saved_chars += orig_len - len(stub)
                superseded_reads += 1
                continue

        # Rule 2: fold large tool outputs from completed prior turns
        if i < last_user_idx and orig_len > min_chars:
            head = content[:_HEAD_CHARS].rstrip()
            tail = content[-_TAIL_CHARS:].lstrip()
            omitted = orig_len - len(head) - len(tail)
            if omitted > 100:
                folded = (
                    f"{head}\n"
                    f"[triage: folded {omitted} chars from prior-turn {name} output; "
                    f"re-read or search_memory if needed]\n"
                    f"{tail}"
                )
                if len(folded) < orig_len:
                    new_m = dict(m)
                    new_m["content"] = folded
                    out.append(new_m)
                    saved_chars += orig_len - len(folded)
                    folded_outputs += 1
                    continue

        out.append(m)

    return out, {
        "saved_chars": saved_chars,
        "superseded_reads": superseded_reads,
        "folded_outputs": folded_outputs,
    }
