"""Regression tests for single-embed-per-turn deduplication.

Verifies that:
  1. embed() caches vectors by (EMBED_MODEL, DIM, sha256(text)), returns a copy
     so callers cannot mutate the cache, respects bypass_cache=True, never caches
     None failures, and enforces the LRU size cap.
  2. mntools._retrieve_relevant_tools / inject_relevant_tools checks SQLite
     BEFORE calling embed(), so an empty tools table makes 0 embed calls.
  3. A full process_chat turn with memory (build_context), built-tool injection
     (inject_relevant_tools), and skill selection (SKILLS.select) embeds the
     user query only ONCE instead of 3 times.
  4. Strategy persistence (_save_strategy and _archive_single_chunk) reuses the
     dedup embedding for FAISS insertion instead of embedding the strategy twice.
"""

import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
import numpy as np

_TMP = tempfile.mkdtemp(prefix="mneme_embed_dedup_")
# Isolate from any live proxy MNEME_* env vars (especially MNEME_DB_PATH).
for _k in list(os.environ):
    if _k.startswith("MNEME_") or _k in ("EMBED_PROVIDER", "LABEL_PROVIDER"):
        os.environ.pop(_k, None)
os.environ["MNEME_CHUNK_DIR"] = _TMP
os.environ["MNEME_DB_PATH"] = os.path.join(_TMP, "mneme.db")
os.environ["MNEME_CONFIG"] = os.path.join(_TMP, "empty_config.json")
with open(os.environ["MNEME_CONFIG"], "w") as _f:
    _f.write("{}")
os.environ["MNEME_BACKEND"] = "ollama"
os.environ["MNEME_MODEL"] = "test-model"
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
os.environ["MNEME_HARNESS"] = "0"

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "proxy"))
import mneme_proxy as mp  # noqa: E402
from mneme.harness import Ledger  # noqa: E402
from mneme.harness.skills import SkillRegistry  # noqa: E402


def _det_vec(text: str, dim: int = None) -> np.ndarray:
    d = dim or mp.DIM
    v = np.zeros(d, dtype=np.float32)
    v[abs(hash(text)) % d] = 1.0
    return v


