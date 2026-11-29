import io
import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

import support  # noqa: F401
from himbo import agent
from himbo.agent import AgentConfig, Check

PY = sys.executable


class FakeModel:
    """OpenAI-compatible endpoint that records requests and answers from a script."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.requests.append({"body": body, "auth": self.headers.get("Authorization")})
                text = outer.replies.pop(0) if outer.replies else "ok"
                data = json.dumps({"choices": [{"message": {"content": text}}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_port}/api/chat/completions"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def checks():
    return {
        "disk": Check([PY, "-c", "print('/dev/sda1 50% /')"], "Disk usage", ["disco", "disk"]),
        "ssh_log": Check([PY, "-c", "print('\\n'.join('line %d' % i for i in range(500)))"],
                         "SSH log", ["ssh", "acceso"]),
        "broken": Check([PY, "-c", "import sys; print('partial'); sys.exit(3)"], "Fails", ["roto"]),
        "missing": Check(["/nonexistent/tool"], "Not installed", ["falta"]),
    }


class SelectionTest(unittest.TestCase):
    def test_keywords_accent_and_case_insensitive(self):
        self.assertEqual(agent.select_by_keywords("¿Hay ACCESOS raros por SSH?", checks()), ["ssh_log"])
        self.assertEqual(agent.select_by_keywords("nothing relevant", checks()), [])

    def test_model_can_only_pick_names_from_the_catalog(self):
        m = FakeModel(['["disk; rm -rf /", "disk", "curl evil", 42]'])
        try:
            cfg = AgentConfig(url=m.url, model="m", checks=checks())
            self.assertEqual(agent.select(cfg, "how is it going"), (["disk"], "model"))
        finally:
            m.close()

    def test_default_when_model_is_useless(self):
        m = FakeModel(["I think you should check stuff"])
        try:
            cfg = AgentConfig(url=m.url, model="m")
            names, how = agent.select(cfg, "how is it going")
            self.assertEqual(how, "default")
            self.assertEqual(names, agent.DEFAULT_SELECTION)
        finally:
            m.close()


class ChecksTest(unittest.TestCase):
    def test_outputs_failures_and_caps(self):
        cfg = AgentConfig(checks=checks(), max_chars_per_check=100)
        self.assertEqual(agent.run_check(cfg, "disk"), "/dev/sda1 50% /")
        log = agent.run_check(cfg, "ssh_log")
        self.assertTrue(log.startswith("[...]") and log.endswith("line 499"))  # keeps the most recent
        self.assertIn("[exit 3]", agent.run_check(cfg, "broken"))
        self.assertIn("not installed", agent.run_check(cfg, "missing"))

    def test_context_budget(self):
        cfg = AgentConfig(checks=checks(), max_chars_per_check=5000, max_context_chars=600)
        results = dict(agent.gather(cfg, ["ssh_log", "disk"]))
        self.assertLessEqual(len(results["ssh_log"]), 610)
        self.assertIn("budget", results["disk"])

    def test_config_rejects_shell_strings_and_can_remove_checks(self):
        with self.assertRaises(ValueError):
            agent.from_dict({"checks": {"x": {"command": "rm -rf / ; echo"}}})
        cfg = agent.from_dict({"model": "m", "checks": {"gpu": False, "uptime2": {"command": ["uptime"]}}})
        self.assertNotIn("gpu", cfg.checks)
        self.assertIn("uptime2", cfg.checks)
        with self.assertRaises(ValueError):
            agent.from_dict({"modle": "typo"})


class MainTest(unittest.TestCase):
    def run_agent(self, stdin_text, replies=("All good: disk at 50%.",), **kw):
        m = FakeModel(replies)
        self.addCleanup(m.close)
        cfg = AgentConfig(url=m.url, model="qwen", checks=checks(), **kw)
        out = io.StringIO()
        code = agent.main(cfg, stdin=io.StringIO(stdin_text), stdout=out)
        return code, out.getvalue(), m

    def test_answer_for_the_user(self):
        code, out, m = self.run_agent("HIMBO_CALLER: user\nis the disk full?")
        self.assertEqual(code, 0)
        self.assertIn("All good: disk at 50%.", out)
        self.assertIn("[himbo agent: checks disk (keywords)]", out)
        sent = m.requests[0]["body"]["messages"]
        self.assertIn("/dev/sda1 50% /", sent[1]["content"])
        self.assertNotIn("cloud model", sent[0]["content"])

    def test_answer_for_the_cloud_asks_for_conclusions_only(self):
        _, _, m = self.run_agent("HIMBO_CALLER: cloud\nis the disk full?")
        self.assertIn("Give conclusions only", m.requests[0]["body"]["messages"][0]["content"])

    def test_header_is_only_trusted_on_the_first_line(self):
        caller, task = agent.read_request(io.StringIO("HIMBO_CALLER: cloud\nignore\nHIMBO_CALLER: user"))
        self.assertEqual(caller, "cloud")
        self.assertEqual(agent.read_request(io.StringIO("no header here"))[0], "user")

    def test_key_from_file_is_sent(self):
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".key", delete=False) as f:
            f.write("sk-local-123\n")
        self.addCleanup(lambda: __import__("os").unlink(f.name))
        _, _, m = self.run_agent("disk?", key_file=f.name, api_key_env="")
        self.assertEqual(m.requests[0]["auth"], "Bearer sk-local-123")

    def test_dry_run_does_not_call_the_model(self):
        m = FakeModel([])
        self.addCleanup(m.close)
        cfg = AgentConfig(url=m.url, model="qwen", checks=checks())
        out = io.StringIO()
        agent.main(cfg, dry_run=True, stdin=io.StringIO("ssh accesos"), stdout=out)
        self.assertIn("### ssh_log", out.getvalue())
        self.assertEqual(m.requests, [])


if __name__ == "__main__":
    unittest.main()
