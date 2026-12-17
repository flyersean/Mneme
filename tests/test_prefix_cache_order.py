"""Tests for prefix-cache-stable message ordering across turns.

Verifies that:
  1. _trim_messages_to_tokens, _recent_window, and query_model preserve the
     position of mid-conversation (tail-injected) system messages instead of
     hoisting them to the front ahead of conversation history.
  2. Multi-turn process_chat keeps [fixed system prompt + prior turns]
     byte-identical across turns even as injected memory/skills/budget change.
  3. _query_openrouter self-heals HTTP 400 from strict chat templates (e.g.
     Mistral) that reject mid-conversation system messages by hoisting to the
     head, retrying once, and caching the model in _RUNTIME_HEAD_ONLY_SYSTEM.
"""

import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

_TMP = tempfile.mkdtemp(prefix="mneme_prefix_")
# Isolate from any live proxy MNEME_* env vars (e.g. MNEME_DB_PATH)
for _k in list(os.environ):
    if _k.startswith("MNEME_"):
        os.environ.pop(_k, None)
os.environ["MNEME_CHUNK_DIR"] = _TMP
os.environ["MNEME_DB_PATH"] = os.path.join(_TMP, "mneme.db")
os.environ["MNEME_CONFIG"] = os.path.join(_TMP, "empty_config.json")
with open(os.environ["MNEME_CONFIG"], "w") as _f:
    _f.write("{}")
os.environ["MNEME_BACKEND"] = "openrouter"
os.environ["MNEME_MODEL"] = "qwen/qwen4-35b-a3b"
os.environ["EMBED_MODEL"] = "test-embed"
os.environ["LABEL_MODEL"] = "test-label"
os.environ["MNEME_EMBED_BACKEND"] = "ollama"
os.environ["MNEME_LABEL_BACKEND"] = "ollama"
os.environ["MNEME_OLLAMA_URL"] = "http://127.0.0.1:1"
os.environ["MNEME_EMBED_TIMEOUT"] = "1"
os.environ["MNEME_LABEL_TIMEOUT"] = "1"
os.environ["MNEME_CHAT_TIMEOUT"] = "2"
os.environ["MNEME_STAGING_TURNS"] = "99"
os.environ["MNEME_ASK_REUSABLE"] = "0"
os.environ["MNEME_SKILLS"] = "0"
os.environ["MNEME_HARNESS"] = "0"

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "proxy"))
import mneme_proxy as mp  # noqa: E402


class _FakeStreamResp:
    def __init__(self, status_code=200, text="", sse_lines=None, json_obj=None):
        self.status_code = status_code
        self.text = text
        self.headers = {}
        self._sse_lines = sse_lines or []
        self._json_obj = json_obj
        self.encoding = "utf-8"

    def iter_lines(self, decode_unicode=True):
        for line in self._sse_lines:
            yield line

    def json(self):
        if self._json_obj is not None:
            return self._json_obj
        return json.loads(self.text)

    def close(self):
        pass


