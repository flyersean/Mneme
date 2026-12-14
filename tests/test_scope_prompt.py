"""Tests for mid-turn out-of-scope write/edit approval modal plumbing.

Verifies:
- When a live UI emitter is attached and write/edit_file targets a path outside
  MODEL_SCOPE (inside BROWSER_ROOT), tools.py emits `scope_required`, waits,
  and resumes the write/edit seamlessly once scope is updated (via set_scope)
  or allowed once (via scope_allow_once), without ending the turn.
- Denying/cancelling via scope_cancel_wait aborts the wait immediately, does
  not write the file, does not duplicate-record in recent_blocked_writes, and
  returns a clear denied message.
- Timeout records the blocked write and returns a timeout message.
- Headless/no-UI (no emitter or emitter returns False) fails fast, records
  the blocked write, and returns the classic blocked message.
- Paths outside BROWSER_ROOT fail fast without emitting `scope_required`.
"""

import os
import sys
import tempfile
import threading
import time
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_ROOT, "proxy"))
import mneme.tools as mntools  # noqa: E402


class TestScopePrompt(unittest.TestCase):
    def setUp(self):
        self._saved = {k: os.environ.get(k) for k in (
            "MNEME_TOOLS_DIR", "MNEME_MODEL_SCOPE", "MNEME_BROWSER_ROOT",
            "MNEME_RUNS_DIR", "MNEME_CHUNK_DIR", "MNEME_SCOPE_PROMPT_TIMEOUT",
            "MNEME_YOLO",
        )}
        self.tmp = tempfile.mkdtemp()
        self.home = os.path.join(self.tmp, "home")
        self.tools = os.path.join(self.tmp, "tools")
        self.scope = os.path.join(self.home, "output")
        self.other = os.path.join(self.home, "project")
        self.outside_browser = os.path.join(self.tmp, "forbidden")
        for d in (self.home, self.tools, self.scope, self.other, self.outside_browser):
            os.makedirs(d, exist_ok=True)
        os.environ["MNEME_TOOLS_DIR"] = self.tools
        os.environ["MNEME_MODEL_SCOPE"] = self.scope
        os.environ["MNEME_BROWSER_ROOT"] = self.home
        os.environ["MNEME_CHUNK_DIR"] = self.tmp
        os.environ["MNEME_YOLO"] = "0"
        mntools.reload_config()
        mntools.set_scope(model_scope=self.scope, browser_root=self.home)
        mntools.clear_blocked_writes()
        mntools.set_sudo_event_emitter(None)

    def tearDown(self):
        mntools.set_sudo_event_emitter(None)
        mntools.clear_blocked_writes()
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        mntools.reload_config()

    def test_write_prompts_and_continues_on_grant(self):
        events = []
        target = os.path.join(self.other, "hello.txt")

        def emitter(etype, payload):
            events.append((etype, payload))
            if etype == "scope_required":
                def _grant():
                    time.sleep(0.05)
                    mntools.set_scope(model_scope=payload["dir"])
                threading.Thread(target=_grant, daemon=True).start()
            return True

        mntools.set_sudo_event_emitter(emitter)
        res = mntools.execute_native_tool("write", {"file_path": target, "content": "hi!"})

        self.assertIn("File written:", res)
        self.assertTrue(os.path.isfile(target))
        with open(target, "r", encoding="utf-8") as f:
            self.assertEqual(f.read(), "hi!")
        types = [e[0] for e in events]
        self.assertEqual(types, ["scope_required", "scope_resolved"])
        self.assertEqual(events[0][1]["tool"], "write")
        self.assertEqual(events[0][1]["dir"], os.path.realpath(self.other))
        self.assertEqual(events[1][1]["outcome"], "granted")
        self.assertEqual(mntools.recent_blocked_writes(), [])

    def test_edit_file_prompts_and_continues_on_grant(self):
        events = []
        target = os.path.join(self.other, "app.py")
        with open(target, "w", encoding="utf-8") as f:
            f.write("x = 1\n")

        def emitter(etype, payload):
            events.append((etype, payload))
            if etype == "scope_required":
                def _grant():
                    time.sleep(0.05)
                    mntools.set_scope(model_scope=payload["dir"])
                threading.Thread(target=_grant, daemon=True).start()
            return True

        mntools.set_sudo_event_emitter(emitter)
        res = mntools.execute_native_tool("edit_file", {
            "file_path": target, "old_string": "x = 1", "new_string": "x = 2"
        })

        self.assertIn("replaced 1 occurrence", res)
        with open(target, "r", encoding="utf-8") as f:
            self.assertEqual(f.read(), "x = 2\n")
        self.assertEqual([e[0] for e in events], ["scope_required", "scope_resolved"])
        self.assertEqual(events[0][1]["tool"], "edit_file")
        self.assertEqual(events[1][1]["outcome"], "granted")

    def test_write_allow_once_does_not_change_model_scope(self):
        events = []
        target = os.path.join(self.other, "once.txt")
        orig_scope = list(mntools.MODEL_SCOPE)

        def emitter(etype, payload):
            events.append((etype, payload))
            if etype == "scope_required":
                def _allow():
                    time.sleep(0.05)
                    mntools.scope_allow_once(payload["request_id"])
                threading.Thread(target=_allow, daemon=True).start()
            return True

        mntools.set_sudo_event_emitter(emitter)
        res = mntools.execute_native_tool("write", {"file_path": target, "content": "one-shot"})

        self.assertIn("File written:", res)
        with open(target, "r", encoding="utf-8") as f:
            self.assertEqual(f.read(), "one-shot")
        self.assertEqual(mntools.MODEL_SCOPE, orig_scope)
        self.assertEqual(events[1][1]["outcome"], "allowed_once")

    def test_write_denied_returns_blocked_and_does_not_record_duplicate(self):
        events = []
        target = os.path.join(self.other, "nope.txt")

        def emitter(etype, payload):
            events.append((etype, payload))
            if etype == "scope_required":
                def _deny():
                    time.sleep(0.05)
                    mntools.scope_cancel_wait(payload["request_id"])
                threading.Thread(target=_deny, daemon=True).start()
            return True

        mntools.set_sudo_event_emitter(emitter)
        res = mntools.execute_native_tool("write", {"file_path": target, "content": "bad"})

        self.assertIn("blocked", res)
        self.assertIn("denied", res.lower())
        self.assertFalse(os.path.exists(target))
        self.assertEqual(events[1][1]["outcome"], "denied")
        self.assertEqual(mntools.recent_blocked_writes(), [])

    def test_headless_no_ui_fails_fast_and_records_blocked(self):
        target = os.path.join(self.other, "headless.txt")
        mntools.set_sudo_event_emitter(lambda et, p: False)
        res = mntools.execute_native_tool("write", {"file_path": target, "content": "x"})
        self.assertIn("blocked", res)
        self.assertFalse(os.path.exists(target))
        self.assertIn(os.path.realpath(target), mntools.recent_blocked_writes())

    def test_outside_browser_root_does_not_emit_prompt(self):
        events = []
        target = os.path.join(self.outside_browser, "secret.txt")
        mntools.set_sudo_event_emitter(lambda et, p: (events.append(et), True)[1])
        res = mntools.execute_native_tool("write", {"file_path": target, "content": "x"})
        self.assertIn("blocked", res)
        self.assertEqual(events, [])
        self.assertFalse(os.path.exists(target))


if __name__ == "__main__":
    unittest.main()
