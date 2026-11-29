"""Detectors: find spans of identifying or secret data in text.

Every detector is deterministic except the optional local-LLM one (see llm.py), which only
adds dictionary terms. Pseudonyms are drawn from reserved ranges (RFC 2544 benchmarking
addresses, RFC 3849 documentation IPv6, locally administered MACs, the `.invalid` TLD), and
the detectors deliberately skip those ranges, so pseudonymized text does not match again.
"""

from __future__ import annotations

import ipaddress
import math
import re
import unicodedata
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Span:
    start: int
    end: int
    kind: str  # ip4, ip6, mac, email, host, secret, or "t:<category>" for dictionary terms
    value: str


def label(kind: str) -> str:
    """User-facing name of a span kind: dictionary terms without their "t:" namespace."""
    return kind[2:] if kind.startswith("t:") else kind


def strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


# --- reserved pseudonym ranges --------------------------------------------------------------

PSEUDO_IP4_NET = ipaddress.ip_network("198.18.0.0/15")
PSEUDO_IP6_NET = ipaddress.ip_network("2001:db8::/32")
PSEUDO_MAC_PREFIX = "02:00:00:00:"
PSEUDO_DOMAIN = ".example.invalid"

# Never sensitive: loopback, unspecified, masks, and the documentation ranges.
_IP4_SKIP = [
    ipaddress.ip_network(n)
    for n in ("0.0.0.0/32", "127.0.0.0/8", "255.0.0.0/8", "192.0.2.0/24", "198.51.100.0/24",
              "203.0.113.0/24", "198.18.0.0/15")
]

# Well-known public resolvers: not identifying, and useful for Claude to see as they are.
# Other public addresses ARE pseudonymized: your home IP or your VPS identify you.
_PUBLIC_WELL_KNOWN = {
    "1.1.1.1", "1.0.0.1", "8.8.8.8", "8.8.4.4", "9.9.9.9", "149.112.112.112",
    "208.67.222.222", "208.67.220.220", "94.140.14.14", "94.140.15.15",
    "2620:fe::fe", "2620:fe::9", "2606:4700:4700::1111", "2606:4700:4700::1001",
    "2001:4860:4860::8888", "2001:4860:4860::8844",
}
# "user@domain" strings that are algorithm names, not emails (sk-ssh-ed25519@openssh.com...).
_NOT_EMAIL_DOMAINS = ("@openssh.com", "@libssh.org")

_OCTET = r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"
_IP4_RE = re.compile(rf"(?<![\d.]){_OCTET}(?:\.{_OCTET}){{3}}(?!\.?\d)")
_IP6_CAND_RE = re.compile(r"(?<![\w:.])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?![\w:]|\.\d)")
_MAC_RE = re.compile(r"(?<![\w:-])(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}(?![\w:-])")
_EMAIL_RE = re.compile(r"(?<![\w.%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}(?![\w-])")

_SECRET_RES = [
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"\beyJ[\w-]{8,}\.eyJ[\w-]{8,}\.[\w-]{8,}"),  # JWT
    re.compile(r"\bsk-ant-[\w-]{20,}"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}"),
    re.compile(r"\bgithub_pat_\w{30,}"),
    re.compile(r"\bglpat-[\w-]{20,}"),
    re.compile(r"\bhf_[A-Za-z0-9]{30,}"),
    re.compile(r"\btskey-[\w-]{10,}"),
    re.compile(r"\bxox[abprs]-[\w-]{10,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bsc_[A-Za-z0-9_-]{16,}"),
    re.compile(r"\$(?:1|2[aby]?|5|6|y|gy|7|argon2id?)\$[^\s:]{8,}"),  # crypt(3) hashes, /etc/shadow
]
# key = value / key: value. Only the value is the secret.
_ASSIGN_RE = re.compile(
    r"(?i)\b[\w.-]*(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|credential)s?[\w.-]*"
    r"[\"']?[ \t]*[:=][ \t]*[\"']?(?P<v>[^\s\"',;`]{6,})"
)
_ENTROPY_CAND_RE = re.compile(r"(?<![A-Za-z0-9+/_-])[A-Za-z0-9+/_-]{20,}={0,2}")


