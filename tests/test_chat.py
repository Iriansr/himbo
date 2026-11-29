"""Chat and lazy mirror, with a fake stream-json claude that runs the hooks like Claude Code."""

import json
import os
import tempfile
import unittest
from pathlib import Path

import support
from himbo import hooks, mirror
from himbo.session import Session

FAKE_STREAM_CLAUDE = r'''
import json, os, sys, subprocess, pathlib
args = sys.argv[1:]
assert "--input-format" in args and "stream-json" in args and "--restricted" in args
settings = json.load(open(args[args.index("--settings") + 1]))
guard = settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
log = pathlib.Path(os.environ["FAKE_LOG"])
def emit(ev):
    sys.stdout.write(json.dumps(ev) + "\n"); sys.stdout.flush()
def tool(name, inp):
    """What Claude Code does before every tool call: run the PreToolUse hook."""
    ev = {"tool_name": name, "tool_input": inp, "cwd": os.getcwd()}
    r = subprocess.run(["/bin/sh", "-c", guard], input=json.dumps(ev), capture_output=True, text=True)
    return r.returncode, r.stderr
for line in sys.stdin:
    msg = json.loads(line)["message"]["content"]
    names = sorted(str(p) for p in pathlib.Path(".").rglob("*") if p.is_file())
    with log.open("a") as f:
        f.write(json.dumps({"msg": msg, "tree": names,
                            "app_before": pathlib.Path("app.py").read_text()}) + "\n")
    emit({"type": "system", "subtype": "init", "session_id": "sess-1"})
    if "greeting" in msg:
        code, err = tool("Read", {"file_path": os.path.abspath("app.py")})
        assert code == 0, err
        text = pathlib.Path("app.py").read_text()
        emit({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "Read", "input": {"file_path": os.path.abspath("app.py")}}]}})
        pathlib.Path("app.py").write_text(text.replace("hello", "hello user1"))
        code, err = tool("Read", {"file_path": "/etc/passwd"})
        emit({"type": "user", "message": {"content": [{"type": "tool_result", "is_error": True,
                                                       "content": err.strip()}]}})
        emit({"type": "assistant", "message": {"content": [{"type": "text", "text": "Done: greets user1 on 198.18.0.40"}]}})
    else:
        emit({"type": "assistant", "message": {"content": [{"type": "text", "text": "ok"}]}})
    emit({"type": "result", "subtype": "success", "is_error": False})
'''

FAKE_AGENT = r'''
import os, sys, pathlib
raw = sys.stdin.read()
lines = raw.split("\n")
caller = lines[0]
mode = "classify" if len(lines) > 1 and lines[1] == "HIMBO_MODE: classify" else "answer"
task = "\n".join(lines[2:] if mode == "classify" else lines[1:])
with open(os.environ["FAKE_AGENT_LOG"], "a") as f:
    f.write(mode + "|" + task + "\n")
if mode == "classify":
    print("CLOUD" if ("greeting" in task or "code" in task) else "LOCAL")
else:
    print("local answer: mgarcia logged in from 192.168.1.77")
'''


class LazyMirrorTest(unittest.TestCase):
    def setUp(self):
        self.env = support.Env()
        self.cfg = self.env.cfg()
        t = self.env.tree
        support.write(t / "app.py", "def greet():\n    return 'hello'  # owner mgarcia, 192.168.1.40\n")
        support.write(t / "docs" / "notes-mgarcia.md", "casa-srv is in the hall\n")
        support.write(t / ".env", "DB_PASSWORD=hunter22hunter\n")
        self.env.git_init()
        self.session = Session.create(self.env.config, None, root=t, lazy=True)
        with self.session.vault() as v:
            self.counts = mirror.build_lazy(self.session, self.cfg, t, v)

    def tearDown(self):
        self.session.destroy()
        self.env.close()

    def test_tree_is_listed_but_empty_and_sensitive_files_do_not_exist(self):
        self.assertEqual(self.counts, (2, 1))
        files = sorted(str(p.relative_to(self.session.mirror)) for p in self.session.mirror.rglob("*") if p.is_file())
        self.assertEqual(files, ["app.py", "docs/notes-user1.md"])
        self.assertEqual((self.session.mirror / "app.py").read_text(), "")

    def test_guard_fills_a_file_right_before_it_is_read(self):
        ev = {"tool_name": "Read", "tool_input": {"file_path": str(self.session.mirror / "app.py")},
              "cwd": str(self.session.mirror)}
        self.assertEqual(hooks.guard(self.session, ev)[0], 0)
        body = (self.session.mirror / "app.py").read_text()
        self.assertIn("owner user1, 198.18.0.40", body)
        self.assertEqual((self.session.mirror / "docs/notes-user1.md").read_text(), "")  # untouched
        self.assertEqual(mirror.pseudo_patch(self.session), "")  # filling is not a change

    def test_grep_fills_everything_under_its_path(self):
        ev = {"tool_name": "Grep", "tool_input": {"pattern": "hall"}, "cwd": str(self.session.mirror)}
        self.assertEqual(hooks.guard(self.session, ev)[0], 0)
        self.assertIn("host1 is in the hall", (self.session.mirror / "docs/notes-user1.md").read_text())

    def test_policy_is_rechecked_when_filling(self):
        # the file became sensitive after the session started (e.g. a symlink swapped in)
        real = self.env.tree / "app.py"
        real.unlink()
        os.symlink(self.env.tree / ".env", real)
        with self.session.vault() as v:
            mirror.materialize(self.session, self.cfg, v, ["app.py"])
        body = (self.session.mirror / "app.py").read_text()
        self.assertEqual(body, "[himbo: this file is not available]\n")  # not even pseudonymized


