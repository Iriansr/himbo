"""Lite local agent: fixed read-only checks, summarized by a (small) local model.

This is what runs on the machine that holds the real data, as the forced SSH command:

    command="himbo agent",restrict ssh-ed25519 AAAA... you@laptop

It never runs a command the model wrote. The model can only *choose* checks by name from a
catalog of argument lists (no shell), so instructions hidden in a log line cannot make it
execute anything. It needs a few thousand tokens of context, so a 3B model on a 2 GB GPU is
enough; for a full Claude Code agent see contrib/himbo-agent.

stdin: "HIMBO_CALLER: user|cloud", then the task. stdout: the answer.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from .detect import strip_accents

CALLER = "HIMBO_CALLER:"
MODE = "HIMBO_MODE:"  # optional second header line: "classify"


@dataclass
class Check:
    command: list[str]
    description: str
    keywords: list[str] = field(default_factory=list)


DEFAULT_CHECKS: dict[str, Check] = {
    "gpu": Check(
        ["nvidia-smi", "--query-gpu=name,memory.used,memory.total,utilization.gpu,temperature.gpu,"
         "power.draw,power.limit,power.default_limit,power.min_limit,power.max_limit", "--format=csv"],
        "GPU model, memory, use, temperature, power draw and power limits (current, default, min, max)",
        ["gpu", "gpus", "nvidia", "vram", "cuda", "grafica", "tarjeta", "temperatura", "temperature"]),
    "gpu_processes": Check(
        ["nvidia-smi", "--query-compute-apps=pid,process_name,used_memory", "--format=csv"],
        "Processes using the GPU (an unknown one may be a miner)",
        ["minero", "miner", "mining", "proceso", "process", "gpu"]),
    "failed_services": Check(
        ["systemctl", "--failed", "--no-legend", "--no-pager"],
        "systemd units that failed",
        ["servicio", "servicios", "service", "services", "failed", "fallo", "falla", "caido", "down", "systemd"]),
    "running_services": Check(
        ["systemctl", "list-units", "--type=service", "--state=running", "--no-legend", "--no-pager"],
        "Services that are running",
        ["servicio", "servicios", "service", "services", "running", "corriendo", "activos"]),
    "disk": Check(
        ["df", "-h", "-x", "tmpfs", "-x", "devtmpfs", "-x", "overlay", "-x", "squashfs"],
        "Disk usage per filesystem",
        ["disco", "disk", "espacio", "space", "lleno", "full", "almacenamiento", "storage"]),
    "memory": Check(
        ["free", "-h"], "RAM and swap use",
        ["memoria", "memory", "ram", "swap", "oom"]),
    "load": Check(
        ["uptime"], "Uptime and load average",
        ["carga", "load", "uptime", "lento", "slow", "cpu", "reinicio", "reboot", "encendido"]),
    "listening_ports": Check(
        ["ss", "-tlnH"], "TCP ports listening on this machine",
        ["puerto", "puertos", "port", "ports", "escucha", "listening", "expuesto", "exposed", "abierto", "open"]),
    "ssh_log": Check(
        ["journalctl", "-u", "ssh", "--since", "today", "--no-pager", "-n", "150", "-o", "short-iso"],
        "Today's SSH server log (logins, failures)",
        ["ssh", "sshd", "login", "logins", "acceso", "accesos", "entrar", "intento", "intentos", "ataque", "attack"]),
    "errors_today": Check(
        ["journalctl", "-p", "err", "--since", "today", "--no-pager", "-n", "120", "-o", "short-iso"],
        "Errors logged today by any service",
        ["error", "errores", "errors", "log", "logs", "journal", "problema", "problemas", "falla", "fallo"]),
    "tailscale": Check(
        ["tailscale", "status", "--peers=false"], "Tailscale state of this machine",
        ["tailscale", "vpn", "tailnet", "red", "network"]),
}

DEFAULT_SELECTION = ["failed_services", "errors_today", "disk", "memory", "load"]

# What the claude engine may run. Read-only on purpose; the OS fences (no sudo, loopback-only
# egress) bound the rest. Claude Code checks every part of a compound command against these.
DEFAULT_CLAUDE_ALLOW = [
    "Read", "Glob", "Grep",
    "Bash(journalctl *)", "Bash(systemctl status *)", "Bash(systemctl --failed *)",
    "Bash(systemctl list-units *)", "Bash(nvidia-smi *)", "Bash(df *)", "Bash(free *)",
    "Bash(uptime)", "Bash(ss -tlnH)", "Bash(ss -tlnp)", "Bash(tailscale status *)",
    # No cat/head/grep: files are read with Read/Grep/Glob, whose path deny rules hold.
]
# The agent's own key and config are readable by its uid (it needs them): keep them out of reach
# of the model. Answers for the cloud also pass the secret detector on your machine.
DEFAULT_CLAUDE_DENY = [
    # In Claude Code rules "/x" is relative to the project; "//x" is an absolute path.
    "Read(//etc/himbo/**)", "Grep(//etc/himbo/**)", "Glob(//etc/himbo/**)",
    "Bash(cat /etc/himbo*)", "Bash(head /etc/himbo*)", "Bash(tail /etc/himbo*)",
    "Bash(grep * /etc/himbo*)", "Read(~/.claude/**)", "Read(~/.claude.json)",
]


@dataclass
class AgentConfig:
    url: str = "http://127.0.0.1:8080/api/chat/completions"  # OpenWebUI's OpenAI-compatible API
    model: str = ""
    api_key_env: str = "HIMBO_AGENT_KEY"
    key_file: str = ""  # alternative to the env var (a forced SSH command has no env)
    timeout: float = 300.0
    max_context_chars: int = 6000
    max_chars_per_check: int = 2500
    check_timeout: float = 20.0
    checks: dict[str, Check] = field(default_factory=lambda: dict(DEFAULT_CHECKS))
    # "lite": fixed checks + small model (above). "claude": Claude Code against a local model
    # (llama-server speaks the Anthropic Messages API), with read-only tools.
    engine: str = "lite"
    claude_bin: str = "claude"
    claude_base_url: str = "http://127.0.0.1:8091"
    claude_model: str = ""
    claude_key_file: str = ""
    claude_max_turns: int = 20
    claude_timeout: float = 1200.0
    claude_workdir: str = ""
    claude_allow: list[str] = field(default_factory=lambda: list(DEFAULT_CLAUDE_ALLOW))
    claude_deny: list[str] = field(default_factory=lambda: list(DEFAULT_CLAUDE_DENY))

    def api_key(self) -> str:
        if self.api_key_env and os.environ.get(self.api_key_env):
            return os.environ[self.api_key_env].strip()
        if self.key_file:
            p = Path(self.key_file).expanduser()
            if p.exists():
                return p.read_text().strip()
        return ""


def from_dict(d: dict) -> AgentConfig:
    d = dict(d)
    checks = dict(DEFAULT_CHECKS)
    for name, c in (d.pop("checks", {}) or {}).items():
        if c is False or c == {}:  # [agent.checks] gpu = false  -> remove
            checks.pop(name, None)
            continue
        if not isinstance(c.get("command"), list) or not all(isinstance(x, str) for x in c["command"]):
            raise ValueError(f"agent.checks.{name}.command must be a list of strings (no shell)")
        checks[name] = Check(c["command"], c.get("description", name), list(c.get("keywords", [])))
    if d.get("engine", "lite") not in ("lite", "claude"):
        raise ValueError("agent.engine must be 'lite' or 'claude'")
    known = set(AgentConfig.__dataclass_fields__) - {"checks"}
    unknown = set(d) - known
    if unknown:
        raise ValueError(f"[agent]: unknown key(s) {', '.join(sorted(unknown))}")
    return AgentConfig(checks=checks, **d)


# -- selection ------------------------------------------------------------------------------

def select_by_keywords(task: str, checks: dict[str, Check]) -> list[str]:
    norm = strip_accents(task).lower()
    out = []
    for name, c in checks.items():
        for kw in c.keywords:
            if re.search(rf"(?<![\w]){re.escape(strip_accents(kw).lower())}(?![\w])", norm):
                out.append(name)
                break
    return out


def chat(cfg: AgentConfig, messages: list[dict], max_tokens: int = 700) -> str:
    body = json.dumps({"model": cfg.model, "messages": messages, "temperature": 0.2,
                       "max_tokens": max_tokens, "stream": False}).encode()
    req = urllib.request.Request(cfg.url, data=body, headers={"Content-Type": "application/json"})
    key = cfg.api_key()
    if key:
        req.add_header("Authorization", "Bearer " + key)
    with urllib.request.urlopen(req, timeout=cfg.timeout) as r:  # noqa: S310 (configured URL)
        data = json.load(r)
    return (data["choices"][0]["message"]["content"] or "").strip()


def select_with_model(cfg: AgentConfig, task: str) -> list[str]:
    catalog = "\n".join(f"- {n}: {c.description}" for n, c in cfg.checks.items())
    try:
        answer = chat(cfg, [
            {"role": "system", "content": "Pick the checks needed for the task. Answer only a JSON array of check names."},
            {"role": "user", "content": f"Checks:\n{catalog}\n\nTask: {task}"},
        ], max_tokens=80)
    except Exception:
        return []
    m = re.search(r"\[.*?\]", answer, re.S)
    try:
        names = json.loads(m.group(0)) if m else []
    except json.JSONDecodeError:
        return []
    return [n for n in names if isinstance(n, str) and n in cfg.checks]  # never anything else


def select(cfg: AgentConfig, task: str) -> tuple[list[str], str]:
    names = select_by_keywords(task, cfg.checks)
    if names:
        return names, "keywords"
    names = select_with_model(cfg, task) if cfg.model else []
    if names:
        return names, "model"
    return [n for n in DEFAULT_SELECTION if n in cfg.checks], "default"


# -- running checks -------------------------------------------------------------------------

def run_check(cfg: AgentConfig, name: str) -> str:
    c = cfg.checks[name]
    try:
        r = subprocess.run(c.command, capture_output=True, text=True, timeout=cfg.check_timeout,
                           stdin=subprocess.DEVNULL)
        out = (r.stdout or "") + (f"\n[stderr] {r.stderr.strip()}" if r.stderr.strip() else "")
        if r.returncode != 0:
            out += f"\n[exit {r.returncode}]"
    except FileNotFoundError:
        out = f"[not available: {c.command[0]} is not installed]"
    except subprocess.TimeoutExpired:
        out = f"[timed out after {cfg.check_timeout:.0f}s]"
    out = out.strip() or "[no output]"
    if len(out) > cfg.max_chars_per_check:  # keep the end: the most recent log lines matter most
        out = "[...]\n" + out[-cfg.max_chars_per_check:]
    return out


def gather(cfg: AgentConfig, names: list[str]) -> list[tuple[str, str]]:
    results, used = [], 0
    for n in names:
        out = run_check(cfg, n)
        room = cfg.max_context_chars - used
        if room <= 200:
            results.append((n, "[skipped: context budget used up]"))
            continue
        if len(out) > room:
            out = "[...]\n" + out[-room:]
        used += len(out)
        results.append((n, out))
    return results


# -- answering ------------------------------------------------------------------------------

RULES = (
    "You are the local agent on this server. You get a task and the output of read-only checks "
    "run on this machine just now. Answer the task using only that output; if it is not enough, "
    "say what is missing. Be brief and concrete. You cannot run anything else and you never "
    "change the system."
)
RULES_CLOUD = (
    " Your answer will be sent to a cloud model. Give conclusions only, without copying raw log "
    "lines. Do not mention who or where: no user names, IP addresses, host names, emails, keys or "
    "tokens (write 'a user', 'an address', 'a host' instead). Technical facts are fine and needed: "
    "hardware and software names, versions, numbers, units, states and service names."
)


def answer(cfg: AgentConfig, task: str, caller: str, results: list[tuple[str, str]]) -> str:
    blocks = "\n\n".join(f"### {n}: {cfg.checks[n].description}\n{out}" for n, out in results)
    system = RULES + (RULES_CLOUD if caller == "cloud" else "")
    return chat(cfg, [
        {"role": "system", "content": system},
        {"role": "user", "content": f"Task: {task}\n\nCheck output:\n\n{blocks}"},
    ])


CLAUDE_RULES = (
    "You are the local agent of himbo on this server: Claude Code running on a local model, with "
    "real, private data. Read only: never change files, services, users or the firewall; you "
    "cannot use sudo. To propose a change, write a unified diff in a ```diff block for a person "
    "to review. Be concise and concrete."
)


def run_claude(cfg: AgentConfig, task: str, caller: str) -> str:
    """Claude Code with a local model. Nothing goes to Anthropic: the base URL is local, the
    non-essential traffic is off, and the user's firewall only allows loopback."""
    key = ""
    if cfg.claude_key_file and Path(cfg.claude_key_file).expanduser().exists():
        key = Path(cfg.claude_key_file).expanduser().read_text().strip()
    model = cfg.claude_model or "local"
    env = {
        **{k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "LC_ALL", "USER", "TERM")},
        "ANTHROPIC_BASE_URL": cfg.claude_base_url,
        "ANTHROPIC_AUTH_TOKEN": key or "local",
        "ANTHROPIC_MODEL": model,
        "ANTHROPIC_DEFAULT_OPUS_MODEL": model,
        "ANTHROPIC_DEFAULT_SONNET_MODEL": model,
        "ANTHROPIC_DEFAULT_HAIKU_MODEL": model,
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "DISABLE_TELEMETRY": "1",
        "DISABLE_ERROR_REPORTING": "1",
        "DISABLE_AUTOUPDATER": "1",
    }
    rules = CLAUDE_RULES + (RULES_CLOUD if caller == "cloud" else "")
    cmd = [cfg.claude_bin, "-p", task,
           "--tools", "Read,Glob,Grep,Bash",
           "--allowedTools", *cfg.claude_allow,
           "--disallowedTools", *cfg.claude_deny,
           "--append-system-prompt", rules,
           "--max-turns", str(cfg.claude_max_turns),
           "--output-format", "text"]
    workdir = Path(cfg.claude_workdir).expanduser() if cfg.claude_workdir else Path.home()
    r = subprocess.run(cmd, cwd=workdir, env=env, capture_output=True, text=True,
                       stdin=subprocess.DEVNULL, timeout=cfg.claude_timeout)
    if r.returncode != 0:
        tail = (r.stderr or r.stdout).strip().splitlines()[-3:]
        raise RuntimeError(f"claude exited with {r.returncode}: " + " | ".join(tail))
    return r.stdout


