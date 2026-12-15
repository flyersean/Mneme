"""Tests for the config-driven & instruction-driven improvements:
1. python tool (compute, don't recall)
2. fetch_url auto-fallback (playwright -> agent-browser) gated by tools.fetch_url_auto_fallback
3. start_run(mode='research') using editable harness_research_goal instruction
4. reasoning_discipline instruction gated by agent.reasoning_discipline
5. active model + backend surfaced in _instance_profile()
"""

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "proxy"))

from mneme import tools as mntools
from mneme import instructions as mninst


class TestKarpathyImprovements(unittest.TestCase):
    def test_python_tool_executes_snippet(self):
        out = mntools.execute_native_tool("python", {"code": "print(6 * 7)"})
        self.assertEqual(out.strip(), "42")

    def test_python_tool_registered_and_gated(self):
        with mock.patch.dict(os.environ, {"MNEME_TOOL_PYTHON": "1", "MNEME_NATIVE_TOOLS": "on"}):
            names = mntools.native_exec_names([])
            self.assertIn("python", names)
        with mock.patch.dict(os.environ, {"MNEME_TOOL_PYTHON": "0", "MNEME_NATIVE_TOOLS": "on"}):
            names = mntools.native_exec_names([])
            self.assertNotIn("python", names)

    def test_fetch_url_auto_fallback_triggers_on_short_html(self):
        fake_resp = mock.MagicMock()
        fake_resp.text = "<html><body><div id='root'></div></body></html>"
        fake_resp.raise_for_status.return_value = None
        with mock.patch.dict(os.environ, {"MNEME_FETCH_URL_AUTO_FALLBACK": "1"}), \
             mock.patch.object(mntools.requests, "get", return_value=fake_resp), \
             mock.patch.object(mntools, "_exec_fetch_url_rendered", return_value="[fetch_url render error: no chromium]"), \
             mock.patch.object(mntools, "_exec_fetch_url_agent_browser", return_value="Rendered transcript content " * 10):
            out = mntools._exec_fetch_url("https://example.com/app")
            self.assertIn("Rendered transcript content", out)

    def test_fetch_url_auto_fallback_disabled_by_config(self):
        fake_resp = mock.MagicMock()
        fake_resp.text = "<html><body>tiny</body></html>"
        fake_resp.raise_for_status.return_value = None
        with mock.patch.dict(os.environ, {"MNEME_FETCH_URL_AUTO_FALLBACK": "0"}), \
             mock.patch.object(mntools.requests, "get", return_value=fake_resp), \
             mock.patch.object(mntools, "_exec_fetch_url_rendered") as m_ren, \
             mock.patch.object(mntools, "_exec_fetch_url_agent_browser") as m_ab:
            out = mntools._exec_fetch_url("https://example.com/tiny")
            self.assertEqual(out, "tiny")
            m_ren.assert_not_called()
            m_ab.assert_not_called()

    def test_start_run_research_mode_wraps_goal(self):
        fake_engine = mock.MagicMock()
        fake_engine.create.return_value = {"run_id": "run_test123", "status": "queued"}
        orig_engine = mntools.engine
        try:
            mntools.engine = fake_engine
            out = mntools._exec_start_run({"goal": "Compare SQLite vs DuckDB", "mode": "research"})
            self.assertIn("run_test123", out)
            called_goal = fake_engine.create.call_args[0][0]
            self.assertIn("DEEP RESEARCH MODE", called_goal)
            self.assertIn("Compare SQLite vs DuckDB", called_goal)
            self.assertIn("research_report.md", called_goal)
        finally:
            mntools.engine = orig_engine

    def test_instructions_editable_and_registered(self):
        self.assertIn("reasoning_discipline", mninst.DEFAULT_INSTRUCTIONS)
        self.assertIn("harness_research_goal", mninst.DEFAULT_INSTRUCTIONS)
        self.assertIn("reasoning_discipline", mninst.INSTRUCTION_META)
        self.assertIn("harness_research_goal", mninst.INSTRUCTION_META)
        self.assertIn("reasoning_discipline", mninst.INSTRUCTION_ORDER)
        self.assertIn("harness_research_goal", mninst.INSTRUCTION_ORDER)


if __name__ == "__main__":
    unittest.main()
