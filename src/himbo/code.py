"""`himbo`: the real Claude Code, inside the lazy mirror, behind the himbo proxy.

Layers, from the outside in:
1. The lazy mirror: Claude Code's working directory only holds pseudonymized files, and the
   sensitive ones do not exist. No real git history.
2. `claude --restricted`: your user and project settings, plugins and MCP servers are ignored;
   only himbo's settings apply, and bypassPermissions is refused.
3. Claude Code's sandbox for Bash: writes only in the mirror, no reads of your home, your
   real tree or himbo's session files, and no network at all (strict allowlist, everything
   denied, no unsandboxed escape hatch). Nothing typed in the session can relax it.
4. The guard hook: file tools only inside the mirror, unknown tools denied.
5. The proxy: the only way out. It routes every message, pseudonymizes again, leak-checks,
   refuses images, and restores the text you read.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from . import cloud, mirror
from . import config as config_mod
from .hooks import audit_log
from .proxy import CMD, Proxy
from .session import Session, _write_private

def banner(tree: str, visible: int, hidden: int) -> str:
    from .mascot import GRID, ansi_lines
    text = ["", "\033[1mhimbo\033[0m · Claude gets the muscle, your machine keeps the secrets", "",
            tree, f"{visible} files visible to Claude · {hidden} sensitive hidden",
            "Bash sandboxed, no network · every message routed on its own",
            "/himbo:why  /himbo:local  /himbo:cloud  /himbo:diff  /himbo:apply", ""]
    art = ansi_lines()
    width = len(GRID[0])
    lines = []
    for i in range(max(len(art), len(text))):
        a = art[i] if i < len(art) else " " * width
        lines.append(f"  {a}   {text[i] if i < len(text) else ''}")
    return "\n".join(lines) + "\n\n"

COMMANDS = {
    "local": "Send this message to your local agent only (never to the cloud).",
    "cloud": "Send this message to Claude (still refused if it is sensitive).",
    "why": "Show where a message would go, and why, without sending it.",
    "diff": "Show the changes Claude made, with your real values (local only).",
    "apply": "Apply Claude's changes to your real tree (local only).",
}

NOTE_CODE = """ Bash runs in a sandbox: only this directory, no network. Some user messages and
answers are handled on the user's machine and appear to you as placeholders; that is expected."""


VERBS = ["Flexing", "Pumping iron", "Adjusting shades", "Pseudonymizing", "Doing reps", "Spotting",
         "Carb-loading", "Hydrating", "Posing", "Bulking", "Cutting", "Stretching", "Protein-shaking",
         "Mirror-checking", "Counting reps", "Warming up", "Supersetting", "Oiling up", "Vibing",
         "Keeping secrets", "Not telling", "Looking good"]

TIPS = [
    "/himbo:why <message> shows where a message would go, without sending it",
    "/himbo:local <message> keeps a message on your machine, whatever it says",
    "/himbo:diff shows Claude's changes with your real values; /himbo:apply applies them",
    "Claude only sees placeholders like user1 or 198.18.0.40; you read the real values",
    "Bash runs in a sandbox: this directory only, and no network at all",
    "Sensitive files are not in this folder at all, not even their names",
    "Images are never sent: himbo cannot pseudonymize them",
    "Everything that leaves goes through the himbo proxy; the status line counts it",
]

THEME = {"name": "himbo", "base": "dark", "overrides": {
    "claude": "#8b5cf6", "claudeShimmer": "#c4b5fd", "briefLabelClaude": "#8b5cf6",
    "promptBorder": "#6d28d9", "promptBorderShimmer": "#a78bfa", "permission": "#a78bfa",
    "permissionShimmer": "#ddd6fe",
}}


def write_plugin(session: Session) -> Path:
    d = session.root / "plugin"
    (d / ".claude-plugin").mkdir(parents=True, exist_ok=True)
    (d / "commands").mkdir(exist_ok=True)
    (d / "themes").mkdir(exist_ok=True)
    _write_private(d / "themes" / "himbo.json", json.dumps(THEME, indent=1))
    _write_private(d / ".claude-plugin" / "plugin.json",
                   json.dumps({"name": "himbo", "version": "1.0.0", "description": "himbo privacy router"}))
    for name, desc in COMMANDS.items():
        hint = "" if name in ("diff", "apply") else "argument-hint: <message>\n"
        _write_private(d / "commands" / f"{name}.md",
                       f"---\ndescription: {desc}\n{hint}---\n{CMD} {name}\n$ARGUMENTS\n")
    return d


def _both(p: str) -> list[str]:
    """A path as Claude Code may see it: macOS /tmp is a symlink to /private/tmp."""
    out = {p}
    if p.startswith("/tmp/"):
        out.add("/private" + p)
    if p.startswith("/private/tmp/"):
        out.add(p[len("/private"):])
    return sorted(out)


