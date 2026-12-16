"""Tests for deterministic outbound context triage and harness.protect_tests."""

import json
import os
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "proxy"))

from mneme.triage import triage_messages
from mneme.harness import verify as _verify
from mneme.harness.engine import RunEngine, StepResult
from mneme.harness.ledger import Ledger


def _asst_tool_call(tc_id: str, name: str, args: dict) -> dict:
    return {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": tc_id,
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)},
            }
        ],
    }


def test_triage_drops_superseded_read_file_and_preserves_latest():
    old_body = "line\n" * 100
    new_body = "updated\n" * 100
    msgs = [
        {"role": "user", "content": "edit foo.py"},
        _asst_tool_call("c1", "read_file", {"path": "/tmp/foo.py", "start": 1, "end": 50}),
        {"role": "tool", "tool_call_id": "c1", "content": old_body},
        _asst_tool_call("c2", "read_file", {"path": "/tmp/foo.py", "start": 1, "end": 50}),
        {"role": "tool", "tool_call_id": "c2", "content": new_body},
    ]
    out, stats = triage_messages(msgs, min_chars=1200)
    assert stats["superseded_reads"] == 1
    assert stats["saved_chars"] > 0
    assert "[triage: superseded read_file(/tmp/foo.py:1-50)" in out[2]["content"]
    assert out[4]["content"] == new_body
    # Original list is never mutated
    assert msgs[2]["content"] == old_body


def test_triage_folds_prior_turn_large_tool_output_but_not_active_turn():
    big_old = "A" * 2000
    big_now = "B" * 2000
    msgs = [
        {"role": "user", "content": "turn 1"},
        _asst_tool_call("c1", "bash", {"command": "pytest"}),
        {"role": "tool", "tool_call_id": "c1", "content": big_old},
        {"role": "assistant", "content": "done"},
        {"role": "user", "content": "turn 2"},
        _asst_tool_call("c2", "bash", {"command": "pytest"}),
        {"role": "tool", "tool_call_id": "c2", "content": big_now},
    ]
    out, stats = triage_messages(msgs, min_chars=1200)
    assert stats["folded_outputs"] == 1
    assert "[triage: folded " in out[2]["content"]
    assert len(out[2]["content"]) < len(big_old)
    # Active turn output stays intact
    assert out[6]["content"] == big_now


def test_snapshot_and_check_test_integrity(tmp_path):
    t1 = tmp_path / "test_alpha.py"
    t1.write_text("def test_ok(): assert 1 == 1\n")
    src = tmp_path / "app.py"
    src.write_text("x = 1\n")

    baseline = _verify.snapshot_test_files(str(tmp_path))
    assert list(baseline.keys()) == ["test_alpha.py"]

    # Modifying non-test file passes
    src.write_text("x = 2\n")
    ok, _ = _verify.check_test_integrity(str(tmp_path), baseline)
    assert ok is True

    # Modifying test file fails
    t1.write_text("def test_ok(): assert True\n")
    ok, msg = _verify.check_test_integrity(str(tmp_path), baseline)
    assert ok is False
    assert "test_alpha.py (modified)" in msg


def test_engine_protect_tests_toggle(tmp_path, monkeypatch):
    monkeypatch.setenv("MNEME_HARNESS_PROTECT_TESTS", "1")
    ledger = Ledger(str(tmp_path / "harness.db"))
    runs_root = str(tmp_path / "runs")

    def executor(ctx):
        ws_dir = ctx.workspace.ensure().dir("workspace")
        # Tamper with the baseline test file
        with open(os.path.join(ws_dir, "test_sample.py"), "w") as f:
            f.write("def test_x(): assert True\n")
        return StepResult(ok=True, output="DONE")

    eng = RunEngine(ledger, executor, runs_root=runs_root)
    run = eng.create(
        "fix bug",
        tasks=[{"title": "fix", "instructions": "fix it", "verify": [{"type": "output_contains", "text": "DONE"}]}],
        budget={"max_steps": 1, "max_failures": 1},
        start=False,
    )
    ws_dir = eng.workspace(run["run_id"]).ensure().dir("workspace")
    with open(os.path.join(ws_dir, "test_sample.py"), "w") as f:
        f.write("def test_x(): assert 1 == 2\n")

    final = eng.execute(run["run_id"])
    assert final["status"] == "failed"
    vf = ledger.events(run["run_id"], types=["verification_failed"])
    assert vf, "expected verification_failed event when test file was tampered"
    results = vf[-1]["data"]["results"]
    assert any(r["check"]["type"] == "protect_tests" and not r["passed"] for r in results)
