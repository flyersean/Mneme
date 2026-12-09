"""Tests for extension manifest instructions, then_open actions, swarm init, and ~ browser paths."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SWARM_DIR = os.path.join(REPO_ROOT, "extensions", "swarm")
INIT_SCRIPT = os.path.join(SWARM_DIR, "scripts", "init_swarm.py")
SWARM_MANIFEST = os.path.join(SWARM_DIR, "extension.yaml")


class TestSwarmInitScript(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="mneme_swarm_init_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run(self, *args, env_extra=None):
        env = os.environ.copy()
        if env_extra:
            env.update(env_extra)
        return subprocess.run(
            [sys.executable, INIT_SCRIPT, *args],
            cwd=SWARM_DIR,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )

    def test_creates_new_folder_and_copies_files(self):
        target = os.path.join(self.tmp, "brand_new", "my_swarm")
        p = self._run("--path", target)
        self.assertEqual(p.returncode, 0, f"stderr: {p.stderr}\nstdout: {p.stdout}")
        for rel in (
            "swarm_orchestrator.py",
            "swarm_p_orchestrator.py",
            "swarm_config.yaml",
            os.path.join("scripts", "now.py"),
        ):
            fp = os.path.join(target, rel)
            self.assertTrue(os.path.isfile(fp), f"missing copied file: {rel}")

    def test_existing_folder_preserves_user_swarm_config(self):
        target = os.path.join(self.tmp, "existing_swarm")
        os.makedirs(target)
        custom = "# my custom swarm\nsteps: []\n"
        cfg_path = os.path.join(target, "swarm_config.yaml")
        with open(cfg_path, "w", encoding="utf-8") as f:
            f.write(custom)

        p = self._run("--path", target)
        self.assertEqual(p.returncode, 0, f"stderr: {p.stderr}\nstdout: {p.stdout}")
        with open(cfg_path, "r", encoding="utf-8") as f:
            self.assertEqual(f.read(), custom, "existing swarm_config.yaml was overwritten!")
        self.assertTrue(os.path.isfile(os.path.join(target, "swarm_orchestrator.py")))
        self.assertTrue(os.path.isfile(os.path.join(target, "swarm_p_orchestrator.py")))
        self.assertIn("kept existing", (p.stdout + p.stderr).lower())

    def test_relative_path_resolves_under_home(self):
        fake_home = os.path.join(self.tmp, "home")
        os.makedirs(fake_home)
        p = self._run("--path", "swarms/rel_test", env_extra={"HOME": fake_home})
        self.assertEqual(p.returncode, 0, f"stderr: {p.stderr}\nstdout: {p.stdout}")
        expected = os.path.join(fake_home, "swarms", "rel_test")
        self.assertTrue(os.path.isfile(os.path.join(expected, "swarm_config.yaml")))
        self.assertTrue(os.path.isfile(os.path.join(expected, "swarm_orchestrator.py")))

    def test_rejects_empty_path(self):
        p = self._run("--path", "   ", env_extra={"SWARM_PATH": ""})
        self.assertNotEqual(p.returncode, 0)

    def test_rejects_file_target(self):
        fp = os.path.join(self.tmp, "not_a_dir.txt")
        with open(fp, "w", encoding="utf-8") as f:
            f.write("hi")
        p = self._run("--path", fp)
        self.assertNotEqual(p.returncode, 0)

    def test_rejects_template_dir_itself(self):
        p = self._run("--path", SWARM_DIR)
        self.assertNotEqual(p.returncode, 0)

    def test_rejects_root_dir(self):
        p = self._run("--path", "/")
        self.assertNotEqual(p.returncode, 0)


class TestSwarmManifest(unittest.TestCase):
    def test_swarm_manifest_uses_folder_workflow_without_config_file(self):
        with open(SWARM_MANIFEST, "r", encoding="utf-8") as f:
            m = yaml.safe_load(f)
        self.assertIsNone(m.get("config_file"), "swarm manifest should not expose config_file in Configure popup")
        self.assertTrue(str(m.get("instructions") or "").strip(), "swarm manifest must include instructions")
        keys = [c.get("key") for c in (m.get("config") or [])]
        self.assertIn("SWARM_PATH", keys)
        actions = {a["id"]: a for a in (m.get("actions") or [])}
        self.assertIn("init_open", actions)
        self.assertEqual(actions["init_open"]["type"], "run_command")
        self.assertIn("{SWARM_PATH}", actions["init_open"].get("then_open", ""))
        self.assertIn("open_inspector", actions)
        self.assertEqual(actions["open_inspector"]["type"], "open_url")
        self.assertIn("{SWARM_PATH}", actions["open_inspector"].get("url", ""))


class TestProxyExtHelpers(unittest.TestCase):
    """Extract pure helper functions from proxy/mneme_proxy.py via AST so tests run fast without starting Flask."""

    @classmethod
    def setUpClass(cls):
        import ast
        import re
        import urllib.parse

        proxy_path = os.path.join(REPO_ROOT, "proxy", "mneme_proxy.py")
        with open(proxy_path, "r", encoding="utf-8") as f:
            src = f.read()
        tree = ast.parse(src)
        wanted = {
            "_normalize_ext_actions",
            "_ext_effective_env",
            "_ext_subst",
            "_ext_subst_url",
            "_ext_resolve_actions",
            "_within",
            "_resolve_browser_path",
        }
        ns = {
            "os": os,
            "re": re,
            "urllib": urllib,
            "PORT": 8080,
            "_EXT_ACTION_TYPES": ("open_url", "http_post", "run_command"),
            "_ext_read_env": lambda name: {},
            "_ext_is_running": lambda name: False,
        }
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name in wanted:
                mod = ast.Module(body=[node], type_ignores=[])
                exec(compile(mod, proxy_path, "exec"), ns)
        cls.ns = ns

    def test_normalize_preserves_then_open(self):
        norm = self.ns["_normalize_ext_actions"]
        acts = norm([{
            "id": "init_open",
            "label": "Initialize & Open",
            "type": "run_command",
            "command": ["python3", "scripts/init_swarm.py", "--path", "{SWARM_PATH}"],
            "then_open": "/inspector?path={SWARM_PATH}",
            "primary": True,
        }])
        self.assertEqual(len(acts), 1)
        self.assertEqual(acts[0]["then_open"], "/inspector?path={SWARM_PATH}")

    def test_resolve_substitutes_then_open_and_encodes_query_spaces(self):
        resolve = self.ns["_ext_resolve_actions"]
        norm = self.ns["_normalize_ext_actions"]
        manifest = {
            "name": "swarm",
            "dir": "swarm",
            "path": SWARM_DIR,
            "config": [{"key": "SWARM_PATH", "default": "~/my swarms/demo"}],
            "actions": norm([
                {
                    "id": "init_open",
                    "type": "run_command",
                    "command": ["python3", "scripts/init_swarm.py", "--path", "{SWARM_PATH}"],
                    "then_open": "/inspector?path={SWARM_PATH}",
                },
                {
                    "id": "open_inspector",
                    "type": "open_url",
                    "url": "/inspector?path={SWARM_PATH}",
                },
                {
                    "id": "open_canvas",
                    "type": "open_url",
                    "url": "http://localhost:{CANVAS_PORT}",
                },
            ]),
        }
        manifest["config"].append({"key": "CANVAS_PORT", "default": 9090})
        resolved = {a["id"]: a for a in resolve(manifest, running=True)}
        # command arg keeps raw spaces (passed as argv, not shell)
        self.assertEqual(resolved["init_open"]["command"][-1], "~/my swarms/demo")
        # query param in URL encodes spaces cleanly
        self.assertEqual(resolved["init_open"]["then_open"], "/inspector?path=~/my%20swarms/demo")
        self.assertEqual(resolved["open_inspector"]["url"], "/inspector?path=~/my%20swarms/demo")
        self.assertEqual(resolved["open_inspector"]["url_template"], "/inspector?path={SWARM_PATH}")
        # non-query URL stays intact
        self.assertEqual(resolved["open_canvas"]["url"], "http://localhost:9090")

    def test_resolve_browser_path_expands_tilde_and_stays_scoped(self):
        fn = self.ns.get("_resolve_browser_path")
        within = self.ns["_within"]
        self.assertIsNotNone(fn, "_resolve_browser_path must exist in mneme_proxy.py")
        home = os.path.realpath(os.path.expanduser("~"))
        p = fn("~/swarms/test", home)
        self.assertEqual(p, os.path.join(home, "swarms", "test"))
        self.assertTrue(within(p, home))
        # Path outside root is still caught by _within
        outside = fn("/etc/passwd", home)
        self.assertFalse(within(outside, home))


if __name__ == "__main__":
    unittest.main()
