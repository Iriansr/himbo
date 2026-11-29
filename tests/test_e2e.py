"""End to end, with a fake `claude` and a fake local agent. Nothing here talks to Anthropic."""

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import support
from himbo import config, mcp_server
from himbo.obfuscate import DetectorUnavailable, obfuscate
from himbo.pseudo import Vault
from himbo.session import Session

FAKE_CLAUDE = r'''
import json, os, sys, pathlib
args = sys.argv[1:]
assert "--restricted" in args and "--strict-mcp-config" in args
settings = json.load(open(args[args.index("--settings") + 1]))
assert settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"].endswith("|| exit 2")
assert settings["hooks"]["UserPromptSubmit"][0]["hooks"][0]["command"].endswith("|| exit 2")
servers = list(json.load(open(args[args.index("--mcp-config") + 1]))["mcpServers"])
sysnote = args[args.index("--append-system-prompt") + 1]
with pathlib.Path(os.environ["FAKE_LOG"]).open("a") as f:
    f.write(json.dumps({"args": args, "cwd": os.getcwd(), "servers": servers,
                        "allow": settings["permissions"]["allow"], "agent_note": "local_agent" in sysnote,
                        "files": {str(p): p.read_text() for p in pathlib.Path(".").rglob("*") if p.is_file()}}) + "\n")
app = pathlib.Path("app.py")
if app.exists():
    app.write_text(app.read_text().replace("TODO", "fixed for user1 on 198.18.0.40"))
print("Done. I changed app.py for user1.")
'''

FAKE_AGENT = r'''
import os, sys, pathlib
raw = sys.stdin.read()
header, task = raw.split("\n", 1)
assert header.startswith("HIMBO_CALLER: ")
pathlib.Path(os.environ["FAKE_AGENT_LOG"]).write_text(header + "|" + task)
print("sshd on casa-srv: 3 failed logins for mgarcia from 192.168.1.77")
if "escalate" in task:
    print("HIMBO_ESCALATE: why would mgarcia fail on casa-srv with publickey?")
'''


