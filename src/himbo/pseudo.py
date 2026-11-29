"""Reversible pseudonymization.

A Vault maps each real value to a stable pseudonym for the whole session, so the same host is
always `host1` and Claude can still reason about relationships. The mapping never leaves this
machine. `restore()` is a single regex pass, longest token first, so a restored value is never
replaced again and `host1` never eats into `host1.example.invalid`.
"""

from __future__ import annotations

import ipaddress
import json
import re
from dataclasses import dataclass, field

from .detect import PSEUDO_DOMAIN, DetectorConfig, Span, detect, label, strip_accents


class LeakError(RuntimeError):
    """Raised when pseudonymized text still contains something a detector flags."""

    def __init__(self, spans: list[Span]):
        self.spans = spans
        kinds = ", ".join(sorted({label(s.kind) for s in spans}))
        super().__init__(f"{len(spans)} value(s) still detected after pseudonymization ({kinds})")


_LEFT = r"(?<![A-Za-z0-9_])"
_RIGHT = r"(?![A-Za-z0-9_]|\.\d)"


def _case_like(token: str, original: str) -> str:
    letters = [c for c in original if c.isalpha()]
    if letters and all(c.isupper() for c in letters):
        return token.upper()
    if letters and letters[0].isupper():
        return token[:1].upper() + token[1:]
    return token


@dataclass
class Vault:
    forward: dict[str, str] = field(default_factory=dict)  # "kind\0value" -> token
    reverse: dict[str, str] = field(default_factory=dict)  # token -> value
    counters: dict[str, int] = field(default_factory=dict)
    ip4_prefixes: dict[str, str] = field(default_factory=dict)  # "a.b.c" -> "198.18.k"
    extra_terms: dict[str, str] = field(default_factory=dict)  # terms found by the LLM detector

    # -- persistence ---------------------------------------------------------------------
    def to_json(self) -> str:
        return json.dumps(self.__dict__, ensure_ascii=False, indent=1)

    @classmethod
    def from_json(cls, s: str) -> "Vault":
        return cls(**json.loads(s)) if s.strip() else cls()

    # -- token allocation ----------------------------------------------------------------
    def _next(self, kind: str) -> int:
        self.counters[kind] = self.counters.get(kind, 0) + 1
        return self.counters[kind]

    def _new_ip4_prefix(self, prefix: str) -> None:
        k = self._next("ip4net") - 1
        if k >= 512:
            raise RuntimeError("too many distinct /24 networks to pseudonymize")
        self.ip4_prefixes[prefix] = f"198.{18 + k // 256}.{k % 256}"

    def _candidate(self, kind: str, value: str) -> str:
        if kind == "ip4":
            a, b, c, d = value.split(".")
            prefix = f"{a}.{b}.{c}"
            if prefix not in self.ip4_prefixes:
                self._new_ip4_prefix(prefix)
            return f"{self.ip4_prefixes[prefix]}.{d}"
        n = self._next(kind)
        if kind == "ip6":
            return str(ipaddress.IPv6Address(int(ipaddress.IPv6Address("2001:db8::")) + n))
        if kind == "mac":
            return f"02:00:00:00:{(n >> 8) & 255:02x}:{n & 255:02x}"
        if kind == "email":
            return f"email{n}@mail{PSEUDO_DOMAIN}"  # not user<n>: an email is not that user
        if kind == "host":
            return f"node{n}{PSEUDO_DOMAIN}"
        if kind == "secret":
            return f"HIMBO_SECRET_{n}"
        return f"{kind[2:]}{n}"  # dictionary term "t:user" -> user1

    def token_for(self, kind: str, value: str, avoid: str = "") -> str:
        key = f"{kind}\0{value}"
        if key in self.forward:
            return self.forward[key]
        # Dictionary terms share a base token across case variants (Lucia/lucia/LUCIA).
        dict_kind = kind.startswith("t:")
        if dict_kind:
            norm = f"{kind}\0~{strip_accents(value).lower()}"
            base = self.forward.get(norm)
            if base is not None:
                tok = _case_like(base, value)
                if tok not in self.reverse:
                    self.forward[key] = tok
                    self.reverse[tok] = value
                    return tok
        for _ in range(10_000):
            base = self._candidate(kind, value)
            tok = _case_like(base, value) if dict_kind else base
            if tok not in self.reverse and base.lower() not in avoid.lower():
                break
            if kind == "ip4":  # collision with text already present: move this /24 to a fresh one
                self._new_ip4_prefix(".".join(value.split(".")[:3]))
        else:  # pragma: no cover
            raise RuntimeError("could not allocate a pseudonym")
        if dict_kind:
            self.forward[f"{kind}\0~{strip_accents(value).lower()}"] = base
        self.forward[key] = tok
        self.reverse[tok] = value
        return tok

    # -- public API ----------------------------------------------------------------------
    def pseudonymize(self, text: str, cfg: DetectorConfig, check: bool = True) -> str:
        spans = detect(text, cfg, self.extra_terms)
        out = []
        pos = 0
        for s in spans:
            out.append(text[pos : s.start])
            out.append(self.token_for(s.kind, s.value, avoid=text))
            pos = s.end
        out.append(text[pos:])
        result = "".join(out)
        if check:
            residual = self.residual(result, cfg)
            if residual:
                raise LeakError(residual)
        return result

    def residual(self, text: str, cfg: DetectorConfig) -> list[Span]:
        """Spans a detector still flags, ignoring our own pseudonyms."""
        return [s for s in detect(text, cfg, self.extra_terms) if s.value not in self.reverse]

    def restore(self, text: str) -> str:
        if not self.reverse:
            return text
        alt = "|".join(re.escape(t) for t in sorted(self.reverse, key=len, reverse=True))
        rx = re.compile(f"{_LEFT}(?:{alt}){_RIGHT}")
        return rx.sub(lambda m: self.reverse[m.group(0)], text)
