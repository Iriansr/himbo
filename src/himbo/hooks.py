"""Claude Code hooks for the cloud profile. They are the second layer: the first one is that
the session only contains the obfuscated mirror and `claude --restricted` confines file tools
to it. Exit code 2 blocks the action; stderr goes to Claude (PreToolUse) or to the user
(UserPromptSubmit).
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from . import config as config_mod
from .detect import label
from .obfuscate import DetectorUnavailable, llm_terms
from .session import Session

# Built-in tools the cloud profile may use. Anything else (Bash, WebFetch, Agent, unknown
# future tools...) is denied: failing closed is the point.
SAFE_TOOLS = {
    "Read", "Write", "Edit", "MultiEdit", "NotebookEdit", "Glob", "Grep", "LS",
    "TodoWrite", "TaskCreate", "TaskUpdate", "TaskList", "TaskGet", "AskUserQuestion",
    "EnterPlanMode", "ExitPlanMode",
}
BASH_TOOLS = {"Bash", "BashOutput", "KillShell", "KillBash"}
MCP_PREFIX = "mcp__himbo__"
PATH_KEYS = ("file_path", "path", "notebook_path")


def _within(path: str, cwd: str, mirror: Path) -> bool:
    p = Path(path).expanduser()
    if not p.is_absolute():
        p = Path(cwd) / p
    real = Path(os.path.realpath(p))
    m = Path(os.path.realpath(mirror))
    return real == m or m in real.parents


def guard(session: Session, event: dict) -> tuple[int, str]:
    tool = event.get("tool_name", "")
    args = event.get("tool_input", {}) or {}
    cwd = event.get("cwd") or str(session.mirror)
    hint = " Ask the local_agent tool for anything on the real system." if session.local_agent else \
        " Ask the user for anything else you need."
    if tool.startswith(MCP_PREFIX):
        if session.local_agent:
            return 0, ""
        return 2, "himbo: local_agent is not enabled for this task." + hint
    if tool in BASH_TOOLS and session.bash:
        # Claude Code's sandbox confines it (mirror only, no network, no escape hatch); the
        # files it may read must exist with their pseudonymized content first.
        if session.lazy:
            _fill_all(session)
        return 0, ""
    if tool not in SAFE_TOOLS:
        return 2, f"himbo: tool {tool!r} is not allowed in the cloud profile. Work only with the files in the current directory." + hint
    for key in PATH_KEYS:
        v = args.get(key)
        if isinstance(v, str) and v and not _within(v, cwd, session.mirror):
            return 2, f"himbo: {v} is outside the working directory. Only the files here are available." + hint
    for key in ("pattern", "glob"):
        v = args.get(key)
        if tool in ("Glob", "Grep") and isinstance(v, str) and (v.startswith(("/", "~")) or ".." in v.split("/")):
            return 2, f"himbo: the {key} {v!r} points outside the working directory."
    if session.lazy:
        _fill_stubs(session, tool, args, cwd)
    return 0, ""


_READS = {"Read", "Edit", "MultiEdit", "NotebookEdit"}


def _fill_all(session: Session) -> None:
    from . import mirror
    index = session.read_lazy()
    todo = [p for p, e in index.items() if not e["done"]]
    if not todo:
        return
    info = session.info
    cfg = config_mod.load(info["config"], info["dictionary"])
    with session.vault() as v:
        filled = mirror.materialize(session, cfg, v, todo)
    audit_log({"session": session.id, "event": "materialize", "files": len(filled), "tool": "Bash"})


def _fill_stubs(session: Session, tool: str, args: dict, cwd: str) -> None:
    """Lazy mirror: give Claude the pseudonymized content right before it reads or searches."""
    from . import mirror  # local import: hooks must start fast

    targets: list[Path] = []
    if tool in _READS:
        v = args.get("file_path") or args.get("notebook_path")
        if isinstance(v, str) and v:
            targets.append(Path(v) if Path(v).is_absolute() else Path(cwd) / v)
    elif tool == "Grep":
        v = args.get("path")
        targets.append((Path(v) if Path(v).is_absolute() else Path(cwd) / v) if isinstance(v, str) and v
                       else session.mirror)
    if not targets:
        return
    info = session.info
    cfg = config_mod.load(info["config"], info["dictionary"])
    with session.vault() as v:
        prels = [p for t in targets for p in mirror.lazy_under(session, t)]
        filled = mirror.materialize(session, cfg, v, prels)
    if filled:
        audit_log({"session": session.id, "event": "materialize", "files": len(filled), "tool": tool})


def prompt(session: Session, event: dict) -> tuple[int, str]:
    text = event.get("prompt", "") or ""
    info = session.info
    cfg = config_mod.load(info["config"], info["dictionary"])
    with session.vault() as v:
        try:
            llm_terms(cfg, v, text)
        except DetectorUnavailable as e:
            return 2, f"himbo: {e}"
        found = v.residual(text, cfg.detectors)
        if not found:
            return 0, ""
        suggestion = v.pseudonymize(text, cfg.detectors, check=False)
    kinds = ", ".join(sorted({label(s.kind) for s in found}))
    return 2, (
        f"himbo: blocked, the prompt contains {len(found)} identifying value(s) ({kinds}).\n"
        f"Send this instead (same meaning, with this session's pseudonyms):\n\n{suggestion}"
    )


def audit_log(record: dict) -> None:
    path = config_mod.state_dir() / "audit.jsonl"
    record = {"ts": round(time.time(), 3), **record}
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def audit(session: Session, event: dict) -> tuple[int, str]:
    args = event.get("tool_input", {}) or {}
    rec = {"session": session.id, "event": "tool", "tool": event.get("tool_name")}
    for key in PATH_KEYS + ("pattern",):
        if isinstance(args.get(key), str):
            rec[key] = args[key]  # mirror paths: already pseudonymized
    audit_log(rec)
    return 0, ""


def statusline(session: Session, event: dict) -> tuple[int, str]:
    try:
        s = json.loads((session.root / "proxy.json").read_text())
    except (OSError, json.JSONDecodeError):
        s = {}
    route = s.get("route", "-")
    parts = ["himbo", f"{route}: {s['why']}" if s.get("why") else route]
    kb = s.get("sent_bytes", 0) / 1024
    parts.append(f"{kb:.0f} KB sent" if kb >= 1 else "nothing sent")
    parts.append(f"{s.get('pseudonyms', 0)} pseudonyms")
    if s.get("changed"):
        parts.append(f"{s['changed']} file(s) changed")
    if s.get("blocked"):
        parts.append(f"{s['blocked']} blocked")
    sys.stdout.write(" | ".join(parts) + "\n")
    return 0, ""


HOOKS = {"guard": guard, "prompt": prompt, "audit": audit, "statusline": statusline}


def main(name: str, session_dir: str) -> int:
    session = Session.open(session_dir)
    try:
        event = json.load(sys.stdin)
    except json.JSONDecodeError:
        print("himbo: hook received invalid JSON", file=sys.stderr)
        return 2
    try:
        code, msg = HOOKS[name](session, event)
    except Exception as e:  # a crashing guard must block, never allow
        code, msg = 2, f"himbo: hook {name} failed: {e}"
    if msg:
        print(msg, file=sys.stderr)
    return code
