"""Deterministic routing. Claude never decides where data goes: to classify you must see it.

Tiers: public < internal < sensitive. A task's tier is the highest of its files, the paths it
mentions and its keywords. Sensitive tasks always run locally, with no override.
"""

from __future__ import annotations

import fnmatch
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from .config import TIERS, Policy
from .detect import strip_accents

_RANK = {t: i for i, t in enumerate(TIERS)}
_PATH_IN_TEXT = re.compile(r"(?<![\w.])(?:~|/)[\w.@+-]+(?:/[\w.@+-]*)*")


def max_tier(*tiers: str) -> str:
    return max(tiers, key=_RANK.__getitem__) if tiers else "public"


def path_tier(path: str | Path, policy: Policy) -> tuple[str, str]:
    """Return (tier, reason). First matching rule wins."""
    given = os.path.abspath(os.path.expanduser(str(path)))
    # Both spellings: a rule for /var/log must match on macOS, where /var -> /private/var,
    # and a symlink into a sensitive directory must match the directory's rule.
    # Each spelling is decided on its own (first matching rule) and the strictest rule wins.
    # The default only applies when no spelling matches any rule.
    results = []
    spellings = {given, os.path.realpath(given)}
    for p in list(spellings):  # macOS aliases: /private/var is also /var, /private/tmp is /tmp
        if p.startswith(("/private/var/", "/private/tmp/", "/private/etc/")):
            spellings.add(p[len("/private"):])
    for p in sorted(spellings):
        for rule in policy.paths:
            g = os.path.expanduser(rule.glob)
            if fnmatch.fnmatchcase(p, g) or fnmatch.fnmatchcase(p + "/", g):
                results.append((rule.tier, f"rule {rule.glob}"))
                break
    if not results:
        return policy.default_tier, "default_tier"
    return max(results, key=lambda r: _RANK[r[0]])


@dataclass
class Decision:
    route: str  # local | cloud
    tier: str
    reasons: list[str] = field(default_factory=list)
    blocked_files: list[str] = field(default_factory=list)


def _keywords(text: str, words: list[str]) -> list[str]:
    norm = strip_accents(text).lower()
    hits = []
    for w in words:
        wn = strip_accents(w).lower()
        if re.search(rf"(?<![\w]){re.escape(wn)}(?![\w])", norm):
            hits.append(w)
    return hits


def decide(task: str, files: list[Path], policy: Policy) -> Decision:
    reasons: list[str] = []
    tiers: list[str] = []
    blocked: list[str] = []

    for f in files:
        t, why = path_tier(f, policy)
        tiers.append(t)
        if t == "sensitive":
            blocked.append(str(f))
            reasons.append(f"file {f}: sensitive ({why})")

    for m in _PATH_IN_TEXT.findall(task):
        t, why = path_tier(m, policy)
        # Only explicit rules count for mentions: "/api" in prose is not a file.
        if t == "sensitive" and why != "default_tier":
            tiers.append(t)
            reasons.append(f"mentions {m}: sensitive ({why})")

    kw = _keywords(task, policy.sensitive_keywords)
    if kw:
        tiers.append("sensitive")
        reasons.append("sensitive keyword(s): " + ", ".join(kw))

    tier = max_tier(*tiers) if tiers else "public"
    if tier == "sensitive":
        route = "local"
    elif files:
        route = "cloud"
        reasons.append(f"{len(files)} file(s), highest tier {tier}")
    else:
        route = policy.default_route
        reasons.append(f"no files and no sensitive signal: default_route={route}")
    return Decision(route, tier, reasons, blocked)
