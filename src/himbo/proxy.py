"""himbo proxy: the only way out for the real Claude Code.

Claude Code runs in the (lazy) mirror with ANTHROPIC_BASE_URL pointing here. For every request:
- the message the user just typed is routed: policy rules first, then the local classifier;
  the cloud model never decides. Local turns are answered by the local agent and never reach
  the cloud, not even later as part of the history.
- cloud requests are pseudonymized end to end (second layer: the mirror already is) and
  leak-checked; images and documents are refused because they cannot be pseudonymized.
- the streamed answer's text is restored on the fly, so you read real values. Tool inputs are
  left pseudonymized: they must match the mirror.
- `/himbo:*` commands (a plugin) arrive as marked prompts and are answered here, locally.
Anything else is refused: unknown POST paths, requests without the session's secret prefix.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import re
import secrets
import ssl
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import classify, local, mirror
from .hooks import audit_log
from .obfuscate import DetectorUnavailable, llm_terms
from .pseudo import LeakError
from .session import Session, _write_private

CMD = "HIMBO_CMD:"
LOCAL_MARK = "himbo (local)"
HIDDEN_USER = "[himbo: this message was handled on the user's machine and is not shown]"
HIDDEN_ANSWER = "[himbo: answered locally, not shown]"
REMINDER = re.compile(r"^\s*<system-reminder>.*?</system-reminder>\s*$", re.S)
TOKEN_TAIL = re.compile(r"[A-Za-z0-9._:@\-]+$")  # a pseudonym could still be arriving
FORWARD_HEADERS = {"authorization", "x-api-key", "anthropic-version", "anthropic-beta", "user-agent",
                   "content-type", "accept", "anthropic-dangerous-direct-browser-access", "x-app",
                   "x-stainless-arch", "x-stainless-lang", "x-stainless-os", "x-stainless-package-version",
                   "x-stainless-retry-count", "x-stainless-runtime", "x-stainless-runtime-version",
                   "x-stainless-timeout", "x-claude-code-session-id"}


class Blocked(Exception):
    pass


# -- reading Claude Code's requests ------------------------------------------------------------

def _blocks(content) -> list[dict]:
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return [c for c in content or [] if isinstance(c, dict)]


def human_text(body: dict) -> tuple[str, bool]:
    """(what the user typed in the last turn, whether the last turn is a tool-result continuation)."""
    # Claude Code may end the list with role "system" messages (turn context): skip them.
    msgs = [m for m in body.get("messages") or [] if m.get("role") in ("user", "assistant")]
    if not msgs or msgs[-1].get("role") != "user":
        return "", False
    blocks = _blocks(msgs[-1].get("content"))
    if any(b.get("type") == "tool_result" for b in blocks):
        return "", True
    texts = [b.get("text", "") for b in blocks if b.get("type") == "text" and not REMINDER.match(b.get("text", ""))]
    return "\n".join(t for t in texts if t.strip()).strip(), False


def command_in(text: str) -> tuple[str, str] | None:
    i = text.find(CMD)
    if i < 0:
        return None
    rest = text[i + len(CMD):]
    name, _, args = rest.strip().partition("\n")
    return name.strip(), args.strip()


# -- SSE ----------------------------------------------------------------------------------------

def sse(name: str, data: dict) -> bytes:
    return f"event: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode()


def synthetic(text: str, model: str, stream: bool) -> tuple[bytes, str]:
    msg = {"id": "msg_himbo_" + secrets.token_hex(6), "type": "message", "role": "assistant", "model": model,
           "stop_reason": "end_turn", "stop_sequence": None, "usage": {"input_tokens": 0, "output_tokens": 0}}
    if not stream:
        return json.dumps({**msg, "content": [{"type": "text", "text": text}]}).encode(), "application/json"
    out = sse("message_start", {"type": "message_start", "message": {**msg, "content": [], "stop_reason": None}})
    out += sse("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}})
    out += sse("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text}})
    out += sse("content_block_stop", {"type": "content_block_stop", "index": 0})
    out += sse("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                                 "usage": {"output_tokens": 0}})
    out += sse("message_stop", {"type": "message_stop"})
    return out, "text/event-stream"


class Restorer:
    """Restores pseudonyms in streamed text without splitting one across two chunks."""

    def __init__(self, restore):
        self.restore = restore
        self.pending: dict[int, str] = {}

    def feed(self, index: int, text: str) -> str:
        buf = self.pending.get(index, "") + text
        m = TOKEN_TAIL.search(buf)
        keep = m.group(0) if m else ""
        self.pending[index] = keep
        return self.restore(buf[: len(buf) - len(keep)]) if len(buf) > len(keep) else ""

    def flush(self, index: int) -> str:
        return self.restore(self.pending.pop(index, ""))


# -- the proxy --------------------------------------------------------------------------------

class Proxy:
    def __init__(self, cfg, session: Session, root: Path, upstream: str = "https://api.anthropic.com"):
        self.cfg, self.session, self.root = cfg, session, root
        self.upstream = urllib.parse.urlparse(upstream)
        self.secret = secrets.token_urlsafe(18)
        self.decisions: dict[str, tuple[str, str]] = {}
        self.local_texts: set[str] = set()
        # restored text you saw -> the exact text the model wrote (pseudonymized). Sent back
        # verbatim: thinking blocks are signed, and text keeps its exact bytes for the cache.
        self.originals: dict[str, str] = {}
        self.lock = threading.Lock()
        self.stats = {"route": "-", "why": "", "sent_bytes": 0, "requests": 0, "local": 0, "blocked": 0,
                      "last_blocked": ""}
        self.stats_path = session.root / "proxy.json"
        self.classifier = ("local" if cfg.local.command else "rules") if cfg.chat.classifier == "auto" else cfg.chat.classifier
        self._seed_terms()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def _seed_terms(self) -> None:
        """Identifiers of this machine that Claude Code puts in its own requests (the sandbox
        config in the Bash tool lists denied paths under your home and your real tree)."""
        import getpass, os, socket
        terms = {}
        paths = {str(self.root), os.path.realpath(self.root)}
        tmp = os.environ.get("TMPDIR", "").rstrip("/")
        if tmp and tmp not in ("/tmp", "/private/tmp"):
            paths |= {tmp, os.path.realpath(tmp)}
        for p in list(paths):
            for q in (p, p[len("/private"):] if p.startswith("/private/") else "/private" + p):
                if q.startswith(("/private/", "/tmp/", "/var/", "/Users/", "/home/", "/srv/", "/opt/")):
                    paths.add(q)
        for p in sorted(paths, key=len, reverse=True):
            if len(p) > 8:
                terms[p] = "path"
        try:
            user = getpass.getuser()
            if len(user) >= 3:
                terms[user] = "user"
        except Exception:
            pass
        host = socket.gethostname().split(".")[0]
        if len(host) >= 3 and host.lower() not in ("localhost",):
            terms[host] = "host"
        with self.session.vault() as v:
            for t, cat in terms.items():
                v.extra_terms.setdefault(t, cat)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}/{self.secret}"

    def start(self) -> "Proxy":
        self._save_stats()
        self.thread.start()
        return self

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def _save_stats(self) -> None:
        with self.session.vault(write=False) as v:
            self.stats["pseudonyms"] = len(v.reverse)
        p = mirror.pseudo_patch(self.session) if self.session.gitdir.exists() else ""
        self.stats["changed"] = p.count("\ndiff --git ") + p.startswith("diff --git ")
        _write_private(self.stats_path, json.dumps(self.stats))

    # -- routing ------------------------------------------------------------------------------
    def decide(self, text: str, forced: str | None = None) -> tuple[str, str]:
        d = classify.decide(text, [], self.cfg.policy)
        if d.tier == "sensitive":
            return "local", "; ".join(d.reasons)
        if forced:
            return forced, "forced with /himbo:" + forced
        key = hashlib.sha256(text.encode()).hexdigest()
        with self.lock:
            if key in self.decisions:
                return self.decisions[key]
        if self.classifier == "rules":
            r = ("cloud", "no sensitive signal")
        else:
            try:
                v = local.run(self.cfg, text, mode="classify").strip().upper()
                r = ("cloud", "local model: no private data needed") if v.startswith("CLOUD") \
                    else ("local", "local model: needs private data")
            except local.LocalError as e:
                r = ("local", f"classifier unavailable ({e})")
        with self.lock:
            self.decisions[key] = r
        return r

    # -- sanitizing a cloud request ---------------------------------------------------------
    def sanitize(self, body: dict, new_human: str) -> dict:
        body = json.loads(json.dumps(body))  # deep copy
        with self.session.vault() as v:
            if new_human:
                llm_terms(self.cfg, v, new_human)  # the optional LLM detector, on what is new only
            dcfg = self.cfg.detectors

            def ps(s: str) -> str:
                return v.pseudonymize(s, dcfg)

            def walk(x):
                if isinstance(x, str):
                    return ps(x)
                if isinstance(x, list):
                    return [walk(i) for i in x]
                if isinstance(x, dict):
                    return {k: walk(val) for k, val in x.items()}
                return x

            # Tool definitions too: Claude Code writes paths of this machine into them.
            if isinstance(body.get("tools"), list):
                body["tools"] = walk(body["tools"])
            sysp = body.get("system")
            if isinstance(sysp, str):
                body["system"] = ps(sysp)
            elif isinstance(sysp, list):
                for b in sysp:
                    if isinstance(b, dict) and isinstance(b.get("text"), str):
                        b["text"] = ps(b["text"])
            for m in body.get("messages") or []:
                blocks = _blocks(m.get("content"))
                out = []
                for b in blocks:
                    t = b.get("type")
                    if t == "text":
                        text = b.get("text", "")
                        if m.get("role") == "user" and (CMD in text or text.strip() in self.local_texts):
                            b["text"] = HIDDEN_USER
                        elif m.get("role") == "assistant" and text.startswith(LOCAL_MARK):
                            b["text"] = HIDDEN_ANSWER
                        elif m.get("role") == "assistant" and text in self.originals:
                            b["text"] = self.originals[text]
                        else:
                            b["text"] = ps(text)
                    elif t == "thinking":
                        th = b.get("thinking", "")
                        # The exact original if we restored it; otherwise pseudonymize anyway
                        # (a broken signature is better than real data leaving).
                        b["thinking"] = self.originals.get(th) or ps(th)
                    elif t == "tool_result":
                        c = b.get("content")
                        if isinstance(c, str):
                            b["content"] = ps(c)
                        elif isinstance(c, list):
                            for cb in c:
                                if cb.get("type") == "text":
                                    cb["text"] = ps(cb.get("text", ""))
                                elif cb.get("type") in ("image", "document"):
                                    raise Blocked("a tool result contains an image or document, which himbo cannot pseudonymize")
                    elif t == "tool_use":
                        b["input"] = walk(b.get("input") or {})
                    elif t in ("image", "document"):
                        raise Blocked("images and documents cannot be pseudonymized, so they are not sent")
                    # redacted_thinking is opaque and comes from the model
                    out.append(b)
                m["content"] = out
        return body

    # -- local answers ----------------------------------------------------------------------
    def local_answer(self, text: str, why: str) -> str:
        if not self.cfg.local.command:
            answer = "No local agent is configured (local.command), so nothing was sent anywhere."
        else:
            try:
                answer = local.run(self.cfg, text, caller="user").rstrip()
            except local.LocalError as e:
                answer = f"The local agent failed: {e}. Nothing was sent to the cloud."
        with self.lock:
            self.local_texts.add(text.strip())
            self.stats["local"] += 1
        audit_log({"session": self.session.id, "event": "proxy_local", "chars": len(text)})
        return f"{LOCAL_MARK} ({why})\n\n{answer}"

    def command(self, name: str, args: str) -> tuple[str | None, str | None]:
        """Returns (answer to show, None) for commands handled here, or (None, route) to route args."""
        if name == "why":
            r, why = self.decide(args) if args else ("-", "nothing to decide")
            return f"{LOCAL_MARK} · /himbo:why\n\n→ **{r}** ({why}). Nothing was sent.", None
        if name == "diff":
            with self.session.vault(write=False) as v:
                p = v.restore(mirror.pseudo_patch(self.session))
            return f"{LOCAL_MARK} · /himbo:diff (real values, shown only here)\n\n" + \
                (f"```diff\n{p.rstrip()}\n```" if p.strip() else "No changes yet."), None
        if name == "apply":
            with self.session.vault(write=False) as v:
                p = v.restore(mirror.pseudo_patch(self.session))
            if not p.strip():
                return f"{LOCAL_MARK} · /himbo:apply\n\nNo changes to apply.", None
            try:
                mirror.check_patch(self.root, p)
                mirror.apply_patch(self.root, p)
            except mirror.MirrorError as e:
                return f"{LOCAL_MARK} · /himbo:apply\n\nNot applied: {e}", None
            mirror.commit(self.session, "applied")
            audit_log({"session": self.session.id, "event": "proxy_apply"})
            return f"{LOCAL_MARK} · /himbo:apply\n\nApplied to {self.root}. Review with `git diff` before committing.", None
        if name in ("local", "cloud"):
            return None, name
        return f"{LOCAL_MARK}\n\nUnknown himbo command {name!r}.", None

    # -- HTTP ---------------------------------------------------------------------------------
    def _handler(self):
        proxy = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _path(self) -> str | None:
                prefix = "/" + proxy.secret
                if not self.path.startswith(prefix + "/"):
                    return None
                return self.path[len(prefix):]

            def _send(self, code: int, data: bytes, ctype: str = "application/json") -> None:
                self.send_response(code)
                self.send_header("content-type", ctype)
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _error(self, code: int, msg: str) -> None:
                self._send(code, json.dumps({"type": "error", "error": {"type": "invalid_request_error",
                                                                          "message": msg}}).encode())

            def do_HEAD(self):
                self._passthrough(None)

            def do_GET(self):
                self._passthrough(None)

            def do_POST(self):
                path = self._path()
                if path is None:
                    return self._error(403, "himbo: forbidden")
                n = int(self.headers.get("content-length") or 0)
                raw = self.rfile.read(n) if n else b""
                route = path.split("?")[0]
                if route not in ("/v1/messages", "/v1/messages/count_tokens"):
                    audit_log({"session": proxy.session.id, "event": "proxy_refused", "path": route})
                    return self._error(403, f"himbo: {route} is not forwarded")
                try:
                    body = json.loads(raw or b"{}")
                except json.JSONDecodeError:
                    return self._error(400, "himbo: invalid JSON")
                try:
                    self._messages(path, route, body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def _messages(self, path: str, route: str, body: dict) -> None:
                stream = bool(body.get("stream"))
                model = body.get("model", "")
                text, continuation = human_text(body)
                is_main = bool(body.get("tools"))
                decision = ("cloud", "tool results of a cloud turn") if continuation else None
                if not continuation and text:
                    cmd = command_in(text)
                    if cmd and route == "/v1/messages":
                        shown, forced = proxy.command(*cmd)
                        if shown is not None:
                            with proxy.lock:
                                proxy.stats.update(route="local", why="/himbo:" + cmd[0])
                            proxy._save_stats()
                            data, ctype = synthetic(shown, model, stream)
                            return self._send(200, data, ctype)
                        decision = proxy.decide(cmd[1], forced=forced)
                        text = cmd[1]
                    elif text.strip() in proxy.local_texts:
                        decision = ("local", "already answered locally")
                    else:
                        decision = proxy.decide(text)
                decision = decision or ("cloud", "no new message")
                if route == "/v1/messages/count_tokens":
                    decision = ("cloud", decision[1]) if decision[0] == "cloud" else decision
                if decision[0] == "local":
                    if route == "/v1/messages/count_tokens":
                        return self._send(200, json.dumps({"input_tokens": 100}).encode())
                    answer = proxy.local_answer(text, decision[1]) if is_main else f"{LOCAL_MARK}"
                    with proxy.lock:
                        proxy.stats.update(route="local", why=decision[1])
                    proxy._save_stats()
                    data, ctype = synthetic(answer, model, stream)
                    return self._send(200, data, ctype)
                try:
                    clean = proxy.sanitize(body, text)
                except (Blocked, LeakError, DetectorUnavailable) as e:
                    with proxy.lock:
                        proxy.stats.update(blocked=proxy.stats["blocked"] + 1, last_blocked=str(e)[:120])
                    proxy._save_stats()
                    audit_log({"session": proxy.session.id, "event": "proxy_blocked", "why": str(e)[:200]})
                    return self._error(400, f"himbo blocked this request, nothing was sent: {e}")
                data = json.dumps(clean, ensure_ascii=False).encode()
                with proxy.lock:
                    proxy.stats.update(requests=proxy.stats["requests"] + 1,
                                       sent_bytes=proxy.stats["sent_bytes"] + len(data))
                    if not continuation and is_main:  # the reason of the message you typed, not of tool loops
                        proxy.stats.update(route="cloud", why=decision[1])
                audit_log({"session": proxy.session.id, "event": "proxy_cloud", "bytes": len(data), "path": route})
                self._upstream("POST", path, data, stream)
                proxy._save_stats()

            def _passthrough(self, data):
                path = self._path()
                if path is None:
                    return self._error(403, "himbo: forbidden")
                self._upstream(self.command, path, data, False)

            def _upstream(self, method: str, path: str, data: bytes | None, stream: bool) -> None:
                u = proxy.upstream
                conn_cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
                kw = {"context": ssl.create_default_context()} if u.scheme == "https" else {}
                conn = conn_cls(u.hostname, u.port or (443 if u.scheme == "https" else 80), timeout=600, **kw)
                headers = {k: v for k, v in self.headers.items() if k.lower() in FORWARD_HEADERS}
                headers["accept-encoding"] = "identity"
                if data is not None:
                    headers["content-length"] = str(len(data))
                try:
                    conn.request(method, (u.path.rstrip("/") + path), body=data, headers=headers)
                    resp = conn.getresponse()
                except OSError as e:
                    return self._error(502, f"himbo: upstream unreachable: {e}")
                ctype = resp.getheader("content-type", "")
                if method == "HEAD":
                    self.send_response(resp.status); self.send_header("content-length", "0"); self.end_headers()
                    return
                if not (stream and resp.status == 200 and "event-stream" in ctype):
                    payload = resp.read()
                    if resp.status == 200 and "json" in ctype and method == "POST":
                        payload = self._restore_json(payload)
                    return self._send(resp.status, payload, ctype or "application/json")
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.send_header("cache-control", "no-cache")
                self.send_header("connection", "close")
                self.end_headers()
                self.close_connection = True
                self._restore_stream(resp)

            def _restore_json(self, payload: bytes) -> bytes:
                try:
                    msg = json.loads(payload)
                except json.JSONDecodeError:
                    return payload
                with proxy.session.vault(write=False) as v:
                    for b in msg.get("content") or []:
                        key = {"text": "text", "thinking": "thinking"}.get(b.get("type"))
                        if key:
                            orig = b.get(key, "")
                            b[key] = v.restore(orig)
                            proxy.originals[b[key]] = orig
                return json.dumps(msg, ensure_ascii=False).encode()

            def _restore_stream(self, resp) -> None:
                with proxy.session.vault(write=False) as v:
                    restore = v.restore
                r = Restorer(restore)
                text_blocks: dict[int, str] = {}  # index -> "text" | "thinking"
                orig: dict[int, list[str]] = {}
                shown: dict[int, list[str]] = {}
                fields = {"text_delta": "text", "thinking_delta": "thinking"}
                event = None
                for raw in resp:
                    line = raw.decode("utf-8", "replace").rstrip("\r\n")
                    if line.startswith("event:"):
                        event = line[6:].strip()
                        continue
                    if not line.startswith("data:"):
                        if line == "":
                            continue
                        self.wfile.write((line + "\n").encode()); continue
                    try:
                        data = json.loads(line[5:])
                    except json.JSONDecodeError:
                        self.wfile.write(f"event: {event}\n{line}\n\n".encode()); continue
                    t = data.get("type")
                    idx = data.get("index", 0)
                    if t == "content_block_start" and (data.get("content_block") or {}).get("type") in ("text", "thinking"):
                        kind = data["content_block"]["type"]
                        text_blocks[idx] = kind
                        orig[idx], shown[idx] = [data["content_block"].get(kind, "")], []
                        if orig[idx][0]:
                            data["content_block"][kind] = r.feed(idx, orig[idx][0])
                            shown[idx].append(data["content_block"][kind])
                    dtype = (data.get("delta") or {}).get("type")
                    if t == "content_block_delta" and idx in text_blocks and dtype in fields:
                        f = fields[dtype]
                        orig[idx].append(data["delta"][f])
                        data["delta"][f] = r.feed(idx, data["delta"][f])
                        shown[idx].append(data["delta"][f])
                        if not data["delta"][f]:
                            continue
                    if t == "content_block_stop" and idx in text_blocks:
                        rest = r.flush(idx)
                        if rest:
                            shown[idx].append(rest)
                            dt = "thinking_delta" if text_blocks[idx] == "thinking" else "text_delta"
                            f = "thinking" if text_blocks[idx] == "thinking" else "text"
                            self.wfile.write(sse("content_block_delta", {"type": "content_block_delta", "index": idx,
                                                                         "delta": {"type": dt, f: rest}}))
                        with proxy.lock:
                            proxy.originals["".join(shown[idx])] = "".join(orig[idx])
                    self.wfile.write(sse(event or t, data))
                    self.wfile.flush()

        return H
