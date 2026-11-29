"""The obfuscated mirror: a pseudonymized copy of exactly the files a task needs.

Claude works only inside the mirror. Afterwards its changes are taken as a git diff, the
pseudonyms in the diff are restored, and the result is a patch for the real tree that the
user reviews before applying. The mirror's git dir lives outside the mirror, so Claude never
sees it, and git runs with no user or system config (no hooks, no signing, no filters).
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from .classify import path_tier
from .config import Config
from .obfuscate import obfuscate
from .pseudo import Vault
from .session import Session

_GIT_ENV = {
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_TERMINAL_PROMPT": "0",
}


class MirrorError(RuntimeError):
    pass


def git(*args: str, cwd: Path | None = None, input: str | None = None, check: bool = True) -> str:
    env = {**os.environ, **_GIT_ENV}
    r = subprocess.run(
        ["git", "-c", "core.hooksPath=" + os.devnull, "-c", "commit.gpgsign=false", *args],
        cwd=cwd, env=env, input=input, capture_output=True, text=True,
    )
    if check and r.returncode != 0:
        raise MirrorError(f"git {' '.join(args[:2])} failed: {r.stderr.strip()}")
    return r.stdout


def _is_git(root: Path) -> bool:
    return (root / ".git").exists()


def expand(root: Path, inputs: list[str]) -> tuple[list[Path], list[str]]:
    """Resolve inputs (files or directories, relative to root) to regular files under root."""
    root = root.resolve()
    files: list[Path] = []
    skipped: list[str] = []
    for item in inputs:
        p = (root / item).expanduser() if not os.path.isabs(item) else Path(item)
        if p.is_symlink():
            skipped.append(f"{item}: symlink")
            continue
        p = p.resolve()
        if root != p and root not in p.parents:
            raise MirrorError(f"{item} is outside the root {root}")
        if p.is_dir():
            if _is_git(root):
                out = git("-C", str(root), "ls-files", "-z", "--cached", "--others",
                          "--exclude-standard", "--", str(p.relative_to(root)))
                cands = [root / x for x in out.split("\0") if x]
            else:
                cands = []
                for d, dirs, names in os.walk(p):
                    dirs[:] = [x for x in dirs if x != ".git"]
                    cands += [Path(d) / n for n in names]
            for c in cands:
                if c.is_symlink():
                    skipped.append(f"{c.relative_to(root)}: symlink")
                elif c.is_file():
                    files.append(c)
        elif p.is_file():
            files.append(p)
        else:
            raise MirrorError(f"{item}: not found")
    # dedupe, stable
    seen: set[Path] = set()
    uniq = [f for f in files if not (f in seen or seen.add(f))]
    return uniq, skipped


@dataclass
class Mirror:
    root: Path  # the real tree
    entries: list[tuple[str, str]] = field(default_factory=list)  # (real rel, pseudo rel)
    skipped: list[str] = field(default_factory=list)
    bytes_out: int = 0


def build(session: Session, cfg: Config, root: Path, files: list[Path], vault: Vault) -> Mirror:
    root = root.resolve()
    m = Mirror(root)
    if len(files) > cfg.cloud.max_files:
        raise MirrorError(f"{len(files)} files exceed cloud.max_files={cfg.cloud.max_files}")
    blocked = [str(f) for f in files if path_tier(f, cfg.policy)[0] == "sensitive"]
    if blocked:
        raise MirrorError("sensitive files never leave this machine:\n  " + "\n  ".join(blocked))
    for f in files:
        rel = str(f.relative_to(root))
        text, why = _read_text(cfg, f)
        if text is None:
            m.skipped.append(f"{rel}: {why}")
            continue
        prel = obfuscate(cfg, vault, rel)
        ptext = obfuscate(cfg, vault, text)
        dest = session.mirror / prel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(ptext, encoding="utf-8")
        os.chmod(dest, f.stat().st_mode & 0o777)
        m.entries.append((rel, prel))
        m.bytes_out += len(ptext.encode())
    _gitw(session, "init", "-q")
    commit(session, "baseline")
    return m


def _read_text(cfg: Config, f: Path) -> tuple[str | None, str]:
    data = f.read_bytes()
    if len(data) > cfg.cloud.max_file_bytes:
        return None, "larger than cloud.max_file_bytes"
    if b"\0" in data[:8192]:
        return None, "binary"
    try:
        return data.decode("utf-8"), ""
    except UnicodeDecodeError:
        return None, "not UTF-8"


def commit(session: Session, message: str) -> None:
    """Record the mirror as it is now: later diffs only show what changed after this."""
    _gitw(session, "add", "-A")
    _gitw(session, "-c", "user.name=himbo", "-c", "user.email=himbo@example.invalid",
          "commit", "-q", "--allow-empty", "-m", message)


# -- lazy mirror (chat) -------------------------------------------------------------------------

def allowed_files(cfg: Config, root: Path) -> tuple[list[Path], int]:
    """Every regular file under root that may reach the cloud, and how many were hidden."""
    files, _ = expand(root, ["."])
    allowed = [f for f in files if path_tier(f, cfg.policy)[0] != "sensitive"]
    return allowed, len(files) - len(allowed)


def build_lazy(session: Session, cfg: Config, root: Path, vault: Vault) -> tuple[int, int]:
    """The whole allowed tree as empty stubs with pseudonymized names. Sensitive files are not
    listed at all, so Claude cannot even learn they exist. Contents arrive on demand."""
    root = root.resolve()
    files, hidden = allowed_files(cfg, root)
    if len(files) > cfg.cloud.max_tree_files:
        raise MirrorError(f"{len(files)} files exceed cloud.max_tree_files={cfg.cloud.max_tree_files}; "
                          "start the chat in a smaller directory (--root)")
    index = {}
    for f in files:
        rel = str(f.relative_to(root))
        prel = obfuscate(cfg, vault, rel)
        dest = session.mirror / prel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.touch()
        index[prel] = {"real": rel, "done": False}
    session.write_lazy(index)
    _gitw(session, "init", "-q")
    commit(session, "stubs")
    return len(files), hidden


def materialize(session: Session, cfg: Config, vault: Vault, prels: list[str]) -> list[str]:
    """Fill stubs with their pseudonymized content, re-checking the policy right now.
    Returns the pseudo paths that were filled."""
    index = session.read_lazy()
    root = Path(session.info["root"])
    filled = []
    for prel in prels:
        entry = index.get(prel)
        if not entry or entry["done"]:
            continue
        real = root / entry["real"]
        dest = session.mirror / prel
        if real.is_symlink() or not real.is_file() or path_tier(real, cfg.policy)[0] == "sensitive":
            dest.write_text("[himbo: this file is not available]\n")
        else:
            text, why = _read_text(cfg, real)
            dest.write_text(obfuscate(cfg, vault, text) if text is not None else f"[himbo: not shown, {why}]\n",
                            encoding="utf-8")
            os.chmod(dest, real.stat().st_mode & 0o777)
        entry["done"] = True
        filled.append(prel)
    if filled:
        session.write_lazy(index)
        commit(session, "materialize")
    return filled


def lazy_under(session: Session, mirror_path: Path) -> list[str]:
    """Pseudo paths of stubs under a mirror path (a file or a directory)."""
    try:
        rel = str(mirror_path.resolve().relative_to(session.mirror.resolve()))
    except ValueError:
        return []
    index = session.read_lazy()
    if rel in (".", ""):
        return [p for p, e in index.items() if not e["done"]]
    return [p for p, e in index.items() if not e["done"] and (p == rel or p.startswith(rel + "/"))]


def _gitw(session: Session, *args: str) -> str:
    return git(f"--git-dir={session.gitdir}", f"--work-tree={session.mirror}", *args, cwd=session.mirror)


def pseudo_patch(session: Session) -> str:
    """Claude's changes in the mirror, still pseudonymized."""
    _gitw(session, "add", "-A")
    return _gitw(session, "diff", "--cached", "--no-color", "--no-ext-diff", "--no-renames", "HEAD")


def _apply_args(root: Path) -> tuple[Path, list[str]]:
    """git apply resolves paths from the repo top level; point it at root if root is a subdir."""
    r = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=root, capture_output=True,
                       text=True, env={**os.environ, **_GIT_ENV})
    if r.returncode != 0:
        return root, []
    top = Path(r.stdout.strip()).resolve()
    rel = root.resolve().relative_to(top)
    return (top, [f"--directory={rel}"]) if str(rel) != "." else (top, [])


def check_patch(root: Path, patch: str) -> str:
    """Raise if the patch does not apply cleanly; return its --stat."""
    cwd, extra = _apply_args(root)
    r = subprocess.run(["git", "apply", "--check", *extra, "-"], cwd=cwd, input=patch,
                       capture_output=True, text=True, env={**os.environ, **_GIT_ENV})
    if r.returncode != 0:
        raise MirrorError("the restored patch does not apply: " + r.stderr.strip())
    return git("apply", "--stat", *extra, "-", cwd=cwd, input=patch)


def apply_patch(root: Path, patch: str) -> None:
    cwd, extra = _apply_args(root)
    git("apply", *extra, "-", cwd=cwd, input=patch)
