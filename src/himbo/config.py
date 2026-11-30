"""Configuration: one TOML file, plus an optional private dictionary file.

Lookup order: --config, $HIMBO_CONFIG, $XDG_CONFIG_HOME/himbo/config.toml.
Relative paths inside the file are resolved against the file's directory.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from . import agent as agent_mod
from .detect import DetectorConfig

TIERS = ("public", "internal", "sensitive")


class ConfigError(RuntimeError):
    pass


@dataclass
class PathRule:
    glob: str
    tier: str


@dataclass
class Policy:
    default_tier: str = "sensitive"
    default_route: str = "local"
    confirm_cloud: bool = True
    paths: list[PathRule] = field(default_factory=list)
    sensitive_keywords: list[str] = field(default_factory=list)


@dataclass
class LLMDetector:
    enabled: bool = False
    url: str = ""
    model: str = ""
    api_key_env: str = ""
    required: bool = True
    timeout: float = 120.0
    chunk_chars: int = 6000


@dataclass
class Cloud:
    claude: str = "claude"
    tools: str = "Read,Edit,Write,Glob,Grep"
    extra_args: list[str] = field(default_factory=list)
    max_file_bytes: int = 1_000_000
    max_files: int = 500
    max_tree_files: int = 5000  # chat: how many file names the lazy mirror may list
    upstream: str = "https://api.anthropic.com"  # where the proxy sends cloud requests
    # Let Claude ask the local agent about the real system (answers are derived from real
    # data, pseudonymized and capped). Off by default; `himbo run --with-local-agent` per task.
    local_agent: bool = False


@dataclass
class Chat:
    # Who decides messages with no keyword or path that settles them:
    # "local" = the local agent's model (HIMBO_MODE: classify); "rules" = they go to the cloud
    # (sensitive files are invisible there and every message is pseudonymized and checked);
    # "auto" = "local" when local.command is set.
    classifier: str = "auto"


@dataclass
class Local:
    command: list[str] = field(default_factory=list)
    timeout: float = 900.0
    max_output_chars: int = 20_000
    # Answers that go back to the cloud through local_agent: conclusions, not dumps.
    max_answer_to_cloud: int = 4_000


@dataclass
class Config:
    path: Path | None
    detectors: DetectorConfig
    llm: LLMDetector
    policy: Policy
    cloud: Cloud
    local: Local
    dictionary_path: Path | None = None
    agent: agent_mod.AgentConfig = field(default_factory=agent_mod.AgentConfig)
    chat: Chat = field(default_factory=Chat)


def config_path(explicit: str | None = None) -> Path | None:
    if explicit:
        return Path(explicit).expanduser()
    if os.environ.get("HIMBO_CONFIG"):
        return Path(os.environ["HIMBO_CONFIG"]).expanduser()
    base = Path(os.environ.get("XDG_CONFIG_HOME", "~/.config")).expanduser()
    p = base / "himbo" / "config.toml"
    return p if p.exists() else None


def state_dir() -> Path:
    if os.environ.get("HIMBO_STATE_DIR"):
        d = Path(os.environ["HIMBO_STATE_DIR"]).expanduser()
    else:
        d = Path(os.environ.get("XDG_STATE_HOME", "~/.local/state")).expanduser() / "himbo"
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    return d


def _resolve(base: Path, p: str) -> Path:
    q = Path(p).expanduser()
    return q if q.is_absolute() else (base / q)


def _pick(d: dict, cls, name: str):
    known = set(cls.__dataclass_fields__)
    unknown = set(d) - known
    if unknown:
        raise ConfigError(f"[{name}]: unknown key(s) {', '.join(sorted(unknown))}")
    return cls(**d)


def load_dictionary(path: Path) -> dict[str, list[str]]:
    with open(path, "rb") as f:
        data = tomllib.load(f)
    terms = data.get("terms", {})
    if not isinstance(terms, dict) or not all(isinstance(v, list) for v in terms.values()):
        raise ConfigError(f"{path}: [terms] must map categories to lists of strings")
    for cat in terms:
        if not cat.isalpha() or not cat.islower():
            raise ConfigError(f"{path}: category {cat!r} must be lowercase letters (it becomes the pseudonym prefix)")
    return terms


def load(explicit: str | None = None, dictionary: str | None = None) -> Config:
    path = config_path(explicit)
    data: dict = {}
    base = Path.cwd()
    if path is not None:
        if not path.exists():
            raise ConfigError(f"config not found: {path}")
        with open(path, "rb") as f:
            data = tomllib.load(f)
        base = path.parent

    unknown = set(data) - {"dictionary", "detectors", "policy", "cloud", "local", "agent", "chat"}
    if unknown:
        raise ConfigError(f"unknown section(s): {', '.join(sorted(unknown))}")

    dict_path = None
    if dictionary:
        dict_path = Path(dictionary).expanduser()
    elif os.environ.get("HIMBO_DICTIONARY"):
        dict_path = Path(os.environ["HIMBO_DICTIONARY"]).expanduser()
    elif data.get("dictionary", {}).get("path"):
        dict_path = _resolve(base, data["dictionary"]["path"])
    terms = load_dictionary(dict_path) if dict_path else {}

    det = dict(data.get("detectors", {}))
    llm = _pick(det.pop("llm", {}), LLMDetector, "detectors.llm")
    try:
        detectors = DetectorConfig(terms=terms, **det)
    except TypeError as e:
        raise ConfigError(f"[detectors]: {e}") from None

    pol = dict(data.get("policy", {}))
    rules = [PathRule(**r) for r in pol.pop("paths", [])]
    kw = pol.pop("keywords", {})
    policy = _pick(pol, Policy, "policy")
    policy.paths = rules
    policy.sensitive_keywords = list(kw.get("sensitive", []))
    for r in rules:
        if r.tier not in TIERS:
            raise ConfigError(f"policy rule {r.glob!r}: tier must be one of {TIERS}")
    if policy.default_tier not in TIERS:
        raise ConfigError(f"policy.default_tier must be one of {TIERS}")
    if policy.default_route not in ("local", "cloud"):
        raise ConfigError("policy.default_route must be 'local' or 'cloud'")

    cloud = _pick(data.get("cloud", {}), Cloud, "cloud")
    local = _pick(data.get("local", {}), Local, "local")
    try:
        agent = agent_mod.from_dict(data.get("agent", {}))
    except (TypeError, ValueError) as e:
        raise ConfigError(str(e)) from None
    chat = _pick(data.get("chat", {}), Chat, "chat")
    if chat.classifier not in ("auto", "local", "rules"):
        raise ConfigError("chat.classifier must be auto, local or rules")
    return Config(path, detectors, llm, policy, cloud, local, dict_path, agent, chat)
