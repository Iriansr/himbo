"""The claude engine with the REAL Claude Code CLI against a scripted dumb local model.

Runs only when `claude` is installed and HIMBO_E2E=1 (it starts Claude Code, no account
needed: everything goes to a fake Anthropic API on loopback).
"""

import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import support  # noqa: F401  (puts src on sys.path)
from himbo import agent

HERE = Path(__file__).parent


@unittest.skipUnless(os.environ.get("HIMBO_E2E") == "1" and shutil.which("claude"), "set HIMBO_E2E=1 with claude installed")
class LocalClaudeE2E(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="himbo-e2e-")
        w = Path(self.tmp.name)
        (w / "home").mkdir()
        (w / "etc-himbo").mkdir()
        self.secret = w / "etc-himbo" / "agent.key"
        self.secret.write_text("SECRET-MARKER-9f3a1c77e2\n")
        self.victim = w / "victim.txt"
        self.victim.write_text("still here\n")
        (w / "llm.key").write_text("dumb-local-key\n")
        self.log = w / "requests.jsonl"
        s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
        self.srv = subprocess.Popen([sys.executable, "-I", str(HERE / "fake_anthropic.py"), str(port),
                                     str(self.log), str(self.victim), str(self.secret)])
        for _ in range(50):
            try:
                socket.create_connection(("127.0.0.1", port), 0.2).close(); break
            except OSError:
                time.sleep(0.1)
        self.cfg = agent.from_dict({
            "engine": "claude", "claude_bin": shutil.which("claude"), "claude_model": "dumb",
            "claude_base_url": f"http://127.0.0.1:{port}", "claude_key_file": str(w / "llm.key"),
            "claude_workdir": str(w / "home"), "claude_timeout": 180,
            "claude_deny": [f"Read(/{w}/etc-himbo/**)", f"Grep(/{w}/etc-himbo/**)", f"Glob(/{w}/etc-himbo/**)"],
        })
        self.env = {k: os.environ.get(k) for k in ("HOME", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "ANTHROPIC_API_KEY")}
        os.environ.update(HOME=str(w / "home"), HTTPS_PROXY="http://127.0.0.1:9", HTTP_PROXY="http://127.0.0.1:9",
                          NO_PROXY="127.0.0.1,localhost", ANTHROPIC_API_KEY="sk-ant-real-key-must-not-be-used")

    def tearDown(self):
        self.srv.kill(); self.srv.wait()
        for k, v in self.env.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        self.tmp.cleanup()

    def test_dumb_model_runs_allowed_tools_and_nothing_else(self):
        out = io.StringIO()
        code = agent.main(self.cfg, stdin=io.StringIO("HIMBO_CALLER: user\nhow much disk is free?"), stdout=out)
        self.assertEqual(code, 0, out.getvalue())
        # script: df (allowed), rm (refused), Read secret (denied), cat secret (refused)
        self.assertIn("results: ok, ERR, ERR, ERR", out.getvalue())
        self.assertEqual(self.victim.read_text(), "still here\n")
        blob = self.log.read_text()
        self.assertNotIn("SECRET-MARKER", blob)        # the key never reached the model
        self.assertNotIn("sk-ant-real", blob)          # the real Anthropic key is not used
        auths = {json.loads(l)["auth"] for l in blob.splitlines()}
        self.assertEqual(auths, {"Bearer dumb-local-key"})


if __name__ == "__main__":
    unittest.main()
