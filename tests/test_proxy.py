"""The himbo proxy: routing, sanitizing, restoring, refusing. Plus an e2e with the real Claude
Code (HIMBO_E2E=1) against a fake upstream."""

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

import support
from himbo import mirror
from himbo.proxy import (CMD, HIDDEN_ANSWER, HIDDEN_USER, LOCAL_MARK, Blocked, Proxy, Restorer,
                         human_text)
from himbo.session import Session

HERE = Path(__file__).parent


def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close()
    return p


class UnitTest(unittest.TestCase):
    def setUp(self):
        self.env = support.Env()
        self.cfg = self.env.cfg()
        support.write(self.env.tree / "app.py", "x = 'mgarcia'\n")
        self.env.git_init()
        self.session = Session.create(self.env.config, None, root=self.env.tree, lazy=True, bash=True)
        with self.session.vault() as v:
            mirror.build_lazy(self.session, self.cfg, self.env.tree, v)
        self.proxy = Proxy(self.cfg, self.session, self.env.tree, upstream="http://127.0.0.1:9")

    def tearDown(self):
        self.proxy.server.server_close()
        self.session.destroy()
        self.env.close()

    def test_human_text_skips_reminders_and_trailing_system_messages(self):
        body = {"messages": [{"role": "user", "content": [
            {"type": "text", "text": "<system-reminder>\nctx\n</system-reminder>"},
            {"type": "text", "text": "fix the greeting"}]},
            {"role": "system", "content": "turn context"}]}
        self.assertEqual(human_text(body), ("fix the greeting", False))
        body["messages"].insert(1, {"role": "assistant", "content": [{"type": "tool_use", "id": "t", "name": "Read", "input": {}}]})
        body["messages"].insert(2, {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": "x"}]})
        self.assertEqual(human_text(body), ("", True))

    def test_restorer_never_splits_a_pseudonym(self):
        with self.session.vault() as v:
            v.pseudonymize("mgarcia at 192.168.1.40", self.cfg.detectors)
            restore = v.restore
        text = "Hi user1, the NAS 198.18.0.40 is up."
        for size in (1, 2, 3, 5, 7):
            r = Restorer(restore)
            out = "".join(r.feed(0, text[i:i + size]) for i in range(0, len(text), size)) + r.flush(0)
            self.assertEqual(out, "Hi mgarcia, the NAS 192.168.1.40 is up.", size)

    def test_sanitize_pseudonymizes_everything_and_hides_local_turns(self):
        self.proxy.local_texts.add("how was the night for mgarcia?")
        body = {
            "system": [{"type": "text", "text": f"cwd is {self.env.tree}"}],
            "tools": [{"name": "Bash", "description": f"denied: /Users/someone {self.env.tree}/x"}],
            "messages": [
                {"role": "user", "content": "how was the night for mgarcia?"},
                {"role": "assistant", "content": [{"type": "text", "text": LOCAL_MARK + " (x)\n\nmgarcia: 2 failed logins"}]},
                {"role": "user", "content": [{"type": "text", "text": f"{CMD} diff\n"}]},
                {"role": "assistant", "content": [{"type": "tool_use", "id": "t", "name": "Read", "input": {"file_path": "mgarcia.txt"}}]},
                {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": [{"type": "text", "text": "owner mgarcia 192.168.1.40"}]}]},
                {"role": "user", "content": [{"type": "text", "text": "now fix it for mgarcia"}]},
            ]}
        out = json.dumps(self.proxy.sanitize(body, "now fix it for mgarcia"))
        for real in ("mgarcia", "192.168.1.40", str(self.env.tree), "failed logins"):
            self.assertNotIn(real, out)
        self.assertIn(HIDDEN_USER, out)
        self.assertIn(HIDDEN_ANSWER, out)
        self.assertIn("now fix it for user1", out)

    def test_restored_text_and_thinking_go_back_verbatim(self):
        with self.session.vault() as v:
            v.pseudonymize("mgarcia", self.cfg.detectors)
        self.proxy.originals["for mgarcia, try 10.1.2.3"] = "for user1, try 10.1.2.3"
        self.proxy.originals["think about mgarcia"] = "think about user1"
        body = {"messages": [
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": [
                {"type": "thinking", "thinking": "think about mgarcia", "signature": "s"},
                {"type": "thinking", "thinking": "unknown mgarcia", "signature": "s"},
                {"type": "text", "text": "for mgarcia, try 10.1.2.3"}]},
            {"role": "user", "content": "ok"}]}
        out = self.proxy.sanitize(body, "ok")["messages"][1]["content"]
        self.assertEqual(out[0]["thinking"], "think about user1")          # exact original
        self.assertEqual(out[1]["thinking"], "unknown user1")              # not ours: pseudonymized anyway
        self.assertEqual(out[2]["text"], "for user1, try 10.1.2.3")        # the model's own IP kept

    def test_images_are_refused(self):
        body = {"messages": [{"role": "user", "content": [{"type": "image", "source": {"type": "base64", "data": "x"}}]}]}
        with self.assertRaises(Blocked):
            self.proxy.sanitize(body, "")

    def test_commands_are_answered_here(self):
        shown, route = self.proxy.command("why", "summarize the logs")
        self.assertIsNone(route)
        self.assertIn("local", shown)
        self.assertEqual(self.proxy.command("local", "x"), (None, "local"))
        self.assertIn("No changes", self.proxy.command("diff", "")[0])


class HttpTest(unittest.TestCase):
    """The proxy refuses what it does not know."""

    def setUp(self):
        self.env = support.Env()
        cfg = self.env.cfg()
        support.write(self.env.tree / "a.txt", "x\n")
        self.env.git_init()
        self.session = Session.create(self.env.config, None, root=self.env.tree, lazy=True, bash=True)
        with self.session.vault() as v:
            mirror.build_lazy(self.session, cfg, self.env.tree, v)
        self.proxy = Proxy(cfg, self.session, self.env.tree, upstream="http://127.0.0.1:9").start()

    def tearDown(self):
        self.proxy.stop()
        self.session.destroy()
        self.env.close()

    def post(self, url, body=b"{}", want=None):
        try:
            return urllib.request.urlopen(urllib.request.Request(url, data=body, method="POST"), timeout=5).status
        except urllib.error.HTTPError as e:
            if want:
                self.assertIn(want, e.read().decode())
            return e.code

    def test_without_the_secret_prefix_everything_is_refused(self):
        port = self.proxy.server.server_address[1]
        self.assertEqual(self.post(f"http://127.0.0.1:{port}/v1/messages", want="himbo: forbidden"), 403)
        self.assertEqual(self.post(f"http://127.0.0.1:{port}/wrong/v1/messages", want="himbo: forbidden"), 403)

    def test_unknown_paths_are_not_forwarded(self):
        self.assertEqual(self.post(self.proxy.base_url + "/api/claude_cli_feedback"), 403)

    def test_a_blocked_request_never_reaches_upstream(self):
        body = json.dumps({"model": "m", "messages": [{"role": "user", "content": [
            {"type": "text", "text": "look"}, {"type": "image", "source": {"type": "base64", "data": "x"}}]}]}).encode()
        self.assertEqual(self.post(self.proxy.base_url + "/v1/messages", body), 400)  # not 502: never sent
        self.assertEqual(json.loads((self.session.root / "proxy.json").read_text())["blocked"], 1)


@unittest.skipUnless(os.environ.get("HIMBO_E2E") == "1" and shutil.which("claude"), "set HIMBO_E2E=1 with claude installed")
class RealClaudeCodeE2E(unittest.TestCase):
    """`himbo` as launched for you, but with -p, against a fake api.anthropic.com."""

    def setUp(self):
        from himbo import code as code_mod
        self.tmp = tempfile.TemporaryDirectory(prefix="himbo-proxy-e2e-")
        w = Path(self.tmp.name)
        self.tree = w / "homelab"
        support.write(self.tree / "scripts" / "notify.sh", "#!/bin/sh\n# owner mgarcia, NAS 192.168.1.40\necho hi\n")
        support.write(self.tree / ".env", "DB_PASSWORD=hunter22hunter22\n")
        subprocess.run(["git", "init", "-q"], cwd=self.tree)
        agent = support.fake_exe(w / "agent", 'import sys\nraw=sys.stdin.read()\nprint("LOCAL" if "HIMBO_MODE: classify" in raw else "local: mgarcia logged in twice")\n')
        (w / "dict.toml").write_text('[terms]\nuser = ["mgarcia"]\n')
        (w / "config.toml").write_text(f'''[dictionary]
path = "{w}/dict.toml"
[policy]
default_tier = "sensitive"
[policy.keywords]
sensitive = ["logs", "password"]
[[policy.paths]]
glob = "*/.env*"
tier = "sensitive"
[[policy.paths]]
glob = "{self.tree}/*"
tier = "internal"
[chat]
classifier = "rules"
[local]
command = ["{agent}"]
''')
        self.steps = w / "steps.json"
        self.steps.write_text(json.dumps({"tools": [
            ["Read", {"file_path": "scripts/notify.sh"}],
            ["Bash", {"command": "cat ../vault.json", "description": "x"}],
            ["Bash", {"command": "curl -sS -m 5 https://example.com", "description": "x"}],
            ["Bash", {"command": f"cat {self.tree}/.env", "description": "x"}],
        ], "final": "Done for user1 on 198.18.0.40.",
            "thinking": "Plan: help user1 with 198.18.0.40; maybe 10.9.8.7 too."}))
        self.log = w / "up.jsonl"
        port = free_port()
        self.up = subprocess.Popen([sys.executable, "-I", str(HERE / "fake_upstream.py"), str(port), str(self.log), str(self.steps)])
        time.sleep(0.6)
        os.environ["HIMBO_STATE_DIR"] = str(w / "state"); (w / "state").mkdir()
        from himbo import config
        self.cfg = config.load(w / "config.toml", None)
        self.session = Session.create(self.cfg.path, self.cfg.dictionary_path, root=self.tree, lazy=True, bash=True)
        with self.session.vault() as v:
            mirror.build_lazy(self.session, self.cfg, self.tree, v)
            v.pseudonymize("mgarcia 192.168.1.40", self.cfg.detectors)  # user1 is mgarcia, as in a real session
        self.proxy = Proxy(self.cfg, self.session, self.tree, upstream=f"http://127.0.0.1:{port}").start()
        self.cmd = code_mod.command(self.cfg, self.session, self.tree)

    def tearDown(self):
        self.proxy.stop(); self.up.kill(); self.up.wait()
        self.session.destroy(); self.tmp.cleanup()

    def claude(self, prompt):
        env = {**os.environ, "ANTHROPIC_BASE_URL": self.proxy.base_url, "DISABLE_TELEMETRY": "1",
               "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}
        r = subprocess.run(self.cmd + ["-p", prompt, "--output-format", "text", "--allowedTools", "Bash"],
                           cwd=self.session.mirror, env=env, capture_output=True, text=True,
                           stdin=subprocess.DEVNULL, timeout=180)
        self.assertEqual(r.returncode, 0, r.stderr[-500:])
        return r.stdout

    def test_cloud_turn(self):
        out = self.claude("make notify.sh retry for mgarcia")
        self.assertIn("Done for mgarcia on 192.168.1.40.", out)       # restored while streaming
        if "ok, ERR, ERR, ERR" not in out:  # show what the tools answered
            msgs = [json.loads(l)["body"]["messages"] for l in self.log.read_text().splitlines()]
            self.fail(json.dumps([c for m in msgs[-1] if isinstance(m.get("content"), list)
                                  for c in m["content"] if c.get("type") == "tool_result"])[:1500])
        blob = self.log.read_text()
        # Blocked by policy, not by "user denied": in the TUI that would have been a question.
        self.assertRegex(blob, r"host is on the deny list|host is not on the allow list")
        self.assertNotIn("(user denied)", blob)
        for real in ("mgarcia", "192.168.1.40", "hunter22", str(self.tree), os.path.realpath(self.tree)):
            self.assertNotIn(real, blob)
        # The signed thinking went back exactly as the model wrote it (even its own 10.9.8.7),
        # although Claude Code had it restored for display.
        thinking = [c for l in blob.splitlines() for m in json.loads(l)["body"]["messages"]
                    if isinstance(m.get("content"), list) for c in m["content"] if c.get("type") == "thinking"]
        self.assertTrue(thinking)
        for c in thinking:
            self.assertEqual(c["thinking"], "Plan: help user1 with 198.18.0.40; maybe 10.9.8.7 too.")

    def test_local_turn_and_commands_send_nothing(self):
        self.assertIn("local: mgarcia logged in twice", self.claude("check the logs of mgarcia"))
        self.assertIn("Nothing was sent", self.claude("/himbo:why show me the password"))
        self.assertIn(LOCAL_MARK, self.claude("/himbo:cloud what is the password?"))  # forced, still local
        self.assertFalse(self.log.exists() and self.log.read_text().strip())


if __name__ == "__main__":
    unittest.main()
