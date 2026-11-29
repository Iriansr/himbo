"""himbo chat: a Claude-Code-like session where every message is routed when you send it.

- Each message is decided on its own: policy rules first (sensitive keywords and paths go
  local), then, for messages the rules do not settle, the local agent's model
  (HIMBO_MODE: classify). The cloud model never decides. If the classifier fails: local.
- Cloud messages go, pseudonymized and leak-checked, to one long-lived `claude` process
  (stream-json) that works on a lazy mirror of your tree: every allowed file is listed under
  a pseudonymized name, sensitive ones do not exist, and contents are filled in when Claude
  reads them.
- Claude's answers are translated back before you see them; its edits become a restored
  patch you can /diff and /apply at any time.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from . import classify, cloud, local, mirror
from . import config as config_mod
from .hooks import audit_log
from .obfuscate import DetectorUnavailable, obfuscate
from .pseudo import LeakError
from .session import Session, _write_private

HELP = """\
  just type        each message goes to Claude or to your local agent, decided per message
  /local <msg>     send this one to the local agent
  /cloud <msg>     send this one to Claude (still refused if it is sensitive)
  /why <msg>       show where a message would go, without sending it
  /diff            the changes Claude made, with your real values
  /apply           apply those changes to your tree
  /help, /exit     this help; end the session (asks about unapplied changes)"""


class ChatError(RuntimeError):
    pass


def _short(p: Path) -> str:
    home = str(Path.home())
    s = str(p)
    return "~" + s[len(home):] if s.startswith(home) else s


class ClaudeStream:
    """One `claude -p --input-format stream-json` process, restarted with --resume if killed."""

    def __init__(self, cfg, session: Session):
        self.cfg, self.session = cfg, session
        self.proc: subprocess.Popen | None = None
        self.session_id: str | None = None
        self.stderr_path = session.root / "claude.stderr"

    def _start(self) -> None:
        cmd = cloud.stream_command(self.cfg, self.session, resume=self.session_id)
        env = {**os.environ, **cloud.PRIVACY_ENV}
        err = open(self.stderr_path, "a")
        self.proc = subprocess.Popen(cmd, cwd=self.session.mirror, env=env, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=err, text=True, bufsize=1)

    def turn(self, text: str):
        if self.proc is None or self.proc.poll() is not None:
            self._start()
        msg = {"type": "user", "message": {"role": "user", "content": text}}
        try:
            self.proc.stdin.write(json.dumps(msg) + "\n")
            self.proc.stdin.flush()
        except BrokenPipeError:
            raise ChatError(self._stderr_tail() or "claude exited") from None
        for line in self.proc.stdout:
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if ev.get("type") == "system" and ev.get("session_id"):
                self.session_id = ev["session_id"]
            yield ev
            if ev.get("type") == "result":
                return
        raise ChatError(self._stderr_tail() or "claude exited during the turn")

    def _stderr_tail(self) -> str:
        try:
            return " | ".join(self.stderr_path.read_text().strip().splitlines()[-3:])
        except OSError:
            return ""

    def interrupt(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()
        self.proc = None  # the next turn resumes the same conversation

    def close(self) -> None:
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.stdin.close()
                self.proc.wait(timeout=10)
            except Exception:
                self.proc.kill()


class Chat:
    def __init__(self, cfg, root: Path, with_local_agent: bool, out=sys.stdout):
        self.cfg, self.root, self.out = cfg, root.resolve(), out
        self.session = Session.create(cfg.path, cfg.dictionary_path,
                                      local_agent=with_local_agent or cfg.cloud.local_agent,
                                      root=self.root, lazy=True)
        with self.session.vault() as v:
            self.visible, self.hidden = mirror.build_lazy(self.session, cfg, self.root, v)
        self.claude = ClaudeStream(cfg, self.session)
        mode = cfg.chat.classifier
        self.classifier = ("local" if cfg.local.command else "rules") if mode == "auto" else mode

    def say(self, text: str = "") -> None:
        self.out.write(text + "\n")
        self.out.flush()

    # -- routing ----------------------------------------------------------------------------
    def route(self, text: str) -> tuple[str, str]:
        d = classify.decide(text, [], self.cfg.policy)
        if d.tier == "sensitive":
            return "local", "; ".join(d.reasons)
        if self.classifier == "rules":
            return "cloud", "no sensitive signal"
        try:
            verdict = local.run(self.cfg, text, mode="classify").strip().upper()
        except local.LocalError as e:
            return "local", f"classifier unavailable ({e}), so local"
        if verdict.startswith("CLOUD"):
            return "cloud", "local model: does not need private data"
        return "local", "local model: needs private data"

    # -- turns ------------------------------------------------------------------------------
    def local_turn(self, text: str) -> None:
        if not self.cfg.local.command:
            self.say("  nothing sent: no local agent configured (local.command)")
            return
        try:
            out = local.run(self.cfg, text, caller="user")
        except local.LocalError as e:
            self.say(f"  local agent error: {e}")
            return
        audit_log({"session": self.session.id, "event": "chat_local", "chars": len(text)})
        self.say(out.rstrip())

    def cloud_turn(self, text: str) -> None:
        try:
            with self.session.vault() as v:
                sent = obfuscate(self.cfg, v, text)
        except (LeakError, DetectorUnavailable) as e:
            self.say(f"  nothing sent: {e}")
            return
        audit_log({"session": self.session.id, "event": "chat_cloud", "chars": len(sent)})
        try:
            for ev in self.claude.turn(sent):
                self.render(ev)
        except KeyboardInterrupt:
            self.claude.interrupt()
            self.say("\n  (interrupted; the conversation continues)")
        except ChatError as e:
            self.say(f"  claude error: {e}")
            self.claude.interrupt()
        self.report_changes()

    def _restore(self, text: str) -> str:
        with self.session.vault(write=False) as v:
            return v.restore(text)

    def _real_path(self, p: str) -> str:
        try:
            rel = str(Path(p).resolve().relative_to(self.session.mirror.resolve()))
        except (ValueError, OSError):
            rel = p
        return self._restore(rel)

    def render(self, ev: dict) -> None:
        t = ev.get("type")
        if t == "assistant":
            for c in ev.get("message", {}).get("content", []):
                if c.get("type") == "text" and c.get("text", "").strip():
                    self.say(self._restore(c["text"]).rstrip())
                elif c.get("type") == "tool_use":
                    args = c.get("input") or {}
                    target = args.get("file_path") or args.get("path") or args.get("pattern") or ""
                    if args.get("file_path") or args.get("path"):
                        target = self._real_path(target)
                    elif target:
                        target = self._restore(str(target))
                    name = c.get("name", "").replace("mcp__himbo__", "")
                    self.say(f"  ⏺ {name} {target}".rstrip())
        elif t == "user":
            for c in ev.get("message", {}).get("content", []):
                if isinstance(c, dict) and c.get("is_error"):
                    msg = c.get("content")
                    msg = msg if isinstance(msg, str) else json.dumps(msg)
                    self.say("  ⎿ " + self._restore(msg).splitlines()[0][:200])
        elif t == "result" and ev.get("is_error"):
            self.say("  claude: " + self._restore(str(ev.get("result") or ev.get("subtype"))))

    # -- changes ----------------------------------------------------------------------------
    def patch(self) -> str:
        with self.session.vault(write=False) as v:
            return v.restore(mirror.pseudo_patch(self.session))

    def report_changes(self) -> None:
        p = self.patch()
        if p.strip():
            n = p.count("\ndiff --git ") + p.startswith("diff --git ")
            self.say(f"  ✎ {n} file(s) changed in the mirror · /diff to review · /apply to apply")

    def diff(self) -> None:
        p = self.patch()
        self.say(p.rstrip() if p.strip() else "  no changes")

    def apply(self) -> bool:
        p = self.patch()
        if not p.strip():
            self.say("  no changes")
            return False
        try:
            mirror.check_patch(self.root, p)
            mirror.apply_patch(self.root, p)
        except mirror.MirrorError as e:
            self.say(f"  {e}")
            return False
        mirror.commit(self.session, "applied")  # later diffs only show newer changes
        audit_log({"session": self.session.id, "event": "chat_apply"})
        self.say(f"  applied to {_short(self.root)}. Review with git diff before committing.")
        return True

    # -- loop -------------------------------------------------------------------------------
    def banner(self) -> None:
        loc = " ".join(self.cfg.local.command[-1:]) if self.cfg.local.command else "none"
        self.say(f"himbo · {_short(self.root)} · {self.visible} files visible to Claude, "
                 f"{self.hidden} sensitive hidden")
        self.say(f"  cloud: {self.cfg.cloud.claude} · local: {loc} · ambiguous messages: {self.classifier}"
                 + (" · local_agent tool on" if self.session.local_agent else ""))
        self.say("  /help for commands, Ctrl-D to leave\n")

    def handle(self, line: str) -> bool:
        """Process one input line. Returns False to end the session."""
        line = line.strip()
        if not line:
            return True
        cmd, _, rest = line.partition(" ")
        if cmd in ("/exit", "/quit"):
            return False
        if cmd == "/help":
            self.say(HELP)
        elif cmd == "/diff":
            self.diff()
        elif cmd == "/apply":
            self.apply()
        elif cmd == "/why":
            r, why = self.route(rest)
            self.say(f"  → {r} ({why})")
        elif cmd == "/local":
            self.say("  🏠 local · forced")
            self.local_turn(rest)
        elif cmd == "/cloud":
            d = classify.decide(rest, [], self.cfg.policy)
            if d.tier == "sensitive":
                self.say("  refused: sensitive messages never leave this machine (" + "; ".join(d.reasons) + ")")
            else:
                self.say("  ☁️  cloud · forced")
                self.cloud_turn(rest)
        elif cmd.startswith("/"):
            self.say(f"  unknown command {cmd}; /help")
        else:
            r, why = self.route(line)
            self.say(f"  {'☁️  cloud' if r == 'cloud' else '🏠 local'} · {why}")
            (self.cloud_turn if r == "cloud" else self.local_turn)(line)
        return True

    def finish(self, interactive: bool) -> None:
        p = self.patch()
        if p.strip():
            pdir = config_mod.state_dir() / "patches"
            pdir.mkdir(exist_ok=True, mode=0o700)
            ppath = pdir / f"{self.session.id}.patch"
            _write_private(ppath, p)
            if interactive and input(f"Apply the unapplied changes to {_short(self.root)}? [y/N] ").strip().lower() in ("y", "yes", "s", "si", "sí"):
                self.apply()
            else:
                self.say(f"  unapplied changes saved to {ppath} (git apply <file>)")
        self.claude.close()
        self.session.destroy()


def run(cfg, root: Path, with_local_agent: bool = False, stdin=sys.stdin) -> int:
    interactive = stdin.isatty()
    if interactive:
        try:
            import readline  # noqa: F401  (line editing and history for input())
        except ImportError:
            pass
    try:
        c = Chat(cfg, root, with_local_agent)
    except (mirror.MirrorError, LeakError, DetectorUnavailable) as e:
        print(f"himbo: {e}", file=sys.stderr)
        return 1
    c.banner()
    try:
        while True:
            try:
                line = input("you › ") if interactive else stdin.readline()
            except KeyboardInterrupt:
                c.say("")
                continue
            if not interactive and line == "":
                break
            if not c.handle(line):
                break
    except EOFError:
        c.say("")
    finally:
        c.finish(interactive)
    return 0