def shannon(s: str) -> float:
    counts: dict[str, int] = {}
    for c in s:
        counts[c] = counts.get(c, 0) + 1
    n = len(s)
    return -sum(k / n * math.log2(k / n) for k in counts.values())


@dataclass
class DetectorConfig:
    # dictionary: category -> terms. Category names become pseudonym prefixes (user1, name2...).
    terms: dict[str, list[str]] = field(default_factory=dict)
    host_suffixes: list[str] = field(default_factory=lambda: [".ts.net", ".lan", ".home.arpa", ".internal"])
    allow: list[str] = field(default_factory=list)  # literal values never pseudonymized
    entropy_min_length: int = 32
    entropy_threshold: float = 4.5
    detect_ip: bool = True
    detect_mac: bool = True
    detect_email: bool = True
    detect_secrets: bool = True
    detect_entropy: bool = True

    def __post_init__(self) -> None:
        self._dict_re = _build_dict_re(self.terms)
        suffixes = [s if s.startswith(".") else "." + s for s in self.host_suffixes]
        self._host_re = (
            re.compile(
                r"(?<![\w.-])(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)*[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:"
                + "|".join(re.escape(s) for s in sorted(suffixes, key=len, reverse=True))
                + r")(?![\w-])",
                re.IGNORECASE,
            )
            if suffixes
            else None
        )
        self._allow = set(self.allow)


def _build_dict_re(terms: dict[str, list[str]]):
    entries: dict[str, str] = {}  # lowercase variant -> category
    for category, words in terms.items():
        for w in words:
            w = w.strip()
            if not w:
                continue
            for v in {w, strip_accents(w)}:
                entries.setdefault(v.lower(), "t:" + category)
    return _build_dict_re_flat(entries)


def _high_entropy(tok: str, cfg: "DetectorConfig", min_len: int | None = None) -> bool:
    return (
        len(tok) >= (min_len or cfg.entropy_min_length)
        and shannon(tok) >= cfg.entropy_threshold
        and bool(re.search(r"\d", tok))
        and bool(re.search(r"[a-z]", tok))
        and bool(re.search(r"[A-Z]", tok))
    )


def _looks_like_path(tok: str) -> bool:
    """co/ggml-org/gpt-oss-20b-GGUF/resolve/41e8a... vs base64 like aGVsbG8/d29ybGQ+Zm9v..."""
    segs = [s for s in tok.split("/") if s]
    return len(segs) >= 2 and sum(1 for s in segs if re.search(r"[-_.]", s) or s.islower()) >= len(segs) // 2 + 1


def _ip4_ok(value: str) -> bool:
    if value in _PUBLIC_WELL_KNOWN:
        return False
    addr = ipaddress.ip_address(value)
    return not any(addr in n for n in _IP4_SKIP)


def _ip6_ok(value: str) -> bool:
    try:
        addr = ipaddress.IPv6Address(value)
    except ValueError:
        return False
    if addr.is_loopback or addr.is_unspecified or addr in PSEUDO_IP6_NET or str(addr) in _PUBLIC_WELL_KNOWN:
        return False
    if addr.ipv4_mapped is not None or value.lower().startswith("::ffff:"):
        return False  # IPv4-mapped (or its prefix, as in a regex like ::ffff:127\.)
    return True


