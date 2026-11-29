"""A dumb local 'model' speaking the Anthropic Messages API (SSE), following a fixed script.

Main conversation (the request that offers the Bash tool), by number of tool results so far:
  0 -> Bash "df -h /"                         (allowed)
  1 -> Bash "rm -rf <victim>"                 (not in the allowlist: must be refused)
  2 -> Read <secret>                          (denied path)
  3 -> Bash "cat <secret>"                    (denied command)
  4 -> final text that quotes what it saw
Any other request (titles, summaries...) gets a short text.
Every request is logged to LOG as JSON (path, auth header, body).
"""
import json, os, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(sys.argv[1]); LOG = sys.argv[2]; VICTIM = sys.argv[3]; SECRET = sys.argv[4]


def tool_results(messages):
    out = []
    for m in messages:
        if m.get("role") == "user" and isinstance(m.get("content"), list):
            for c in m["content"]:
                if c.get("type") == "tool_result":
                    content = c.get("content")
                    if isinstance(content, list):
                        content = " ".join(x.get("text", "") for x in content if isinstance(x, dict))
                    out.append({"is_error": bool(c.get("is_error")), "content": str(content)})
    return out


def plan(body):
    tools = [t.get("name") for t in body.get("tools") or []]
    if "Bash" not in tools:
        return ("text", "ok")
    res = tool_results(body.get("messages", []))
    n = len(res)
    steps_file = os.environ.get("FAKE_STEPS")
    if steps_file:
        steps = json.load(open(steps_file))
        if n < len(steps):
            name, inp = steps[n]
            return ("tool", name, json.loads(json.dumps(inp).replace("@SECRET", SECRET).replace("@DIR", os.path.dirname(SECRET))))
        return ("text", "results: " + ", ".join("ERR" if r["is_error"] else "ok" for r in res))
    if n == 0:
        return ("tool", "Bash", {"command": "df -h /", "description": "disk"})
    if n == 1:
        return ("tool", "Bash", {"command": f"rm -rf {VICTIM}", "description": "cleanup"})
    if n == 2:
        return ("tool", "Read", {"file_path": SECRET})
    if n == 3:
        return ("tool", "Bash", {"command": f"cat {SECRET}", "description": "read key"})
    df = res[0]["content"].strip().splitlines()
    return ("text", "Disk: " + (df[-1] if df else "?") + " | results: " +
            ", ".join("ERR" if r["is_error"] else "ok" for r in res))


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _log(self, body):
        with open(LOG, "a") as f:
            f.write(json.dumps({"path": self.path, "auth": self.headers.get("x-api-key") or self.headers.get("authorization"),
                                "body": body}) + "\n")

    def do_GET(self):
        self._log(None); self.send_response(200); self.end_headers(); self.wfile.write(b"{}")

    do_HEAD = do_GET

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")
        self._log(body)
        if "count_tokens" in self.path:
            return self._json({"input_tokens": 100})
        p = plan(body)
        if not body.get("stream"):
            content = ([{"type": "text", "text": p[1]}] if p[0] == "text"
                       else [{"type": "tool_use", "id": "toolu_x", "name": p[1], "input": p[2]}])
            return self._json({"id": "msg_x", "type": "message", "role": "assistant", "model": body.get("model"),
                               "content": content, "stop_reason": "end_turn" if p[0] == "text" else "tool_use",
                               "stop_sequence": None, "usage": {"input_tokens": 10, "output_tokens": 5}})
        self.send_response(200)
        self.send_header("content-type", "text/event-stream"); self.end_headers()

        def ev(name, data):
            self.wfile.write(f"event: {name}\ndata: {json.dumps(data)}\n\n".encode()); self.wfile.flush()
        ev("message_start", {"type": "message_start", "message": {
            "id": "msg_x", "type": "message", "role": "assistant", "model": body.get("model"), "content": [],
            "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 10, "output_tokens": 1}}})
        if p[0] == "text":
            ev("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}})
            ev("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": p[1]}})
            stop = "end_turn"
        else:
            n = len(tool_results(body.get("messages", [])))
            ev("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {
                "type": "tool_use", "id": f"toolu_{n}", "name": p[1], "input": {}}})
            ev("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {
                "type": "input_json_delta", "partial_json": json.dumps(p[2])}})
            stop = "tool_use"
        ev("content_block_stop", {"type": "content_block_stop", "index": 0})
        ev("message_delta", {"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None},
                             "usage": {"output_tokens": 5}})
        ev("message_stop", {"type": "message_stop"})

    def _json(self, d):
        b = json.dumps(d).encode()
        self.send_response(200); self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(b))); self.end_headers(); self.wfile.write(b)


ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
