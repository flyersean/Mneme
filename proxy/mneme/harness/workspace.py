"""Per-run master project workspace — every run is self-contained on disk.

    <runs_root>/<run_id>/
        PROJECT.md    high-level index: goal, folder map, and stage table
        _shared/      stable references (specs, schemas, templates) — never polluted by retries
        input/        files handed to the run
        workspace/    working project directory (cwd for bash/write/edit_file during the run)
        stages/       numbered stage folders per planned task (ICM-style):
            01_<slug>/
                CONTEXT.md   task contract: goal, inputs, instructions, output dir, verify rules
                output/      stage deliverables
                check.md     verification gate result (PASS or FAIL: <reason>)
        artifacts/    final results the run produced
        logs/         run-specific logs
        checkpoints/  human-readable mirror of ledger checkpoints (the ledger is authoritative)
"""

from __future__ import annotations

import json
import os
import re
from typing import List, Optional

SUBDIRS = ("input", "workspace", "artifacts", "logs", "checkpoints", "_shared", "stages")
_SLUG_RE = re.compile(r"[^a-z0-9]+")


def stage_slug(seq: int, title: str, max_len: int = 40) -> str:
    """Deterministic numbered folder name for a planned task, e.g. '01_build_parser'."""
    raw = _SLUG_RE.sub("_", (title or "task").lower()).strip("_")
    slug = (raw[:max_len].rstrip("_")) or "task"
    return f"{int(seq) + 1:02d}_{slug}"


def _atomic_write(path: str, content: str) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(content)
    os.replace(tmp, path)
    return path


class RunWorkspace:
    def __init__(self, root: str, run_id: str):
        if not run_id or "/" in run_id or run_id.startswith("."):
            raise ValueError(f"invalid run id for a workspace: {run_id!r}")
        self.root = os.path.abspath(os.path.expanduser(root))
        self.run_id = run_id
        self.path = os.path.join(self.root, run_id)

    def ensure(self) -> "RunWorkspace":
        for sub in SUBDIRS:
            os.makedirs(os.path.join(self.path, sub), exist_ok=True)
        return self

    def dir(self, kind: str) -> str:
        if kind not in SUBDIRS:
            raise ValueError(f"unknown workspace dir {kind!r} (one of {', '.join(SUBDIRS)})")
        return os.path.join(self.path, kind)

    def resolve(self, kind: str, relpath: str) -> str:
        """Path inside a workspace dir; refuses to escape it."""
        base = self.dir(kind)
        full = os.path.abspath(os.path.join(base, relpath))
        if os.path.commonpath([base, full]) != base:
            raise ValueError(f"path escapes the run workspace: {relpath!r}")
        return full

    # ── ICM-style stage folders ──────────────────────────────────────────

    def stage_dir(self, seq: int, title: str) -> str:
        """Return (and create) stages/NN_<slug>/ and its output/ subdirectory."""
        self.ensure()
        sdir = os.path.join(self.dir("stages"), stage_slug(seq, title))
        os.makedirs(os.path.join(sdir, "output"), exist_ok=True)
        return sdir

    def stage_output_dir(self, seq: int, title: str) -> str:
        return os.path.join(self.stage_dir(seq, title), "output")

    def write_stage_context(
        self,
        seq: int,
        title: str,
        *,
        goal: str,
        instructions: str,
        inputs: Optional[List[str]] = None,
        verify: Optional[List[dict]] = None,
    ) -> str:
        """Write CONTEXT.md for a stage: scoped contract with exact paths."""
        sdir = self.stage_dir(seq, title)
        out_dir = os.path.join(sdir, "output")
        lines = [
            f"# Stage {int(seq) + 1:02d}: {title}",
            "",
            f"**Run ID:** `{self.run_id}`",
            f"**Project root:** `{self.path}`",
            f"**Workspace (cwd):** `{self.dir('workspace')}`",
            f"**Shared references:** `{self.dir('_shared')}`",
            f"**Stage output dir:** `{out_dir}`",
            "",
            "## Goal",
            goal.strip(),
            "",
            "## Task Instructions",
            (instructions or title).strip(),
            "",
        ]
        if inputs:
            lines.append("## Named Inputs")
            for inp in inputs:
                lines.append(f"- `{inp}`")
            lines.append("")
        if verify:
            lines.append("## Verification Checks")
            for c in verify:
                what = c.get("command") or c.get("path") or c.get("text") or c.get("pattern") or c.get("criteria") or ""
                lines.append(f"- `{c.get('type', 'check')}`: {what}")
            lines.append("")
        return _atomic_write(os.path.join(sdir, "CONTEXT.md"), "\n".join(lines))

    def write_stage_check(
        self,
        seq: int,
        title: str,
        *,
        passed: bool,
        summary: str = "",
        details: Optional[List[dict]] = None,
    ) -> str:
        """Write check.md gate file beside a stage's output."""
        sdir = self.stage_dir(seq, title)
        header = "PASS" if passed else f"FAIL: {summary or 'verification failed'}"
        lines = [header, ""]
        if summary and passed:
            lines.append(summary)
            lines.append("")
        if details:
            lines.append("## Details")
            for r in details:
                c = r.get("check") or {}
                mark = "PASS" if r.get("passed") else "FAIL"
                lines.append(f"- [{mark}] `{c.get('type', 'check')}` — {r.get('detail', '')}")
            lines.append("")
        return _atomic_write(os.path.join(sdir, "check.md"), "\n".join(lines))

    def read_stage_check(self, seq: int, title: str) -> Optional[str]:
        """Read check.md if it exists (None if not yet written)."""
        path = os.path.join(self.dir("stages"), stage_slug(seq, title), "check.md")
        if not os.path.isfile(path):
            return None
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read().strip()

    def write_project_index(self, goal: str, tasks: Optional[List[dict]] = None) -> str:
        """Write PROJECT.md at the master run folder root so the project is inspectable at a glance."""
        self.ensure()
        lines = [
            f"# Project: {self.run_id}",
            "",
            "## Goal",
            (goal or "").strip(),
            "",
            "## Layout",
            f"- `workspace/` — project code and working files (`{self.dir('workspace')}`)",
            f"- `_shared/` — stable references, specs, schemas (`{self.dir('_shared')}`)",
            f"- `stages/` — numbered task stages with `CONTEXT.md`, `output/`, and `check.md`",
            f"- `artifacts/` — final deliverables",
            f"- `input/` — input files",
            f"- `logs/` — run logs",
            "",
        ]
        if tasks:
            lines.append("## Stages")
            for t in tasks:
                seq = int(t.get("seq", 0))
                title = t.get("title") or "task"
                status = t.get("status") or "pending"
                slug = stage_slug(seq, title)
                lines.append(f"- `stages/{slug}/` [{status}] — {title}")
            lines.append("")
        return _atomic_write(os.path.join(self.path, "PROJECT.md"), "\n".join(lines))

    def write_checkpoint_mirror(self, seq: int, state: dict) -> str:
        path = os.path.join(self.dir("checkpoints"), f"{seq:05d}.json")
        return _atomic_write(path, json.dumps(state, indent=2, default=str))

    def append_log(self, line: str) -> None:
        with open(os.path.join(self.dir("logs"), "run.log"), "a", encoding="utf-8") as f:
            f.write(line.rstrip("\n") + "\n")