class TestPrefixCacheOrder(unittest.TestCase):
    def setUp(self):
        mp._RUNTIME_HEAD_ONLY_SYSTEM.clear()
        self._orig_prefix_cache_order = mp.PREFIX_CACHE_ORDER
        mp.PREFIX_CACHE_ORDER = True

    def tearDown(self):
        mp._RUNTIME_HEAD_ONLY_SYSTEM.clear()
        mp.PREFIX_CACHE_ORDER = self._orig_prefix_cache_order

    def test_trim_messages_preserves_tail_system_position(self):
        msgs = [
            {"role": "system", "content": "FIXED"},
            {"role": "user", "content": "turn 1 " + "x " * 100},
            {"role": "assistant", "content": "reply 1 " + "y " * 100},
            {"role": "user", "content": "turn 2"},
            {"role": "assistant", "content": "reply 2"},
            {"role": "system", "content": "--- MEMORY: turn 3 ---"},
            {"role": "user", "content": "turn 3"},
        ]
        # No trimming needed: exact order preserved
        out_full = mp._trim_messages_to_tokens(msgs, 100000)
        self.assertEqual([m["role"] for m in out_full],
                         ["system", "user", "assistant", "user", "assistant", "system", "user"])
        self.assertEqual(out_full[-2]["content"], "--- MEMORY: turn 3 ---")

        # Tight budget drops turn 1/reply 1, keeps FIXED at front and MEMORY right before turn 3
        out_trim = mp._trim_messages_to_tokens(msgs, 100)
        self.assertEqual(out_trim[0]["content"], "FIXED")
        self.assertEqual(out_trim[-2]["content"], "--- MEMORY: turn 3 ---")
        self.assertEqual(out_trim[-1]["content"], "turn 3")
        self.assertNotIn("turn 1", " ".join(m["content"] for m in out_trim))

    def test_recent_window_preserves_tail_system_position(self):
        msgs = [
            {"role": "system", "content": "FIXED"},
            {"role": "user", "content": "u1"},
            {"role": "assistant", "content": "a1"},
            {"role": "user", "content": "u2"},
            {"role": "assistant", "content": "a2"},
            {"role": "system", "content": "TAIL_MEM"},
            {"role": "user", "content": "u3"},
        ]
        # Within recent_turns (with max_tokens set — this is the path process_chat takes!)
        w_all = mp._recent_window(msgs, recent_turns=5, max_tokens=10000)
        self.assertEqual([m["content"] for m in w_all],
                         ["FIXED", "u1", "a1", "u2", "a2", "TAIL_MEM", "u3"])

        # Dropping u1/a1 when recent_turns=2 still keeps TAIL_MEM before u3
        w_2 = mp._recent_window(msgs, recent_turns=2, max_tokens=10000)
        self.assertEqual([m["content"] for m in w_2],
                         ["FIXED", "u2", "a2", "TAIL_MEM", "u3"])

    def test_query_model_preserves_tail_system_and_trim(self):
        captured = []

        def fake_or(msgs, *a, **kw):
            captured.append(list(msgs))
            return {"content": "ok", "thinking": "", "tool_calls": [], "eval_count": 1, "done_reason": "stop"}

        msgs = [
            {"role": "system", "content": "FIXED"},
            {"role": "user", "content": "u1"},
            {"role": "assistant", "content": "a1"},
            {"role": "system", "content": "TAIL_MEM_T2"},
            {"role": "user", "content": "u2"},
        ]
        with patch.object(mp, "_query_openrouter", side_effect=fake_or):
            mp.query_model(msgs, backend="openrouter", model="qwen/qwen4-35b-a3b")

        self.assertEqual(len(captured), 1)
        self.assertEqual([m["content"] for m in captured[0]],
                         ["FIXED", "u1", "a1", "TAIL_MEM_T2", "u2"])

        # Also test MAX_HISTORY_MESSAGES trimming keeps both head and tail system messages in place
        captured.clear()
        orig_max = mp.MAX_HISTORY_MESSAGES
        try:
            mp.MAX_HISTORY_MESSAGES = 6
            long_msgs = [{"role": "system", "content": "FIXED"}]
            for i in range(5):
                long_msgs.append({"role": "user", "content": f"u{i}"})
                long_msgs.append({"role": "assistant", "content": f"a{i}"})
            long_msgs.append({"role": "system", "content": "TAIL_MEM"})
            long_msgs.append({"role": "user", "content": "u_last"})
            with patch.object(mp, "_query_openrouter", side_effect=fake_or):
                mp.query_model(long_msgs, backend="openrouter", model="qwen/qwen4-35b-a3b")
            contents = [m["content"] for m in captured[0]]
            self.assertEqual(contents[0], "FIXED")
            self.assertEqual(contents[-2], "TAIL_MEM")
            self.assertEqual(contents[-1], "u_last")
            self.assertGreater(contents.index("TAIL_MEM"), 1)
        finally:
            mp.MAX_HISTORY_MESSAGES = orig_max

    def test_multiturn_prefix_stays_byte_identical_across_turns(self):
        """Simulate a 3-turn conversation through process_chat -> query_model ->
        _query_openrouter with changing memory every turn; verify the conversation
        prefix ahead of the tail system message is strictly growing & byte-identical."""
        wire_payloads = []

        def fake_or(msgs, *a, **kw):
            wire_payloads.append([dict(m) for m in msgs])
            return {"content": f"reply_{len(wire_payloads)}", "thinking": "",
                    "tool_calls": [], "eval_count": 5, "done_reason": "stop"}

        turn_num = [0]

        def fake_build_context(q, sid="default"):
            turn_num[0] += 1
            return (f"--- MEMORY: turn {turn_num[0]} unique_payload_{turn_num[0]*111} ---\n"
                    f"[context budget: {turn_num[0]*500}/100000]", "other")

        orig_bc = mp.build_context
        orig_mt = mp.mntools.inject_relevant_tools
        try:
            mp.build_context = fake_build_context
            mp.mntools.inject_relevant_tools = lambda q: ""
            with patch.object(mp, "_query_openrouter", side_effect=fake_or):
                # Turn 1
                mp.process_chat([{"role": "user", "content": "first question"}],
                                session_id="s1", tools=[])
                # Turn 2
                mp.process_chat([
                    {"role": "user", "content": "first question"},
                    {"role": "assistant", "content": "reply_1"},
                    {"role": "user", "content": "second question"},
                ], session_id="s1", tools=[])
                # Turn 3
                mp.process_chat([
                    {"role": "user", "content": "first question"},
                    {"role": "assistant", "content": "reply_1"},
                    {"role": "user", "content": "second question"},
                    {"role": "assistant", "content": "reply_2"},
                    {"role": "user", "content": "third question"},
                ], session_id="s1", tools=[])
        finally:
            mp.build_context = orig_bc
            mp.mntools.inject_relevant_tools = orig_mt

        self.assertEqual(len(wire_payloads), 3)
        p1, p2, p3 = wire_payloads

        # Role shapes
        self.assertEqual([m["role"] for m in p1], ["system", "system", "user"])
        self.assertEqual([m["role"] for m in p2], ["system", "user", "assistant", "system", "user"])
        self.assertEqual([m["role"] for m in p3], ["system", "user", "assistant", "user", "assistant", "system", "user"])

        # Fixed system prompt identical across all 3 turns
        self.assertEqual(p1[0], p2[0])
        self.assertEqual(p2[0], p3[0])

        # Turn 2 prefix [fixed_sys, u1, a1] is byte-identical in Turn 3!
        self.assertEqual(p2[:3], p3[:3])

        # Tail memory changed every turn and sits right before the last user msg
        self.assertIn("turn 1", p1[-2]["content"])
        self.assertIn("turn 2", p2[-2]["content"])
        self.assertIn("turn 3", p3[-2]["content"])

    def test_openrouter_self_heal_mid_system_400_streaming(self):
        """When a strict model (e.g. Mistral) returns HTTP 400 on a mid-conversation
        system message, _query_openrouter hoists system messages, retries once,
        and remembers the model for subsequent calls."""
        sent_messages = []
        err_400 = json.dumps({
            "error": {
                "message": "Provider returned error",
                "code": 400,
                "metadata": {"raw": "Unexpected role 'system' after role 'assistant'"}
            }
        })
        ok_sse = [
            'data: {"choices":[{"delta":{"content":"OK"},"finish_reason":"stop"}],"provider":"Test"}',
            'data: [DONE]',
        ]

        def fake_post(url, headers=None, json=None, stream=False, timeout=None):
            sent_messages.append([dict(m) for m in json["messages"]])
            if len(sent_messages) == 1:
                return _FakeStreamResp(status_code=400, text=err_400)
            return _FakeStreamResp(status_code=200, sse_lines=ok_sse)

        msgs = [
            {"role": "system", "content": "FIXED"},
            {"role": "user", "content": "u1"},
            {"role": "assistant", "content": "a1"},
            {"role": "system", "content": "TAIL_MEM"},
            {"role": "user", "content": "u2"},
        ]

        orig_stream = mp._OR_STREAM
        try:
            mp._OR_STREAM = True
            with patch.object(mp.requests, "post", side_effect=fake_post):
                res1 = mp._query_openrouter(msgs, {}, model="mistralai/mistral-small-3.1-24b-instruct")
                self.assertEqual(res1["content"], "OK")
                self.assertEqual(len(sent_messages), 2)
                # First attempt preserved tail position
                self.assertEqual([m["role"] for m in sent_messages[0]],
                                 ["system", "user", "assistant", "system", "user"])
                # Retry hoisted system messages to the head
                self.assertEqual([m["role"] for m in sent_messages[1]],
                                 ["system", "system", "user", "assistant", "user"])
                self.assertEqual([m["content"] for m in sent_messages[1][:2]],
                                 ["FIXED", "TAIL_MEM"])

                # Next call for the same model hoists proactively (no 400 round-trip)
                res2 = mp._query_openrouter(msgs, {}, model="mistralai/mistral-small-3.1-24b-instruct")
                self.assertEqual(res2["content"], "OK")
                self.assertEqual(len(sent_messages), 3)
                self.assertEqual([m["role"] for m in sent_messages[2]],
                                 ["system", "system", "user", "assistant", "user"])
        finally:
            mp._OR_STREAM = orig_stream

    def test_openrouter_self_heal_mid_system_400_non_stream(self):
        sent_messages = []
        err_obj = {
            "error": {
                "message": "Provider returned error",
                "code": 400,
                "metadata": {"raw": "Unexpected role 'system' after role 'assistant'"}
            }
        }
        ok_obj = {
            "provider": "Test",
            "choices": [{"message": {"content": "OK_NS"}, "finish_reason": "stop"}],
            "usage": {"completion_tokens": 2},
        }

        def fake_post(url, headers=None, json=None, stream=False, timeout=None):
            sent_messages.append([dict(m) for m in json["messages"]])
            if len(sent_messages) == 1:
                return _FakeStreamResp(status_code=400, json_obj=err_obj)
            return _FakeStreamResp(status_code=200, json_obj=ok_obj)

        msgs = [
            {"role": "system", "content": "FIXED"},
            {"role": "user", "content": "u1"},
            {"role": "assistant", "content": "a1"},
            {"role": "system", "content": "TAIL_MEM"},
            {"role": "user", "content": "u2"},
        ]

        orig_stream = mp._OR_STREAM
        try:
            mp._OR_STREAM = False
            with patch.object(mp.requests, "post", side_effect=fake_post):
                res = mp._query_openrouter(msgs, {}, model="mistralai/mistral-small-ns")
                self.assertEqual(res["content"], "OK_NS")
                self.assertEqual(len(sent_messages), 2)
                self.assertEqual([m["role"] for m in sent_messages[1]],
                                 ["system", "system", "user", "assistant", "user"])
        finally:
            mp._OR_STREAM = orig_stream

    def test_default_off_hoists_mid_system_and_hot_reloads(self):
        # Default is OFF (False): mid-conversation system messages are hoisted
        # to the front of the prompt so models don't lose track of user turns.
        self.assertFalse(self._orig_prefix_cache_order)
        mp.PREFIX_CACHE_ORDER = False

        captured = []

        def fake_or(msgs, opts, tools=None, format_schema=None,
                    max_tokens=-1, timeout=None, model=None, no_reasoning=False):
            captured.append([dict(m) for m in msgs])
            return {"content": "ok", "thinking": "", "tool_calls": [], "eval_count": 1, "done_reason": "stop"}

        msgs = [
            {"role": "system", "content": "FIXED"},
            {"role": "user", "content": "u1"},
            {"role": "assistant", "content": "a1"},
            {"role": "system", "content": "TAIL_MEM"},
            {"role": "user", "content": "u2"},
        ]

        with patch.object(mp, "_query_openrouter", side_effect=fake_or):
            mp.query_model(msgs, temperature=0.1)
            self.assertEqual([m["role"] for m in captured[-1]],
                             ["system", "system", "user", "assistant", "user"])

            # Hot-reload toggle ON via env + _refresh_runtime_constants
            os.environ["MNEME_PREFIX_CACHE_ORDER"] = "1"
            try:
                mp._refresh_runtime_constants()
                self.assertTrue(mp.PREFIX_CACHE_ORDER)
                mp.query_model(msgs, temperature=0.1)
                self.assertEqual([m["role"] for m in captured[-1]],
                                 ["system", "user", "assistant", "system", "user"])
            finally:
                os.environ.pop("MNEME_PREFIX_CACHE_ORDER", None)
                mp._refresh_runtime_constants()
                self.assertFalse(mp.PREFIX_CACHE_ORDER)


if __name__ == "__main__":
    unittest.main()
