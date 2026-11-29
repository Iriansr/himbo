"""Single entry point for anything that leaves towards the cloud.

1. Optional second opinion from a *local* model (OpenAI-compatible endpoint): it lists names,
   usernames and other identifying strings the deterministic detectors cannot know about.
   They become dictionary terms for the rest of the session.
2. Deterministic pseudonymization (dictionary, patterns, entropy).
3. Residual check: if a detector still flags something, nothing is sent (LeakError).
"""

from __future__ import annotations

import json
import os
import re
import urllib.request

from .config import Config
from .pseudo import Vault

_PROMPT = (
    "You find personal or secret data in text. List every exact substring that is a person's "
    "name, a username, a hostname, an organization, a postal address, a phone number, an ID "
    "number, a password, a key or a token. Do not list generic words, code keywords, "
    "software names or placeholders such as user1, node1.example.invalid or HIMBO_SECRET_1. "
    'Answer only with a JSON array of strings, for example ["Ana", "srv-casa"]. If none, [].'
)


class DetectorUnavailable(RuntimeError):
    pass


def _ask_llm(cfg: Config, chunk: str) -> list[str]:
    llm = cfg.llm
    body = json.dumps({
        "model": llm.model,
        "temperature": 0,
        "messages": [{"role": "system", "content": _PROMPT}, {"role": "user", "content": chunk}],
    }).encode()
    req = urllib.request.Request(llm.url, data=body, headers={"Content-Type": "application/json"})
    if llm.api_key_env and os.environ.get(llm.api_key_env):
        req.add_header("Authorization", "Bearer " + os.environ[llm.api_key_env])
    with urllib.request.urlopen(req, timeout=llm.timeout) as r:  # noqa: S310 (configured URL)
        data = json.load(r)
    content = data["choices"][0]["message"]["content"] or ""
    m = re.search(r"\[.*\]", content, re.S)
    items = json.loads(m.group(0)) if m else []
    return [x for x in items if isinstance(x, str)]


def llm_terms(cfg: Config, vault: Vault, text: str) -> None:
    if not cfg.llm.enabled or not text.strip():
        return
    step = max(1000, cfg.llm.chunk_chars)
    for i in range(0, len(text), step):
        chunk = text[i : i + step]
        try:
            found = _ask_llm(cfg, chunk)
        except Exception as e:  # network, HTTP, JSON: all mean "no second opinion"
            if cfg.llm.required:
                raise DetectorUnavailable(f"local LLM detector failed ({e}); nothing was sent") from e
            return
        for term in found:
            term = term.strip()
            # Only accept real substrings, at least 3 chars, that are not our own pseudonyms.
            if len(term) >= 3 and term in chunk and term not in vault.reverse:
                vault.extra_terms.setdefault(term, "term")


def obfuscate(cfg: Config, vault: Vault, text: str) -> str:
    llm_terms(cfg, vault, text)
    return vault.pseudonymize(text, cfg.detectors)
