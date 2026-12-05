"""Tests for ICM-style master project folder + numbered stage folders + tool scoping."""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "proxy"))

from mneme.harness.engine import RunEngine, StepResult
from mneme.harness.ledger import Ledger
from mneme.harness.workspace import RunWorkspace, stage_slug
from mneme import tools as mneme_tools


class TestICMWorkspace(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.runs = os.path.join(self.tmp.name, "runs")
        self.led = Ledger(os.path.join(self.tmp.name, "harness.db"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_master_folder_and_stage_artifacts(self):
        def executor(ctx):
            # Write inside the run's workspace/
            with open(os.path.join(ctx.workspace.dir("workspace"), "hello.txt"), "w") as f:
                f.write("world")
            return StepResult(output="created hello.txt")

        eng = RunEngine(self.led, executor, runs_root=self.runs, log=lambda m: None)
        rid = eng.create(
            "Build hello app",
            [{"title": "Create hello file", "verify": [{"type": "file_contains", "path": "hello.txt", "text": "world"}]}],
        )["run_id"]
        out = eng.execute(rid)
        self.assertEqual(out["status"], "completed")

        ws = RunWorkspace(self.runs, rid)
        # Master folder layout
        self.assertTrue(os.path.isfile(os.path.join(ws.path, "PROJECT.md")))
        self.assertTrue(os.path.isdir(ws.dir("_shared")))
        self.assertTrue(os.path.isdir(ws.dir("stages")))
        self.assertTrue(os.path.isdir(ws.dir("workspace")))

        # Numbered stage folder with CONTEXT.md, output/, check.md
        slug = stage_slug(0, "Create hello file")
        self.assertEqual(slug, "01_create_hello_file")
        sdir = os.path.join(ws.dir("stages"), slug)
        self.assertTrue(os.path.isfile(os.path.join(sdir, "CONTEXT.md")))
        self.assertTrue(os.path.isdir(os.path.join(sdir, "output")))
        check_text = ws.read_stage_check(0, "Create hello file")
        self.assertIsNotNone(check_text)
        self.assertTrue(check_text.startswith("PASS"))

    def test_failed_check_writes_fail_gate(self):
        eng = RunEngine(self.led, lambda ctx: StepResult(output="done"), runs_root=self.runs, log=lambda m: None)
        rid = eng.create(
            "Missing file",
            [{"title": "Write report", "verify": [{"type": "file_exists", "path": "report.md"}]}],
            budget={"max_failures": 1},
        )["run_id"]
        out = eng.execute(rid)
        self.assertEqual(out["status"], "failed")
        ws = RunWorkspace(self.runs, rid)
        check_text = ws.read_stage_check(0, "Write report")
        self.assertIsNotNone(check_text)
        self.assertTrue(check_text.startswith("FAIL:"))

    def test_run_workspace_scope_isolates_write_and_edit(self):
        ws_a = RunWorkspace(self.runs, "run_alpha").ensure()
        ws_b = RunWorkspace(self.runs, "run_beta").ensure()

        with mneme_tools.run_workspace_scope(ws_a.dir("workspace"), ws_a.path):
            r = mneme_tools._exec_write("app.py", "x = 1\n")
            self.assertIn(ws_a.dir("workspace"), r)
            r2 = mneme_tools._exec_edit_file("app.py", "x = 1", "x = 2")
            self.assertIn("replaced 1", r2)

        with mneme_tools.run_workspace_scope(ws_b.dir("workspace"), ws_b.path):
            r = mneme_tools._exec_write("app.py", "y = 9\n")
            self.assertIn(ws_b.dir("workspace"), r)

        # Each run's file is contained strictly in its own master folder
        with open(os.path.join(ws_a.dir("workspace"), "app.py")) as f:
            self.assertEqual(f.read(), "x = 2\n")
        with open(os.path.join(ws_b.dir("workspace"), "app.py")) as f:
            self.assertEqual(f.read(), "y = 9\n")


if __name__ == "__main__":
    unittest.main()
