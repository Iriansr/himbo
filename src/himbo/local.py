"""The local profile: a command that runs the local agent where the real data lives.

Typically `ssh -T agent@server`, whose authorized_keys entry forces the agent command, so the
key cannot do anything else. The task goes on stdin and the answer comes back on stdout.
"""

from __future__ import annotations

import subprocess

from .config import Config

ESCALATE = "HIMBO_ESCALATE:"
# First line of stdin: who will read the answer. "cloud" means it goes back to Claude
# (pseudonymized), so the agent must answer with conclusions only.
CALLER = "HIMBO_CALLER:"


class LocalError(RuntimeError):
    pass


def run(cfg: Config, task: str, caller: str = "user", mode: str = "answer") -> str:
    if not cfg.local.command:
        raise LocalError("local.command is not configured")
    try:
        r = subprocess.run(cfg.local.command, input=f"{CALLER} {caller}\n" + ("HIMBO_MODE: classify\n" if mode == "classify" else "") + task, capture_output=True, text=True,
                           timeout=cfg.local.timeout)
    except subprocess.TimeoutExpired:
        raise LocalError(f"the local agent did not answer within {cfg.local.timeout:.0f}s") from None
    except FileNotFoundError as e:
        raise LocalError(f"cannot run the local agent: {e}") from None
    if r.returncode != 0:
        tail = (r.stderr or r.stdout).strip().splitlines()[-5:]
        raise LocalError(f"the local agent exited with {r.returncode}: " + " | ".join(tail))
    return r.stdout


def escalations(output: str) -> list[str]:
    """Questions the local agent wants to ask the cloud model (one per marked line)."""
    return [ln.split(ESCALATE, 1)[1].strip() for ln in output.splitlines() if ESCALATE in ln]