def read_request(stream) -> tuple[str, str]:
    caller, task, _ = read_request_mode(stream)
    return caller, task


def read_request_mode(stream) -> tuple[str, str, str]:
    raw = stream.read(65536)
    first, _, rest = raw.partition("\n")
    if first.startswith(CALLER):
        caller = first[len(CALLER):].strip()
        task = rest
    else:  # no header: a person typed it, the answer is for them
        caller, task = "user", raw
    mode = "answer"
    second, _, rest2 = task.partition("\n")
    if second.startswith(MODE):
        mode = "classify" if second[len(MODE):].strip() == "classify" else "answer"
        task = rest2
    return ("cloud" if caller == "cloud" else "user"), task.strip(), mode


CLASSIFY = (
    "You route messages for a privacy tool. Decide whether answering this message needs PRIVATE data "
    "that only this server has: live system state, logs, users, accounts, secrets, personal data, or "
    "conversations. Answer LOCAL if it does, or if the message itself contains private data. Answer "
    "CLOUD if it is about code or configuration files in a repository, or general knowledge. "
    "Answer with exactly one word: LOCAL or CLOUD."
)


def classify(cfg: AgentConfig, task: str) -> str:
    """LOCAL or CLOUD. Anything unclear, or any error, is LOCAL: failing safe."""
    try:
        answer = chat(cfg, [{"role": "system", "content": CLASSIFY},
                            {"role": "user", "content": task[:4000]}], max_tokens=5)
    except Exception:
        return "LOCAL"
    words = re.findall(r"[A-Za-z]+", answer.upper())
    return "CLOUD" if words and words[0] == "CLOUD" else "LOCAL"


