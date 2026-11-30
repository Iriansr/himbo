import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

import support
from himbo import classify, hooks, mirror
from himbo.session import Session


class ClassifyTest(unittest.TestCase):
    def setUp(self):
        self.env = support.Env()
        self.cfg = self.env.cfg()

    def tearDown(self):
        self.env.close()

    def test_internal_files_go_to_cloud(self):
        f = support.write(self.env.tree / "app.py", "print(1)\n")
        d = classify.decide("refactor this", [f], self.cfg.policy)
        self.assertEqual((d.route, d.tier), ("cloud", "internal"))

    def test_sensitive_file_goes_local(self):
        f = support.write(self.env.tree / ".env", "X=1\n")
        d = classify.decide("refactor this", [f], self.cfg.policy)
        self.assertEqual((d.route, d.tier), ("local", "sensitive"))
        self.assertEqual(d.blocked_files, [str(f)])

    def test_unknown_files_default_to_sensitive(self):
        d = classify.decide("look", [Path("/opt/elsewhere/x.txt")], self.cfg.policy)
        self.assertEqual(d.route, "local")

    def test_keywords_are_accent_and_case_insensitive(self):
        f = support.write(self.env.tree / "a.py", "")
        d = classify.decide("cambia la CONTRASENA del admin", [f], self.cfg.policy)
        self.assertEqual(d.route, "local")

    def test_mentioned_paths_only_count_with_explicit_rules(self):
        self.assertEqual(classify.decide("read /var/log/auth.log", [], self.cfg.policy).tier, "sensitive")
        f = support.write(self.env.tree / "a.py", "")
        self.assertEqual(classify.decide("fix the /api endpoint", [f], self.cfg.policy).route, "cloud")

    def test_symlink_into_sensitive_location_is_sensitive(self):
        target = support.write(self.env.dir / "outside" / ".env.prod", "X=1\n")
        link = self.env.tree / "innocent.txt"
        os.symlink(target, link)
        self.assertEqual(classify.path_tier(link, self.cfg.policy)[0], "sensitive")

    def test_default_route_without_files(self):
        self.assertEqual(classify.decide("explain nftables", [], self.cfg.policy).route, "local")


class MirrorTest(unittest.TestCase):
    def setUp(self):
        self.env = support.Env()
        self.cfg = self.env.cfg()
        t = self.env.tree
        support.write(t / "notes-mgarcia.md", "Owner: Martín García <mgarcia@gmail.com>\nhost casa-srv at 192.168.1.40\n")
        support.write(t / "src" / "app.py", "HOST = '192.168.1.40'\nprint('hi')\n")
        (t / "blob.bin").write_bytes(b"\0\1\2")
        os.symlink("/etc/hosts", t / "link")
        self.env.git_init()
        self.session = Session.create(self.env.config, None)

    def tearDown(self):
        self.session.destroy()
        self.env.close()

    def build(self, inputs):
        files, skipped = mirror.expand(self.env.tree, inputs)
        with self.session.vault() as v:
            m = mirror.build(self.session, self.cfg, self.env.tree, files, v)
        return m, skipped

    def test_mirror_is_pseudonymized_including_paths(self):
        m, skipped = self.build(["."])
        names = {p for _, p in m.entries}
        self.assertIn("notes-user1.md", names)
        self.assertIn("link: symlink", skipped)
        self.assertIn("blob.bin: binary", m.skipped)
        body = (self.session.mirror / "notes-user1.md").read_text()
        for real in ("García", "gmail", "casa-srv", "192.168"):
            self.assertNotIn(real, body)
        self.assertFalse((self.session.mirror / ".git").exists())
        # nothing of the real tree leaks in any mirror file
        for p in self.session.mirror.rglob("*"):
            if p.is_file():
                self.assertNotIn("mgarcia", p.read_text())

    def test_patch_roundtrip(self):
        self.build(["."])
        app = self.session.mirror / "src" / "app.py"
        app.write_text(app.read_text().replace("print('hi')", "print('hi from node1')") + "# owner user1\n")
        support.write(self.session.mirror / "docs" / "user1.md", "Contact email1@mail.example.invalid\n")
        with self.session.vault(write=False) as v:
            patch = v.restore(mirror.pseudo_patch(self.session))
        self.assertIn("docs/mgarcia.md", patch)
        mirror.check_patch(self.env.tree, patch)
        mirror.apply_patch(self.env.tree, patch)
        self.assertEqual((self.env.tree / "src/app.py").read_text(),
                         "HOST = '192.168.1.40'\nprint('hi from node1')\n# owner mgarcia\n")
        self.assertEqual((self.env.tree / "docs/mgarcia.md").read_text(), "Contact mgarcia@gmail.com\n")

    def test_sensitive_files_are_refused(self):
        support.write(self.env.tree / ".env", "SECRET=1\n")
        files, _ = mirror.expand(self.env.tree, [".env"])
        with self.session.vault() as v, self.assertRaises(mirror.MirrorError):
            mirror.build(self.session, self.cfg, self.env.tree, files, v)

    def test_outside_root_is_refused(self):
        with self.assertRaises(mirror.MirrorError):
            mirror.expand(self.env.tree, ["../config.toml"])