class E2E(unittest.TestCase):
    def setUp(self):
        self.fakes = tempfile.TemporaryDirectory(prefix="himbo-fakes-")
        d = Path(self.fakes.name)
        self.claude = support.fake_exe(d / "fake-claude", FAKE_CLAUDE)
        self.agent = support.fake_exe(d / "fake-agent", FAKE_AGENT)
        self.env = support.Env(local_command=[str(self.agent)], claude=str(self.claude))
        os.environ["FAKE_LOG"] = str(self.env.dir / "claude.log")
        os.environ["FAKE_AGENT_LOG"] = str(self.env.dir / "agent.log")
        support.write(self.env.tree / "app.py", "# TODO for mgarcia on 192.168.1.40\n")
        support.write(self.env.tree / ".env", "DB_PASSWORD=hunter22hunter\n")
        self.env.git_init()

    def tearDown(self):
        self.env.close()
        self.fakes.cleanup()

    def calls(self):
        p = self.env.dir / "claude.log"
        return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []

    def test_cloud_run_obfuscates_and_restores(self):
        r = self.env.himbo("run", "fix the TODO for mgarcia", "-f", "app.py", "-y", "--apply")
        self.assertEqual(r.returncode, 0, r.stderr)
        (call,) = self.calls()
        sent = json.dumps(call)
        for real in ("mgarcia", "192.168", "hunter22"):
            self.assertNotIn(real, sent)
        self.assertIn("fix the TODO for user1", call["args"])
        self.assertEqual(list(call["files"]), ["app.py"])
        self.assertIn("I changed app.py for mgarcia", r.stdout)
        self.assertEqual((self.env.tree / "app.py").read_text(), "# fixed for mgarcia on 192.168.1.40 for mgarcia on 192.168.1.40\n")
        # session directory (holding the mapping) is gone, the audit has metadata only
        self.assertFalse(os.path.exists(call["cwd"]))
        audit = (self.env.state / "audit.jsonl").read_text()
        self.assertIn('"cloud_run"', audit)
        self.assertNotIn("TODO", audit)

    def test_local_agent_is_off_by_default_and_opt_in_per_task(self):
        self.env.himbo("run", "fix the TODO", "-f", "app.py", "-y", "--no-apply")
        self.env.himbo("run", "fix the TODO", "-f", "app.py", "-y", "--no-apply", "--with-local-agent")
        off, on = self.calls()
        self.assertEqual((off["servers"], off["allow"], off["agent_note"]), ([], [], False))
        self.assertEqual((on["servers"], on["allow"], on["agent_note"]), (["himbo"], ["mcp__himbo__local_agent"], True))

    def test_sensitive_never_goes_to_cloud(self):
        r = self.env.himbo("run", "check this", "-f", ".env", "--cloud", "-y")
        self.assertEqual(r.returncode, 3)
        r = self.env.himbo("run", "summarize the logs", "-f", "app.py", "--cloud", "-y")
        self.assertEqual(r.returncode, 3)
        self.assertEqual(self.calls(), [])

    def test_confirmation_required_without_tty(self):
        r = self.env.himbo("run", "fix the TODO", "-f", "app.py")
        self.assertEqual(r.returncode, 0)
        self.assertIn("needs confirmation", r.stderr)
        self.assertEqual(self.calls(), [])

    def test_local_route_and_escalation(self):
        r = self.env.himbo("run", "summarize the logs and escalate", "-y")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("route=local", r.stderr)
        self.assertIn("3 failed logins for mgarcia", r.stdout)  # local output stays real
        (call,) = self.calls()
        q = call["args"][call["args"].index("-p") + 1]
        self.assertEqual(q, "why would user1 fail on host1 with publickey?")

    def test_dry_run_never_calls_the_local_agent(self):
        r = self.env.himbo("run", "summarize the logs", "--dry-run")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse((self.env.dir / "agent.log").exists())

    def test_dry_run_keeps_mirror(self):
        r = self.env.himbo("run", "x", "-f", "app.py", "--dry-run")
        self.assertEqual(r.returncode, 0, r.stderr)
        path = r.stderr.split("session kept at ")[1].strip()
        with open(os.path.join(path, "mirror", "app.py")) as f:
            self.assertIn("user1", f.read())
        Session.open(path).destroy()

    def test_local_route_tells_the_agent_the_answer_is_for_the_user(self):
        self.env.himbo("run", "summarize the logs", "-y")
        self.assertTrue((self.env.dir / "agent.log").read_text().startswith("HIMBO_CALLER: user|"))

    def test_scan_dictionary_only(self):
        support.write(self.env.tree / "x.txt", "ip 10.1.2.3 and token ghp_abcdefghijklmnopqrstuvwxyz0123456789\n")
        self.assertEqual(self.env.himbo("scan", "--fail", "--dictionary-only", "x.txt").returncode, 0)
        self.assertEqual(self.env.himbo("scan", "--fail", "--dictionary-only", "app.py").returncode, 1)

    def test_scan_fail_for_precommit(self):
        r = self.env.himbo("scan", "--fail", "app.py")
        self.assertEqual(r.returncode, 1)
        self.assertIn("app.py:1: user", r.stdout)
        self.assertNotIn("mgarcia", r.stdout)  # values hidden unless --show


