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
    return 0, ""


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


HOOKS = {"guard": guard, "prompt": prompt, "audit": audit}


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