class HookTest(unittest.TestCase):
    def setUp(self):
        self.env = support.Env()
        self.session = Session.create(self.env.config, None)
        support.write(self.session.mirror / "a.txt", "x\n")
        os.symlink("/etc", self.session.mirror / "escape")

    def tearDown(self):
        self.session.destroy()
        self.env.close()

    def guard(self, tool, **args):
        return hooks.guard(self.session, {"tool_name": tool, "tool_input": args, "cwd": str(self.session.mirror)})[0]

    def test_guard(self):
        m = self.session.mirror
        self.assertEqual(self.guard("Read", file_path=str(m / "a.txt")), 0)
        self.assertEqual(self.guard("Read", file_path="a.txt"), 0)
        self.assertEqual(self.guard("Edit", file_path=str(m / "new" / "b.txt")), 0)
        self.assertEqual(self.guard("Glob", pattern="**/*.py"), 0)
        self.assertEqual(self.guard("mcp__himbo__local_agent", task="x"), 2)  # off by default
        self.assertEqual(self.guard("Read", file_path="/etc/passwd"), 2)
        self.assertEqual(self.guard("Read", file_path="../../x"), 2)
        self.assertEqual(self.guard("Read", file_path="escape/passwd"), 2)  # symlink out
        self.assertEqual(self.guard("Grep", pattern="x", path="/Users"), 2)
        self.assertEqual(self.guard("Glob", pattern="/etc/*"), 2)
        self.assertEqual(self.guard("Glob", pattern="../*"), 2)
        self.assertEqual(self.guard("Bash", command="ls"), 2)
        self.assertEqual(self.guard("WebFetch", url="https://x"), 2)
        self.assertEqual(self.guard("SomeFutureTool"), 2)
        self.assertEqual(self.guard("mcp__other__tool"), 2)

    def test_guard_allows_local_agent_only_when_enabled(self):
        s = Session.create(self.env.config, None, local_agent=True)
        try:
            ev = {"tool_name": "mcp__himbo__local_agent", "tool_input": {"task": "x"}, "cwd": str(s.mirror)}
            self.assertEqual(hooks.guard(s, ev)[0], 0)
            self.assertEqual(hooks.guard(s, {**ev, "tool_name": "mcp__other__x"})[0], 2)
        finally:
            s.destroy()

    def test_prompt_hook(self):
        code, msg = hooks.prompt(self.session, {"prompt": "why does user1 fail?"})
        self.assertEqual(code, 0)
        code, msg = hooks.prompt(self.session, {"prompt": "why does mgarcia fail on 192.168.1.40?"})
        self.assertEqual(code, 2)
        self.assertIn("why does user1 fail on 198.18.0.40?", msg)

    def test_guard_blocks_even_if_python_cannot_start(self):
        from himbo import cloud
        cmd = cloud._hook_cmd(self.session, "guard").replace(sys.executable, "/nonexistent/python")
        r = subprocess.run(["/bin/sh", "-c", cmd], input="{}", capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)

    def test_hook_process_blocks_with_exit_2_and_fails_closed(self):
        env = {**os.environ, "PYTHONPATH": str(support.SRC)}
        base = [sys.executable, "-P", "-m", "himbo", "--session", str(self.session.root), "hook", "guard"]
        r = subprocess.run(base, input=json.dumps({"tool_name": "Bash", "tool_input": {}}),
                           capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 2)
        self.assertIn("not allowed", r.stderr)
        r = subprocess.run(base, input="not json", capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 2)
        r = subprocess.run(base, input=json.dumps({"tool_name": "Read", "tool_input": {"file_path": "a.txt"},
                                                    "cwd": str(self.session.mirror)}),
                           capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)

class MacAliasTest(unittest.TestCase):
    def test_a_rule_for_var_matches_a_resolved_private_var_path(self):
        from himbo.classify import path_tier
        from himbo.config import PathRule, Policy
        pol = Policy(default_tier="sensitive", paths=[PathRule(glob="/var/folders/x/tree/*", tier="internal")])
        self.assertEqual(path_tier("/private/var/folders/x/tree/scripts/a.sh", pol)[0], "internal")


if __name__ == "__main__":
    unittest.main()