def write_settings(session: Session, root: Path) -> tuple[Path, Path]:
    sp, mp = cloud.write_settings(session)
    s = json.loads(sp.read_text())
    deny = ["WebFetch", "WebSearch", "Agent", "Task"]
    secret = ["vault.json", "vault.lock", "session.json", "lazy.json", "proxy.json", "settings.json",
              "mcp.json", "claude.stderr", "plugin/**", "mirror.git/**"]
    paths = [str(Path.home()), str(root)]
    for p in paths:
        for q in _both(os.path.realpath(p)) + _both(p):
            deny += [f"Read(/{q}/**)", f"Edit(/{q}/**)"]
    for f in secret:
        for q in _both(os.path.realpath(str(session.root))):
            deny += [f"Read(/{q}/{f})", f"Edit(/{q}/{f})"]
    s["permissions"] = {"allow": s["permissions"]["allow"], "deny": sorted(set(deny))}
    s["sandbox"] = {
        "enabled": True,
        "autoAllowBashIfSandboxed": False,  # you still approve each command
        "allowUnsandboxedCommands": False,  # no dangerouslyDisableSandbox escape
        "network": {"strictAllowlist": True, "allowedDomains": [], "deniedDomains": ["*"]},
    }
    s["hooks"].pop("UserPromptSubmit", None)  # the proxy pseudonymizes what you type
    s["statusLine"] = {"type": "command", "command": cloud._hook_cmd(session, "statusline"), "padding": 0}
    # Look and feel: himbo's colour, verbs, tips and welcome line; show the model's reasoning.
    s["theme"] = "custom:himbo:himbo"
    s["spinnerVerbs"] = {"mode": "replace", "verbs": VERBS}
    s["spinnerTipsOverride"] = {"label": "himbo", "tips": TIPS, "excludeDefault": True}
    s["showThinkingSummaries"] = True
    _write_private(sp, json.dumps(s, indent=1))
    return sp, mp


def command(cfg, session: Session, root: Path) -> list[str]:
    sp, mp = write_settings(session, root)
    plugin = write_plugin(session)
    note = cloud.SYSTEM_NOTE + (cloud.NOTE_WITH_AGENT if session.local_agent else cloud.NOTE_WITHOUT_AGENT) \
        + cloud.NOTE_LAZY + NOTE_CODE
    tools = ",".join(dict.fromkeys(cfg.cloud.tools.split(",") + ["Bash"]))
    return [cfg.cloud.claude, "--restricted", "--strict-mcp-config", "--mcp-config", str(mp),
            "--settings", str(sp), "--plugin-dir", str(plugin), "--tools", tools,
            "--permission-mode", "acceptEdits", "--append-system-prompt", note, *cfg.cloud.extra_args]


def run(cfg, root: Path, with_local_agent: bool = False, args: list[str] | None = None) -> int:
    root = root.resolve()
    if not shutil.which(cfg.cloud.claude):
        print(f"himbo: claude CLI not found: {cfg.cloud.claude} (set cloud.claude)", file=sys.stderr)
        return 1
    session = Session.create(cfg.path, cfg.dictionary_path, local_agent=with_local_agent or cfg.cloud.local_agent,
                             root=root, lazy=True, bash=True)
    proxy = None
    try:
        with session.vault() as v:
            visible, hidden = mirror.build_lazy(session, cfg, root, v)
        proxy = Proxy(cfg, session, root, upstream=cfg.cloud.upstream).start()
        cmd = command(cfg, session, root) + list(args or [])
        env = {**os.environ, **cloud.PRIVACY_ENV, "ANTHROPIC_BASE_URL": proxy.base_url,
               "CLAUDE_CODE_HIDE_CWD": "1"}  # the logo would show the mirror's /tmp path
        home = str(Path.home())
        tree = "~" + str(root)[len(home):] if str(root).startswith(home) else str(root)
        sys.stdout.write(banner(tree, visible, hidden))
        sys.stdout.flush()
        audit_log({"session": session.id, "event": "code_start", "visible": visible, "hidden": hidden})
        code = subprocess.run(cmd, cwd=session.mirror, env=env).returncode
        print("himbo: to continue, run himbo again. Do not use `claude --resume` for this session: "
              "it would talk to Anthropic directly, without himbo.")
        _finish(session, root)
        return code
    except mirror.MirrorError as e:
        print(f"himbo: {e}", file=sys.stderr)
        return 1
    finally:
        if proxy:
            proxy.stop()
        session.destroy()


def _finish(session: Session, root: Path) -> None:
    with session.vault(write=False) as v:
        p = v.restore(mirror.pseudo_patch(session))
    if not p.strip():
        return
    pdir = config_mod.state_dir() / "patches"
    pdir.mkdir(exist_ok=True, mode=0o700)
    ppath = pdir / f"{session.id}.patch"
    _write_private(ppath, p)
    n = p.count("\ndiff --git ") + p.startswith("diff --git ")
    if sys.stdin.isatty():
        a = input(f"himbo: {n} file(s) changed and not applied. Apply to {root}? [y/N] ").strip().lower()
        if a in ("y", "yes", "s", "si", "sí"):
            try:
                mirror.check_patch(root, p)
                mirror.apply_patch(root, p)
                print("himbo: applied. Review with git diff before committing.")
                return
            except mirror.MirrorError as e:
                print(f"himbo: not applied: {e}")
    print(f"himbo: changes saved to {ppath} (git apply <file>)")
