"""The cloud profile: the user's own `claude` CLI, inside the mirror, locked down.

- `--restricted`: no Bash or other code-running tools, no WebFetch, user/project settings
  ignored, file tools confined to the working directory (the mirror).
- `--settings`: only our hooks (guard, prompt check, audit) and permissions.
- `--strict-mcp-config`: only our MCP server (local_agent), and only if enabled for the task.
- Telemetry and error reporting off: error reports can carry paths and snippets.

himbo never reads, copies or forwards the user's Claude credentials: `claude` does that itself.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from .config import Config
from .session import Session, _write_private

PKG_PARENT = str(Path(__file__).resolve().parent.parent)

SYSTEM_NOTE = """\
Privacy notice from himbo. The files in the working directory are a pseudonymized copy of the
user's real files. Values such as user1, Name1, node1.example.invalid, email1@mail.example.invalid,
addresses in 198.18.0.0/15 or 2001:db8::/32, MACs starting with 02:00:00:00 and HIMBO_SECRET_<n>
are placeholders for real values that are kept on the user's machine. Keep placeholders exactly
as written (same spelling and case) whenever you refer to them or write them into files; they are
translated back automatically. Do not try to guess the real values. Only the files in the working
directory exist for you."""

NOTE_WITH_AGENT = """ For anything that needs the real system (logs, running services, host
configuration), use the local_agent tool and ask it for conclusions rather than raw data."""

NOTE_WITHOUT_AGENT = """ You have no access to the real system: if you need something from it,
say exactly what you need and the user will provide it."""

PRIVACY_ENV = {
    "DISABLE_TELEMETRY": "1",
    "DISABLE_ERROR_REPORTING": "1",
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
}


def self_command(session: Session) -> list[str]:
    # -P: do not put the current directory (the mirror, which Claude can write to) on sys.path.
    return [sys.executable, "-P", "-m", "himbo", "--session", str(session.root)]


def _hook_cmd(session: Session, name: str) -> str:
    cmd = ["env", f"PYTHONPATH={PKG_PARENT}", *self_command(session), "hook", name]
    line = " ".join(shlex.quote(c) for c in cmd)
    # Claude Code treats exit codes other than 2 as non-blocking errors. If Python cannot even
    # start (moved package, broken interpreter), a guard must still block: fail closed.
    return line if name in ("audit", "statusline") else line + " || exit 2"


def write_settings(session: Session) -> tuple[Path, Path]:
    settings = {
        "permissions": {
            "allow": ["mcp__himbo__local_agent"] if session.local_agent else [],
            "deny": ["Bash", "WebFetch", "WebSearch", "Agent", "Task"],
        },
        "hooks": {
            "PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": _hook_cmd(session, "guard")}]}],
            "PostToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": _hook_cmd(session, "audit")}]}],
            "UserPromptSubmit": [{"hooks": [{"type": "command", "command": _hook_cmd(session, "prompt")}]}],
        },
    }
    servers = {}
    if session.local_agent:
        servers["himbo"] = {
            "type": "stdio",
            "command": sys.executable,
            "args": [*self_command(session)[1:], "mcp"],
            "env": {"PYTHONPATH": PKG_PARENT},
        }
    mcp = {"mcpServers": servers}
    sp = session.root / "settings.json"
    mp = session.root / "mcp.json"
    _write_private(sp, json.dumps(settings, indent=1))
    _write_private(mp, json.dumps(mcp, indent=1))
    return sp, mp


NOTE_LAZY = """ The tree in the working directory is complete as far as you are concerned: files
may look empty until you read them, which is normal. Some files are deliberately not there."""


def _base(cfg: Config, session: Session) -> list[str]:
    sp, mp = write_settings(session)
    note = SYSTEM_NOTE + (NOTE_WITH_AGENT if session.local_agent else NOTE_WITHOUT_AGENT)
    if session.lazy:
        note += NOTE_LAZY
    return [
        cfg.cloud.claude, "--restricted",
        "--strict-mcp-config", "--mcp-config", str(mp),
        "--settings", str(sp),
        "--tools", cfg.cloud.tools,
        "--permission-mode", "acceptEdits",
        "--append-system-prompt", note,
        *cfg.cloud.extra_args,
    ]


def stream_command(cfg: Config, session: Session, resume: str | None = None) -> list[str]:
    """One long-lived claude process for the chat: JSON messages in, JSON events out."""
    cmd = _base(cfg, session) + ["-p", "--input-format", "stream-json",
                                 "--output-format", "stream-json", "--verbose"]
    return cmd + (["--resume", resume] if resume else [])


def command(cfg: Config, session: Session, prompt: str, interactive: bool) -> list[str]:
    cmd = _base(cfg, session)
    if interactive:
        return cmd + ([prompt] if prompt else [])
    return cmd + ["-p", prompt, "--output-format", "text"]


def run(cfg: Config, session: Session, prompt: str, interactive: bool = False) -> tuple[int, str]:
    cmd = command(cfg, session, prompt, interactive)
    env = {**os.environ, **PRIVACY_ENV}
    if not shutil.which(cmd[0]):
        raise FileNotFoundError(f"claude CLI not found: {cmd[0]} (set cloud.claude)")
    if interactive:
        return subprocess.run(cmd, cwd=session.mirror, env=env).returncode, ""
    r = subprocess.run(cmd, cwd=session.mirror, env=env, stdin=subprocess.DEVNULL,
                       capture_output=True, text=True)
    if r.returncode != 0 and r.stderr:
        sys.stderr.write(r.stderr)
    return r.returncode, r.stdout