class ChatTest(unittest.TestCase):
    def setUp(self):
        self.fakes = tempfile.TemporaryDirectory(prefix="himbo-fakes-")
        d = Path(self.fakes.name)
        claude = support.fake_exe(d / "claude", FAKE_STREAM_CLAUDE)
        agent = support.fake_exe(d / "agent", FAKE_AGENT)
        self.env = support.Env(local_command=[str(agent)], claude=str(claude))
        os.environ["FAKE_LOG"] = str(self.env.dir / "claude.log")
        os.environ["FAKE_AGENT_LOG"] = str(self.env.dir / "agent.log")
        support.write(self.env.tree / "app.py", "def greet():\n    return 'hello'  # owner mgarcia, 192.168.1.40\n")
        support.write(self.env.tree / ".env", "DB_PASSWORD=hunter22hunter\n")
        self.env.git_init()

    def tearDown(self):
        self.env.close()
        self.fakes.cleanup()

    def chat(self, *lines):
        r = self.env.himbo("chat", input="\n".join(lines) + "\n")
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_messages_are_routed_one_by_one(self):
        out = self.chat(
            "change the greeting for mgarcia",   # classifier says CLOUD
            "check the logs please",             # keyword → local, no classifier call
            "how was the night?",                # classifier says LOCAL
            "/cloud show me the password",       # forced cloud, but sensitive: refused
            "/diff",
            "/apply",
        )
        self.assertIn("1 files visible to Claude, 1 sensitive hidden", out)
        self.assertIn("☁️  cloud · local model: does not need private data", out)
        self.assertIn("Done: greets mgarcia on 192.168.1.40", out)   # restored for you
        self.assertIn("⏺ Read app.py", out)
        self.assertIn("is outside the working directory", out)      # the guard stopped /etc/passwd
        self.assertIn("✎ 1 file(s) changed", out)
        self.assertIn("🏠 local · sensitive keyword(s): logs", out)
        self.assertIn("🏠 local · local model: needs private data", out)
        self.assertIn("local answer: mgarcia", out)                 # local answers stay real
        self.assertIn("refused: sensitive messages never leave", out)
        self.assertIn("+    return 'hello mgarcia'  # owner mgarcia, 192.168.1.40", out)  # /diff with real values
        self.assertIn("applied to", out)
        self.assertEqual((self.env.tree / "app.py").read_text(),
                         "def greet():\n    return 'hello mgarcia'  # owner mgarcia, 192.168.1.40\n")

        sent = [json.loads(x) for x in (self.env.dir / "claude.log").read_text().splitlines()]
        self.assertEqual(len(sent), 1)                                # only the cloud message
        self.assertEqual(sent[0]["msg"], "change the greeting for user1")
        self.assertEqual(sent[0]["tree"], ["app.py"])                  # .env does not exist
        self.assertEqual(sent[0]["app_before"], "")                    # nothing until it is read
        agent_log = (self.env.dir / "agent.log").read_text()
        self.assertIn("classify|change the greeting for mgarcia", agent_log)
        self.assertNotIn("classify|check the logs", agent_log)         # rules decided first

    def test_unapplied_changes_are_saved_on_exit(self):
        out = self.chat("change the greeting", "/exit")
        self.assertIn("unapplied changes saved to", out)
        self.assertEqual((self.env.tree / "app.py").read_text(),
                         "def greet():\n    return 'hello'  # owner mgarcia, 192.168.1.40\n")

    def test_classifier_failure_means_local(self):
        self.env.close()
        self.env = support.Env(local_command=["/nonexistent/agent"], claude="/nonexistent/claude")
        support.write(self.env.tree / "a.txt", "x\n")
        out = self.chat("how was the night?")
        self.assertIn("🏠 local · classifier unavailable", out)


class ClassifyModeTest(unittest.TestCase):
    def test_agent_classify_mode(self):
        import io
        from test_agent import FakeModel
        from himbo.agent import AgentConfig, main
        for reply, want in (("CLOUD", "CLOUD"), ("cloud.", "CLOUD"), ("LOCAL", "LOCAL"), ("maybe?", "LOCAL")):
            m = FakeModel([reply])
            try:
                out = io.StringIO()
                main(AgentConfig(url=m.url, model="m"),
                     stdin=io.StringIO("HIMBO_CALLER: user\nHIMBO_MODE: classify\nrefactor app.py"), stdout=out)
                self.assertEqual(out.getvalue().strip(), want)
                self.assertIn("one word: LOCAL or CLOUD", m.requests[0]["body"]["messages"][0]["content"])
            finally:
                m.close()


if __name__ == "__main__":
    unittest.main()
