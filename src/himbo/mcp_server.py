"""MCP server (stdio, JSON-RPC 2.0) exposing one tool to the cloud profile: local_agent.

Claude describes a task with the pseudonyms it sees. The server restores them, runs the
local agent with the real values, and obfuscates the answer with the same session vault
before Claude sees it. If the answer still trips a detector, Claude gets an error, not data.
"""

from __future__ import annotations

import json
import sys

from . import config as config_mod
from . import local
from .hooks import audit_log
from .obfuscate import DetectorUnavailable, obfuscate
from .pseudo import LeakError
from .session import Session

TOOL = {
    "name": "local_agent",
    "description": (
        "Delegate a task to the local agent, which runs on the private server with the real "
        "data and system access (logs, service status, host configuration, user data). "
        "Describe the task with the same placeholders you see (user1, node1.example.invalid, "
        "198.18.0.5, HIMBO_SECRET_1...): they are translated for the local agent. The answer "
        "comes back with placeholders too. Ask for conclusions and summaries, not raw dumps."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {"task": {"type": "string", "description": "What the local agent should do"}},
        "required": ["task"],
    },
}


def call_local_agent(session: Session, cfg, task: str) -> tuple[bool, str]:
    with session.vault() as v:
        real_task = v.restore(task)
    try:
        out = local.run(cfg, real_task, caller="cloud")
    except local.LocalError as e:
        return False, f"local agent error: {e}"
    truncated = len(out) > cfg.local.max_answer_to_cloud
    out = out[: cfg.local.max_answer_to_cloud]
    with session.vault() as v:
        try:
            safe = obfuscate(cfg, v, out)
        except (LeakError, DetectorUnavailable) as e:
            audit_log({"session": session.id, "event": "local_agent_blocked", "reason": str(e)})
            return False, f"the local agent's answer was withheld: {e}. Ask for a shorter summary."
    audit_log({"session": session.id, "event": "local_agent", "task_chars": len(task),
               "answer_chars": len(safe), "truncated": truncated})
    if truncated:
        safe += "\n[truncated by himbo: ask the local agent for a shorter summary]"
    return True, safe


def serve(session_dir: str, stdin=sys.stdin, stdout=sys.stdout) -> int:
    session = Session.open(session_dir)
    info = session.info
    cfg = config_mod.load(info["config"], info["dictionary"])

    def send(obj: dict) -> None:
        stdout.write(json.dumps(obj) + "\n")
        stdout.flush()

    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
            continue
        mid = msg.get("id")
        method = msg.get("method")
        if mid is None:  # notification (initialized, cancelled...)
            continue
        if method == "initialize":
            pv = (msg.get("params") or {}).get("protocolVersion", "2025-06-18")
            send({"jsonrpc": "2.0", "id": mid, "result": {
                "protocolVersion": pv,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "himbo", "version": "0.1.0"},
            }})
        elif method == "tools/list":
            send({"jsonrpc": "2.0", "id": mid, "result": {"tools": [TOOL] if session.local_agent else []}})
        elif method == "tools/call":
            params = msg.get("params") or {}
            if params.get("name") != TOOL["name"] or not session.local_agent:
                send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": "unknown tool"}})
                continue
            task = (params.get("arguments") or {}).get("task", "")
            ok, text = call_local_agent(session, cfg, task)
            send({"jsonrpc": "2.0", "id": mid, "result": {
                "content": [{"type": "text", "text": text}], "isError": not ok}})
        elif method == "ping":
            send({"jsonrpc": "2.0", "id": mid, "result": {}})
        else:
            send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"unknown method {method}"}})
    return 0
