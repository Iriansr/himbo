"""Test helpers: temporary config, dictionary, state dir and fake executables."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

DICTIONARY = """
[terms]
user = ["mgarcia"]
name = ["Martín García", "Lucía"]
host = ["casa-srv"]
org = ["acme-homelab"]
"""


def write(path: Path, text: str, mode: int | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text).lstrip())
    if mode is not None:
        os.chmod(path, mode)
    return path


def fake_exe(path: Path, body: str) -> Path:
    """A Python script with a shebang to this interpreter."""
    return write(path, f"#!{sys.executable}\n" + textwrap.dedent(body), 0o755)


class Env:
    """Temporary home for one test: config, dictionary, state, and a work tree."""

    def __init__(self, extra_config: str = "", local_command: list[str] | None = None,
                 claude: str = "claude"):
        self._tmp = tempfile.TemporaryDirectory(prefix="himbo-test-")
        self.dir = Path(self._tmp.name).resolve()
        self.state = self.dir / "state"
        self.tree = self.dir / "tree"
        self.tree.mkdir()
        write(self.dir / "dictionary.toml", DICTIONARY)
        lc = local_command or []
        lc_toml = "[" + ", ".join(f'"{c}"' for c in lc) + "]"
        self.config = write(self.dir / "config.toml", f"""
            [dictionary]
            path = "dictionary.toml"

            [policy]
            default_tier = "sensitive"
            default_route = "local"
            confirm_cloud = true

            [policy.keywords]
            sensitive = ["logs", "contraseña", "password"]

            [[policy.paths]]
            glob = "*/.env*"
            tier = "sensitive"
            [[policy.paths]]
            glob = "/var/log/*"
            tier = "sensitive"
            [[policy.paths]]
            glob = "{self.tree}/*"
            tier = "internal"

            [cloud]
            claude = "{claude}"

            [local]
            command = {lc_toml}
            timeout = 30
            max_answer_to_cloud = 4000
            {textwrap.dedent(extra_config)}
            """)
        self._old = {k: os.environ.get(k) for k in ("HIMBO_STATE_DIR", "HIMBO_CONFIG", "HIMBO_DICTIONARY")}
        os.environ["HIMBO_STATE_DIR"] = str(self.state)
        os.environ.pop("HIMBO_CONFIG", None)
        os.environ.pop("HIMBO_DICTIONARY", None)

    def cfg(self):
        from himbo import config
        return config.load(str(self.config))

    def git_init(self) -> None:
        env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        for cmd in (["init", "-q"], ["add", "-A"],
                    ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"]):
            subprocess.run(["git", *cmd], cwd=self.tree, check=True, env=env, capture_output=True)

    def himbo(self, *args: str, input: str | None = None) -> subprocess.CompletedProcess:
        env = {**os.environ, "PYTHONPATH": str(SRC)}
        return subprocess.run([sys.executable, "-P", "-m", "himbo", "--config", str(self.config), *args],
                              cwd=self.tree, input=input, capture_output=True, text=True, env=env)

    def close(self) -> None:
        for k, v in self._old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._tmp.cleanup()