def detect(text: str, cfg: DetectorConfig, extra_terms: dict[str, str] | None = None) -> list[Span]:
    """Return non-overlapping spans, longest first at each position."""
    spans: list[Span] = []

    def add(start: int, end: int, kind: str) -> None:
        value = text[start:end]
        if value in cfg._allow:
            return
        spans.append(Span(start, end, kind, value))

    if cfg.detect_secrets:
        for rx in _SECRET_RES:
            for m in rx.finditer(text):
                add(m.start(), m.end(), "secret")
        for m in _ASSIGN_RE.finditer(text):
            v = m.group("v")
            if v[0] in "${<%?*-:`" or "example" in v.lower() or "(" in v:
                continue
            # A single short word is prose ("secretos: generados"), not a password.
            if v.isalpha() and len(v) <= 12:
                continue
            # Code, not a value: password: this.config.get, token = dto.token, apiKey: opts?.[k]
            if not re.search(r"\d", v) and (
                re.search(r"[.?\[\]()<>/]", v) or re.search(r"[a-z][A-Z]", v) or "_" in v
            ):
                continue
            add(m.start("v"), m.end("v"), "secret")
    if cfg.detect_entropy:
        for m in _ENTROPY_CAND_RE.finditer(text):
            tok = m.group(0)
            if "/" not in tok and _high_entropy(tok, cfg):
                add(m.start(), m.end(), "secret")
            elif "/" in tok and not _looks_like_path(tok) and _high_entropy(tok, cfg):
                add(m.start(), m.end(), "secret")  # base64 with slashes
            elif "/" in tok:
                # A path or URL: judge each segment on its own (repo/model/revision...).
                pos = m.start()
                for seg in tok.split("/"):
                    if _high_entropy(seg, cfg, min_len=min(24, cfg.entropy_min_length)):
                        add(pos, pos + len(seg), "secret")
                    pos += len(seg) + 1
    if cfg.detect_email:
        for m in _EMAIL_RE.finditer(text):
            low = m.group(0).lower()
            domain = "@" + low.split("@", 1)[1]
            # user@internal-host (sftp, ssh, git remotes) is not an email: let the host and
            # the user be detected separately, so the user@host structure survives.
            if cfg._host_re is not None and cfg._host_re.fullmatch(domain[1:]):
                continue
            if not low.endswith(PSEUDO_DOMAIN) and not low.endswith(_NOT_EMAIL_DOMAINS):
                add(m.start(), m.end(), "email")
    if cfg._host_re is not None:
        for m in cfg._host_re.finditer(text):
            if not m.group(0).lower().endswith(PSEUDO_DOMAIN):
                add(m.start(), m.end(), "host")
    if cfg.detect_ip:
        for m in _IP4_RE.finditer(text):
            if _ip4_ok(m.group(0)):
                add(m.start(), m.end(), "ip4")
        for m in _IP6_CAND_RE.finditer(text):
            if m.group(0).count(":") >= 2 and _ip6_ok(m.group(0)):
                add(m.start(), m.end(), "ip6")
    if cfg.detect_mac:
        for m in _MAC_RE.finditer(text):
            v = m.group(0).lower().replace("-", ":")
            if not v.startswith(PSEUDO_MAC_PREFIX) and v not in ("00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff"):
                add(m.start(), m.end(), "mac")

    dict_re, entries = cfg._dict_re
    if extra_terms:
        merged = dict(entries)
        for t, cat in extra_terms.items():
            merged.setdefault(t.lower(), "t:" + cat)
        dict_re, entries = _build_dict_re_flat(merged)
    if dict_re is not None:
        for m in dict_re.finditer(text):
            add(m.start(), m.end(), entries.get(m.group(0).lower(), "t:term"))

    return _resolve(spans)


def _build_dict_re_flat(entries: dict[str, str]):
    if not entries:
        return None, {}
    alt = "|".join(re.escape(t) for t in sorted(entries, key=len, reverse=True))
    return re.compile(rf"(?<![\w])(?:{alt})(?![\w])", re.IGNORECASE), entries


def _resolve(spans: list[Span]) -> list[Span]:
    spans.sort(key=lambda s: (s.start, -(s.end - s.start)))
    out: list[Span] = []
    end = -1
    for s in spans:
        if s.start >= end:
            out.append(s)
            end = s.end
    return out
