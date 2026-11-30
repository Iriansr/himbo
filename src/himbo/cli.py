"""himbo: route agent tasks between your Claude subscription and a local model, by policy.

  himbo                          the real Claude Code, in the mirror, behind the himbo proxy
  himbo chat                     a simpler chat; every message is routed when you send it
  himbo run "task" -f FILE...    route, obfuscate, run, and bring back a patch to review
  himbo classify "task" -f ...   show where a task would go and why
  himbo scan [FILE...]           list what would be pseudonymized (--fail for pre-commit)
  himbo pseudo [FILE]            print a pseudonymized version (demo / debugging)
  himbo agent [--dry-run]        the lite local agent, on the server (task on stdin)
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

from . import classify, cloud, local, mirror
from .agent import main as agent_main
from . import config as config_mod
from .detect import label
from .hooks import audit_log
from .obfuscate import DetectorUnavailable, obfuscate
from .pseudo import LeakError, Vault
from .session import Session, _write_private

EXIT_POLICY = 3


def _err(msg: str) -> None:
    print(f"himbo: {msg}", file=sys.stderr)


def _confirm(question: str, assume_yes: bool) -> bool:
    if assume_yes:
        return True
    if not sys.stdin.isatty():
        _err(f"{question} needs confirmation; rerun with -y in non-interactive use")
        return False
    return input(f"{question} [y/N] ").strip().lower() in ("y", "yes", "s", "si", "sí")


def _root(arg: str | None) -> Path:
    if arg:
        return Path(arg).expanduser().resolve()
    r = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    return Path(r.stdout.strip()).resolve() if r.returncode == 0 else Path.cwd().resolve()


# -- commands ------------------------------------------------------------------------------

def cmd_code(cfg, a) -> int:
    from .code import run as code_run
    return code_run(cfg, _root(a.root), with_local_agent=a.with_local_agent, args=a.claude_args)


def cmd_chat(cfg, a) -> int:
    from .chat import run as chat_run
    return chat_run(cfg, _root(a.root), with_local_agent=a.with_local_agent)


def cmd_classify(cfg, a) -> int:
    root = _root(a.root)
    files, skipped = mirror.expand(root, a.files)
    d = classify.decide(a.task, files, cfg.policy)
    print(f"route: {d.route}\ntier:  {d.tier}")
    for r in d.reasons:
        print(f"  - {r}")
    for s in skipped:
        print(f"  - skipped {s}")
    return 0


def cmd_scan(cfg, a) -> int:
    if a.dictionary_only:
        d = cfg.detectors
        d.detect_ip = d.detect_mac = d.detect_email = d.detect_secrets = d.detect_entropy = False
        d.host_suffixes = []
        d.__post_init__()
    sources = [(p, Path(p).read_text(errors="replace")) for p in a.paths] or [("<stdin>", sys.stdin.read())]
    total = 0
    for name, text in sources:
        for s in Vault().residual(text, cfg.detectors):
            total += 1
            line = text.count("\n", 0, s.start) + 1
            shown = s.value if a.show else f"{len(s.value)} chars"
            print(f"{name}:{line}: {label(s.kind)}: {shown}")
    if a.fail and total:
        _err(f"{total} identifying value(s) found")
        return 1
    return 0


def cmd_pseudo(cfg, a) -> int:
    text = Path(a.path).read_text() if a.path else sys.stdin.read()
    try:
        sys.stdout.write(obfuscate(cfg, Vault(), text))
    except (LeakError, DetectorUnavailable) as e:
        _err(str(e))
        return 1
    return 0


def _run_local(cfg, a, task: str) -> int:
    try:
        out = local.run(cfg, task)
    except local.LocalError as e:
        _err(str(e))
        return 1
    sys.stdout.write(out)
    audit_log({"event": "local_run", "task_chars": len(task)})
    for q in local.escalations(out):
        if _escalate(cfg, a, q) != 0:
            return 1
    return 0


def _escalate(cfg, a, question: str) -> int:
    """The local agent asks the cloud model something. Obfuscate, show, confirm, send."""
    session = Session.create(cfg.path, cfg.dictionary_path)
    try:
        with session.vault() as v:
            q = obfuscate(cfg, v, question)
        print("\n--- the local agent wants to ask Claude (exactly what would be sent) ---")
        print(q)
        print("---")
        if not _confirm("Send this to Claude?", a.yes):
            return 0
        audit_log({"session": session.id, "event": "escalation", "chars": len(q)})
        try:
            code, out = cloud.run(cfg, session, q)
        except FileNotFoundError as e:
            _err(f"not sent: {e}")
            return 1
        with session.vault(write=False) as v:
            print(v.restore(out))
        return code
    except (LeakError, DetectorUnavailable) as e:
        _err(f"not sent: {e}")
        return 1
    finally:
        session.destroy()


def cmd_run(cfg, a) -> int:
    root = _root(a.root)
    try:
        files, skipped = mirror.expand(root, a.files)
    except mirror.MirrorError as e:
        _err(str(e))
        return 1
    d = classify.decide(a.task, files, cfg.policy)
    route = "local" if a.local else "cloud" if a.cloud else d.route
    if route == "cloud" and d.tier == "sensitive":
        _err("refused: this task is sensitive and sensitive data never leaves this machine")
        for r in d.reasons:
            print(f"  - {r}", file=sys.stderr)
        return EXIT_POLICY
    print(f"himbo: route={route} tier={d.tier}", file=sys.stderr)
    for r in d.reasons:
        print(f"  - {r}", file=sys.stderr)
    if route == "local":
        if a.dry_run:
            print("himbo: dry run, the local agent was not called", file=sys.stderr)
            return 0
        return _run_local(cfg, a, a.task)

    session = Session.create(cfg.path, cfg.dictionary_path,
                             local_agent=cfg.cloud.local_agent or a.with_local_agent)
    try:
        try:
            with session.vault() as v:
                m = mirror.build(session, cfg, root, files, v)
                task = obfuscate(cfg, v, a.task)
                n_pseudo = len(v.reverse)
        except (LeakError, DetectorUnavailable, mirror.MirrorError) as e:
            _err(f"nothing was sent: {e}")
            return 1
        for s in skipped + m.skipped:
            print(f"  - skipped {s}", file=sys.stderr)
        print(f"\n{len(m.entries)} file(s), {m.bytes_out} bytes, {n_pseudo} pseudonym(s). Task as sent:\n"
              f"  {task}\n", file=sys.stderr)
        if a.dry_run:
            print(f"mirror kept at {session.mirror}", file=sys.stderr)
            a.keep = True
            return 0
        if cfg.policy.confirm_cloud and not _confirm("Send to Claude?", a.yes):
            return 0
        audit_log({"session": session.id, "event": "cloud_run", "root": str(root),
                   "files": [r for r, _ in m.entries], "bytes": m.bytes_out,
                   "pseudonyms": n_pseudo, "task_chars": len(task), "interactive": a.interactive,
                   "local_agent": session.local_agent})
        try:
            code, out = cloud.run(cfg, session, task, interactive=a.interactive)
        except FileNotFoundError as e:
            _err(f"nothing was sent: {e}")
            return 1
        with session.vault(write=False) as v:
            if out:
                print(v.restore(out))
            patch = v.restore(mirror.pseudo_patch(session))
        if patch.strip():
            return _handle_patch(a, root, session, patch) or code
        return code
    except mirror.MirrorError as e:
        _err(str(e))
        return 1
    finally:
        if a.keep:
            print(f"himbo: session kept at {session.root}", file=sys.stderr)
        else:
            session.destroy()


def _handle_patch(a, root: Path, session: Session, patch: str) -> int:
    pdir = config_mod.state_dir() / "patches"
    pdir.mkdir(exist_ok=True, mode=0o700)
    ppath = pdir / f"{session.id}.patch"
    _write_private(ppath, patch)
    try:
        stat = mirror.check_patch(root, patch)
    except mirror.MirrorError as e:
        _err(f"{e}\n  patch saved at {ppath}")
        return 1
    print(f"\nProposed changes (patch at {ppath}):\n{stat}", file=sys.stderr)
    if a.apply is False:
        return 0
    if a.apply or _confirm("Apply to " + str(root) + "?", False):
        mirror.apply_patch(root, patch)
        print("himbo: applied. Review with git diff before committing.", file=sys.stderr)
    return 0


# -- entry point ---------------------------------------------------------------------------

def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="himbo", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--config", help="config file (default $HIMBO_CONFIG or ~/.config/himbo/config.toml)")
    p.add_argument("--dictionary", help="private dictionary file (overrides the config)")
    p.add_argument("--session", help=argparse.SUPPRESS)
    sub = p.add_subparsers(dest="cmd", required=False, metavar="{code,chat,run,classify,scan,pseudo,agent}")

    co = sub.add_parser("code", help="the real Claude Code in the mirror, behind the himbo proxy (default)")
    co.add_argument("--root", help="tree Claude may see (default: git top level or cwd)")
    co.add_argument("--with-local-agent", action="store_true", help="let Claude ask the local agent too")
    co.add_argument("claude_args", nargs="*", help="extra arguments for claude (after --)")
    co.set_defaults(func=cmd_code)

    ch = sub.add_parser("chat", help="interactive session, routed per message (default with no command)")
    ch.add_argument("--root", help="tree Claude may see (default: git top level or cwd)")
    ch.add_argument("--with-local-agent", action="store_true", help="let Claude ask the local agent too")
    ch.set_defaults(func=cmd_chat)

    r = sub.add_parser("run", help="route and run a task")
    r.add_argument("task")
    r.add_argument("-f", "--files", nargs="+", default=[], help="files or directories the task needs")
    r.add_argument("--root", help="tree the files belong to (default: git top level or cwd)")
    g = r.add_mutually_exclusive_group()
    g.add_argument("--cloud", action="store_true", help="force the cloud profile (refused if sensitive)")
    g.add_argument("--local", action="store_true", help="force the local profile")
    r.add_argument("-i", "--interactive", action="store_true", help="interactive claude session in the mirror")
    r.add_argument("--with-local-agent", action="store_true",
                   help="let Claude ask the local agent (answers derived from real data come back pseudonymized)")
    r.add_argument("-y", "--yes", action="store_true", help="do not ask before sending to the cloud")
    ap = r.add_mutually_exclusive_group()
    ap.add_argument("--apply", action="store_true", default=None, help="apply the resulting patch")
    ap.add_argument("--no-apply", dest="apply", action="store_false", help="only save the patch")
    r.add_argument("--dry-run", action="store_true", help="build the mirror and stop (implies --keep)")
    r.add_argument("--keep", action="store_true", help="keep the session directory (contains the mapping!)")
    r.set_defaults(func=cmd_run)

    c = sub.add_parser("classify", help="show the routing decision")
    c.add_argument("task")
    c.add_argument("-f", "--files", nargs="+", default=[])
    c.add_argument("--root")
    c.set_defaults(func=cmd_classify)

    s = sub.add_parser("scan", help="list identifying values in files or stdin")
    s.add_argument("paths", nargs="*")
    s.add_argument("--fail", action="store_true", help="exit 1 if anything is found")
    s.add_argument("--show", action="store_true", help="print the values (local terminal only)")
    s.add_argument("--dictionary-only", action="store_true", help="only your dictionary terms (for pre-commit)")
    s.set_defaults(func=cmd_scan)

    ps = sub.add_parser("pseudo", help="print a pseudonymized version of a file or stdin")
    ps.add_argument("path", nargs="?")
    ps.set_defaults(func=cmd_pseudo)

    ag = sub.add_parser("agent", help="lite local agent (runs on the server, task on stdin)")
    ag.add_argument("--list", action="store_true", help="list the checks it can run")
    ag.add_argument("--dry-run", action="store_true", help="run the checks and print them, without the model")
    ag.set_defaults(func=lambda cfg, a: agent_main(cfg.agent, list_only=a.list, dry_run=a.dry_run))

    h = sub.add_parser("hook")
    h.add_argument("name", choices=["guard", "prompt", "audit", "statusline"])
    sub.add_parser("mcp")
    return p


def main(argv: list[str] | None = None) -> int:
    a = parser().parse_args(argv)
    if a.cmd is None:  # plain `himbo`: Claude Code behind the proxy
        a.cmd, a.func, a.root, a.with_local_agent, a.claude_args = "code", cmd_code, None, False, []
    if a.cmd in ("hook", "mcp"):
        if not a.session:
            _err("--session is required")
            return 2
        if a.cmd == "hook":
            from .hooks import main as hook_main
            return hook_main(a.name, a.session)
        from .mcp_server import serve
        return serve(a.session)
    try:
        cfg = config_mod.load(a.config, a.dictionary)
    except (config_mod.ConfigError, OSError) as e:
        _err(str(e))
        return 1
    return a.func(cfg, a)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