class MCPTest(unittest.TestCase):
    def setUp(self):
        self.fakes = tempfile.TemporaryDirectory(prefix="himbo-fakes-")
        self.agent = support.fake_exe(Path(self.fakes.name) / "fake-agent", FAKE_AGENT)
        self.env = support.Env(local_command=[str(self.agent)])
        os.environ["FAKE_AGENT_LOG"] = str(self.env.dir / "agent.log")
        self.session = Session.create(self.env.config, None, local_agent=True)
        with self.session.vault() as v:
            v.pseudonymize("mgarcia casa-srv", self.env.cfg().detectors)

    def tearDown(self):
        self.session.destroy()
        self.env.close()
        self.fakes.cleanup()

    def test_protocol_and_translation(self):
        msgs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
             "params": {"name": "local_agent", "arguments": {"task": "why does user1 fail on host1?"}}},
        ]
        env = {**os.environ, "PYTHONPATH": str(support.SRC)}
        r = subprocess.run([sys.executable, "-P", "-m", "himbo", "--session", str(self.session.root), "mcp"],
                           input="\n".join(json.dumps(m) for m in msgs) + "\n",
                           capture_output=True, text=True, env=env, timeout=30)
        out = [json.loads(x) for x in r.stdout.splitlines()]
        self.assertEqual([o["id"] for o in out], [1, 2, 3])
        self.assertEqual(out[0]["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(out[1]["result"]["tools"][0]["name"], "local_agent")
        res = out[2]["result"]
        self.assertFalse(res["isError"])
        text = res["content"][0]["text"]
        self.assertEqual(text.strip(), "sshd on host1: 3 failed logins for user1 from 198.18.0.77")
        # the local agent received the real values
        self.assertEqual((self.env.dir / "agent.log").read_text(), "HIMBO_CALLER: cloud|why does mgarcia fail on casa-srv?")

    def test_server_offers_nothing_when_not_enabled(self):
        s = Session.create(self.env.config, None)
        try:
            msgs = [{"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                    {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                     "params": {"name": "local_agent", "arguments": {"task": "x"}}}]
            env = {**os.environ, "PYTHONPATH": str(support.SRC)}
            r = subprocess.run([sys.executable, "-P", "-m", "himbo", "--session", str(s.root), "mcp"],
                               input="\n".join(json.dumps(m) for m in msgs) + "\n",
                               capture_output=True, text=True, env=env, timeout=30)
            out = [json.loads(x) for x in r.stdout.splitlines()]
            self.assertEqual(out[0]["result"]["tools"], [])
            self.assertIn("error", out[1])
            self.assertFalse((self.env.dir / "agent.log").exists())
        finally:
            s.destroy()

    def test_answer_cap(self):
        cfg = self.env.cfg()
        cfg.local.max_answer_to_cloud = 10
        ok, text = mcp_server.call_local_agent(self.session, cfg, "x")
        self.assertTrue(ok)
        self.assertIn("[truncated by himbo", text)


class LLMDetectorTest(unittest.TestCase):
    def setUp(self):
        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                text = body["messages"][1]["content"]
                found = [w for w in ("Marta", "Sepúlveda", "notreal") if w in text] + ["hallucinated"]
                data = json.dumps({"choices": [{"message": {"content": json.dumps(found)}}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_port}/v1/chat/completions"

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def cfg(self, url, required=True):
        env = support.Env(extra_config="")
        cfg = env.cfg()
        env.close()
        cfg.llm.enabled, cfg.llm.url, cfg.llm.model, cfg.llm.required = True, url, "m", required
        return cfg

    def test_llm_terms_are_pseudonymized(self):
        v = Vault()
        out = obfuscate(self.cfg(self.url), v, "Marta lives in Sepúlveda")
        self.assertEqual(out, "Term1 lives in Term2")  # case follows the original
        self.assertNotIn("hallucinated", v.extra_terms)  # only real substrings are accepted

    def test_required_detector_down_blocks(self):
        with self.assertRaises(DetectorUnavailable):
            obfuscate(self.cfg("http://127.0.0.1:9/none"), Vault(), "Marta")
        self.assertEqual(obfuscate(self.cfg("http://127.0.0.1:9/none", required=False), Vault(), "Marta"), "Marta")


class ConfigTest(unittest.TestCase):
    def test_examples_load(self):
        cfg = config.load(str(support.ROOT / "examples" / "config.toml"))
        self.assertEqual(cfg.policy.default_tier, "sensitive")
        self.assertIn("user", cfg.detectors.terms)

    def test_unknown_keys_are_errors(self):
        env = support.Env(extra_config="typo = 1")
        try:
            with self.assertRaises(config.ConfigError):
                env.cfg()
        finally:
            env.close()


if __name__ == "__main__":
    unittest.main()
