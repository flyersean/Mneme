#!/usr/bin/env python3
"""Initialize a self-contained Swarm working directory.

Creates the target folder (if missing) and copies the orchestrators, starter
config, and helper scripts from the swarm extension directory into it.

Safety guarantees:
  - Non-destructive: if ``swarm_config.yaml`` already exists in the target
    folder, it is preserved untouched so re-running setup never wipes edits.
  - Orchestrator scripts (``swarm_orchestrator.py``, ``swarm_p_orchestrator.py``,
    ``scripts/now.py``) are copied/refreshed so the folder stays self-contained.
  - Refuses empty paths, filesystem root, existing regular files, or targeting
    the extension's own template directory.

Usage:
  python3 scripts/init_swarm.py --path ~/my-swarm
  SWARM_PATH=~/my-swarm python3 scripts/init_swarm.py
"""
import argparse
import os
import shutil
import sys

EXT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

ALWAYS_COPY = (
    "swarm_orchestrator.py",
    "swarm_p_orchestrator.py",
    os.path.join("scripts", "now.py"),
)

COPY_IF_MISSING = (
    "swarm_config.yaml",
)


def resolve_target(raw_path: str) -> str:
    p = (raw_path or "").strip()
    if not p:
        raise ValueError("SWARM_PATH is empty — enter a folder path first.")
    expanded = os.path.expanduser(p)
    if not os.path.isabs(expanded):
        base = os.path.expanduser(os.environ.get("MNEME_BROWSER_ROOT") or "~")
        expanded = os.path.join(base, expanded)
    target = os.path.realpath(expanded)
    if target == os.sep:
        raise ValueError("Refusing to initialize filesystem root '/'.")
    if target == os.path.realpath(EXT_DIR):
        raise ValueError(
            "Target path is the swarm extension's own template folder — "
            "pick a separate working folder (e.g. ~/swarm)."
        )
    if os.path.exists(target) and not os.path.isdir(target):
        raise ValueError(f"Target path exists and is not a directory: {target}")
    return target


def init_swarm(raw_path: str) -> int:
    try:
        target = resolve_target(raw_path)
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 2

    created_dir = not os.path.isdir(target)
    os.makedirs(target, exist_ok=True)
    if created_dir:
        print(f"Created folder: {target}")
    else:
        print(f"Using existing folder: {target}")

    for rel in ALWAYS_COPY:
        src = os.path.join(EXT_DIR, rel)
        if not os.path.isfile(src):
            print(f"Warning: template file missing, skipped: {rel}", file=sys.stderr)
            continue
        dst = os.path.join(target, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)
        print(f"Copied: {rel}")

    for rel in COPY_IF_MISSING:
        src = os.path.join(EXT_DIR, rel)
        dst = os.path.join(target, rel)
        if os.path.exists(dst):
            print(f"Kept existing: {rel} (not overwritten)")
        elif os.path.isfile(src):
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)
            print(f"Copied starter: {rel}")

    print(f"Ready. Open {target} in Inspector to edit swarm_config.yaml and launch via Terminal.")
    return 0


def main():
    parser = argparse.ArgumentParser(description="Initialize a Swarm working directory.")
    parser.add_argument("--path", default="", help="Target swarm directory (falls back to $SWARM_PATH)")
    args = parser.parse_args()
    raw = args.path if args.path != "" else os.environ.get("SWARM_PATH", "")
    sys.exit(init_swarm(raw))


if __name__ == "__main__":
    main()