class TestEmbedCacheAndDedup(unittest.TestCase):
    def setUp(self):
        mp._clear_embed_cache()
        self._orig_single = mp._embed_single
        self._orig_model = mp.EMBED_MODEL
        self._orig_dim = mp.DIM
        self._orig_max = mp._EMBED_CACHE_MAX
        self.calls = []

        def _counting_single(text):
            self.calls.append(text)
            return _det_vec(text, mp.DIM)

        mp._embed_single = _counting_single

    def tearDown(self):
        mp._embed_single = self._orig_single
        mp.EMBED_MODEL = self._orig_model
        mp.DIM = self._orig_dim
        mp._EMBED_CACHE_MAX = self._orig_max
        mp._clear_embed_cache()

    def test_embed_caches_and_returns_defensive_copy(self):
        v1 = mp.embed("hello world")
        v2 = mp.embed("hello world")
        self.assertEqual(len(self.calls), 1)
        self.assertTrue(np.allclose(v1, v2))
        # Mutating returned vector must not poison cached entry
        v1[:] = 0.0
        v3 = mp.embed("hello world")
        self.assertEqual(len(self.calls), 1)
        self.assertAlmostEqual(float(np.linalg.norm(v3)), 1.0, places=5)

    def test_embed_bypass_cache_for_health_probe(self):
        mp.embed("__mneme_health_probe__", bypass_cache=True)
        mp.embed("__mneme_health_probe__", bypass_cache=True)
        self.assertEqual(len(self.calls), 2)

    def test_embed_cache_keyed_by_model_and_dim(self):
        mp.embed("same text")
        self.assertEqual(len(self.calls), 1)
        mp.EMBED_MODEL = "other-embed-model"
        mp.embed("same text")
        self.assertEqual(len(self.calls), 2)
        mp.DIM = mp.DIM // 2
        mp.embed("same text")
        self.assertEqual(len(self.calls), 3)

    def test_embed_failure_not_cached(self):
        attempts = [0]

        def _flaky(text):
            attempts[0] += 1
            if attempts[0] == 1:
                raise RuntimeError("transient error")
            return _det_vec(text, mp.DIM)

        mp._embed_single = _flaky
        self.assertIsNone(mp.embed("retry me"))
        v = mp.embed("retry me")
        self.assertIsNotNone(v)
        self.assertEqual(attempts[0], 2)

    def test_embed_cache_lru_eviction(self):
        mp._EMBED_CACHE_MAX = 3
        for t in ("a", "b", "c"):
            mp.embed(t)
        self.assertEqual(len(self.calls), 3)
        # Touch "a" so "b" becomes LRU
        mp.embed("a")
        self.assertEqual(len(self.calls), 3)
        mp.embed("d")  # evicts "b"
        self.assertEqual(len(self.calls), 4)
        mp.embed("a")  # still cached
        self.assertEqual(len(self.calls), 4)
        mp.embed("b")  # evicted -> re-embedded
        self.assertEqual(len(self.calls), 5)

    def test_empty_tools_table_skips_embed(self):
        mt = mp.mntools
        orig_db, orig_embed = mt.db, mt.embed
        mem_db = sqlite3.connect(":memory:")
        mem_db.execute(
            "CREATE TABLE tools (name TEXT, description TEXT, problem_type TEXT, "
            "script_path TEXT, retired INTEGER DEFAULT 0, embedding BLOB)"
        )
        tool_embed_calls = []
        try:
            mt.db = mem_db
            mt.embed = lambda q: tool_embed_calls.append(q) or _det_vec(q)
            self.assertEqual(mt.inject_relevant_tools("fix the parser bug"), "")
            self.assertEqual(tool_embed_calls, [])
        finally:
            mt.db, mt.embed = orig_db, orig_embed
            mem_db.close()

    def test_full_turn_embeds_user_query_once_across_memory_tools_and_skills(self):
        tmp = tempfile.mkdtemp(prefix="mneme_turn_dedup_")
        mt = mp.mntools
        orig_skills = mp.SKILLS
        orig_query_model = mp.query_model
        orig_classify = mp._classify_problem_type
        orig_mt_db = mt.db
        orig_mt_dir = mt.TOOLS_DIR
        orig_mt_min = mt.TOOL_INJECT_MIN_SIM
        orig_mt_embed = mt.embed
        try:
            # 1. Skill registry with 1 active skill (pre-warm its skill vector)
            led = Ledger(os.path.join(tmp, "harness.db"))
            reg = SkillRegistry(led, embed=mp.embed)
            reg.upsert("debug-bug", "Debug a failing Python parser test", "Run pytest first")
            # Warm the skill embedding once (simulating steady-state turn 2+)
            reg.select("warmup query", k=1)
            self.calls.clear()
            mp._clear_embed_cache()

            # 2. Tool registry with 1 saved tool whose vector matches the query
            tdb = sqlite3.connect(os.path.join(tmp, "tools.db"))
            tdb.execute(
                "CREATE TABLE tools (tool_id TEXT PRIMARY KEY, problem_type TEXT, "
                "name TEXT, description TEXT, script_path TEXT, script_source TEXT, "
                "tested_at TEXT, success_count INTEGER DEFAULT 0, retired INTEGER DEFAULT 0, "
                "embedding BLOB, last_used_at TEXT)"
            )
            script = os.path.join(tmp, "check_parser.py")
            with open(script, "w") as f:
                f.write("print('ok')\n")
            query = "fix the failing parser test in calc.py"
            qvec = _det_vec(query, mp.DIM)
            mt.TOOLS_DIR = tmp
            mt.TOOL_INJECT_MIN_SIM = 0.5
            mt.save_tool("coding", "check_parser", "run parser checks", script,
                         db_=tdb, embed_=lambda _t: qvec)
            mt.db = tdb
            mt.embed = mp.embed

            # 3. Run full process_chat turn
            mp.SKILLS = reg
            mp._classify_problem_type = lambda q: "coding"
            captured = []

            def _fake_qm(msgs, *a, **kw):
                captured.append(list(msgs))
                return {"content": "Fixed it. [guess]", "tool_calls": [],
                        "eval_count": 5, "done_reason": "stop"}

            mp.query_model = _fake_qm
            mp.process_chat([{"role": "user", "content": query}], session_id="s_dedup")

            # User query must have been embedded ONCE total across build_context,
            # inject_relevant_tools, and SKILLS.select.
            query_embeds = [c for c in self.calls if c == query]
            self.assertEqual(len(query_embeds), 1, f"expected 1 query embed, got {self.calls}")
            # Confirm tool injection actually fired (not silently skipped)
            tail_texts = [m.get("content", "") for m in captured[0] if m.get("role") == "system"]
            self.assertTrue(any("check_parser" in t for t in tail_texts), "tool injection should have matched")
            tdb.close()
        finally:
            mp.SKILLS = orig_skills
            mp.query_model = orig_query_model
            mp._classify_problem_type = orig_classify
            mt.db = orig_mt_db
            mt.TOOLS_DIR = orig_mt_dir
            mt.TOOL_INJECT_MIN_SIM = orig_mt_min
            mt.embed = orig_mt_embed
            shutil.rmtree(tmp, ignore_errors=True)

    def test_save_strategy_embeds_once_even_with_bypassed_cache(self):
        # Verify the local variable reuse itself avoids a second embed() call,
        # not only the cache.
        orig_embed = mp.embed
        strat_calls = []

        def _raw_counting_embed(text, **kw):
            strat_calls.append(text)
            return _det_vec(text, mp.DIM)

        try:
            mp.embed = _raw_counting_embed
            mp._save_strategy(
                "Run pytest with -q on the target test file before editing",
                problem_type="coding",
                grade="A",
                source_chunk="mem_test_strat",
                abstract=False,
            )
            self.assertEqual(len(strat_calls), 1, f"expected 1 strategy embed, got {strat_calls}")
        finally:
            mp.embed = orig_embed


if __name__ == "__main__":
    unittest.main(verbosity=2)
