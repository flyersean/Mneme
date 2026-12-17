"""Tests for harness.protect_tests."""

import os
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "proxy"))

from mneme.harness import verify as _verify
from mneme.harness.engine import RunEngine, StepResult
from mneme.harness.ledger import Ledger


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
