"""A session: one temporary 0700 directory holding the mirror, its git dir and the vault.

The router, the hooks and the MCP server run as separate processes and share the vault
through this directory, under an exclusive lock. Deleting the session deletes the mapping.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import shutil
import tempfile
import time
import uuid
from pathlib import Path

from .pseudo import Vault


class Session:
    def __init__(self, root: Path):
        self.root = root
        self.mirror = root / "mirror"
        self.gitdir = root / "mirror.git"
        self.vault_path = root / "vault.json"
        self.info_path = root / "session.json"
        self._lock_path = root / "vault.lock"
        self.lazy_path = root / "lazy.json"  # pseudo rel -> {"real": rel, "done": bool}

    # -- lifecycle -----------------------------------------------------------------------
    @classmethod
    def create(cls, config_path: Path | None, dictionary_path: Path | None,
               local_agent: bool = False, root: Path | None = None, lazy: bool = False,
               bash: bool = False) -> "Session":
        # Claude Code sends its working directory to the API. macOS's per-user $TMPDIR has a
        # stable per-user id in it, so prefer the neutral /tmp (the dir itself is 0700).
        base = "/tmp" if os.path.isdir("/tmp") and os.access("/tmp", os.W_OK) else None
        sdir = Path(tempfile.mkdtemp(prefix="himbo-", dir=base))  # not `root`: that is the tree
        os.chmod(sdir, 0o700)
        s = cls(sdir)
        s.mirror.mkdir()
        info = {
            "id": uuid.uuid4().hex[:12],
            "created": time.time(),
            "config": str(config_path) if config_path else None,
            "dictionary": str(dictionary_path) if dictionary_path else None,
            # Off by default: local_agent answers are derived from real (sensitive) data.
            "local_agent": bool(local_agent),
            # Lazy mirror: the whole allowed tree as empty stubs, filled when Claude reads them.
            "root": str(root) if root else None,
            "lazy": bool(lazy),
            # Sandboxed Bash (himbo code): commands run in Claude Code's sandbox, in the mirror only.
            "bash": bool(bash),
        }
        _write_private(s.info_path, json.dumps(info))
        _write_private(s.vault_path, Vault().to_json())
        return s

    @classmethod
    def open(cls, root: str | Path) -> "Session":
        s = cls(Path(root))
        if not s.info_path.exists():
            raise FileNotFoundError(f"not a himbo session: {root}")
        return s

    @property
    def info(self) -> dict:
        return json.loads(self.info_path.read_text())

    @property
    def lazy(self) -> bool:
        return bool(self.info.get("lazy", False))

    def read_lazy(self) -> dict:
        return json.loads(self.lazy_path.read_text()) if self.lazy_path.exists() else {}

    def write_lazy(self, index: dict) -> None:
        _write_private(self.lazy_path, json.dumps(index))

    @property
    def bash(self) -> bool:
        return bool(self.info.get("bash", False))

    @property
    def local_agent(self) -> bool:
        return bool(self.info.get("local_agent", False))

    @property
    def id(self) -> str:
        return self.info["id"]

    def destroy(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    # -- vault ---------------------------------------------------------------------------
    @contextlib.contextmanager
    def vault(self, write: bool = True):
        """Load the vault under an exclusive lock; save it back on exit if write is set."""
        with open(self._lock_path, "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            v = Vault.from_json(self.vault_path.read_text())
            yield v
            if write:
                _write_private(self.vault_path, v.to_json())


def _write_private(path: Path, text: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.replace(tmp, path)