def main(cfg: AgentConfig, list_only: bool = False, dry_run: bool = False,
         stdin=sys.stdin, stdout=sys.stdout) -> int:
    if list_only:
        for n, c in cfg.checks.items():
            stdout.write(f"{n:18s} {c.description}\n{'':18s} $ {' '.join(c.command)}\n")
        return 0
    caller, task, mode = read_request_mode(stdin)
    if not task:
        print("himbo agent: empty task", file=sys.stderr)
        return 2
    if mode == "classify":  # no checks run: only the routing question
        stdout.write(classify(cfg, task) + "\n")
        return 0
    if cfg.engine == "claude" and not (list_only or dry_run):
        try:
            text = run_claude(cfg, task, caller)
        except subprocess.TimeoutExpired:
            print(f"himbo agent: the local Claude Code did not finish in {cfg.claude_timeout:.0f}s", file=sys.stderr)
            return 1
        except Exception as e:
            print(f"himbo agent: {e}", file=sys.stderr)
            return 1
        stdout.write(text.rstrip() + "\n\n[himbo agent: claude engine]\n")
        return 0
    names, how = select(cfg, task)
    results = gather(cfg, names)
    if dry_run:
        stdout.write(f"caller={caller} checks={names} (by {how})\n")
        for n, out in results:
            stdout.write(f"\n### {n}\n{out}\n")
        return 0
    if not cfg.model:
        print("himbo agent: agent.model is not configured", file=sys.stderr)
        return 2
    try:
        text = answer(cfg, task, caller, results)
    except Exception as e:
        print(f"himbo agent: the local model did not answer: {e}", file=sys.stderr)
        return 1
    stdout.write(text.rstrip() + f"\n\n[himbo agent: checks {', '.join(names)} ({how})]\n")
    return 0
