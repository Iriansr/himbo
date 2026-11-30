"""A fake api.anthropic.com for the proxy e2e test: scripted tool calls, text in tiny chunks.

argv: port log steps.json
steps.json: list of [tool_name, input] played in order (by number of tool results so far),
then a final text, streamed 3 characters at a time, built from FINAL (may hold pseudonyms).
"""
import json, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT, LOG, STEPS = int(sys.argv[1]), sys.argv[2], sys.argv[3]


def results(messages):
    out = []
    for m in messages:
        if m.get("role") == "user" and isinstance(m.get("content"), list):
            for c in m["content"]:
                if c.get("type") == "tool_result":
                    t = c.get("content")
                    t = " ".join(x.get("text", "") for x in t if isinstance(x, dict)) if isinstance(t, list) else str(t)
                    out.append(("ERR" if c.get("is_error") else "ok", t))
    return out


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _log(self, body):
        with open(LOG, "a") as f:
            f.write(json.dumps({"method": self.command, "path": self.path, "auth": self.headers.get("authorization"),
                                "body": body}) + "\n")

    def do_HEAD(self):
        self._log(None); self.send_response(200); self.send_header("content-length", "0"); self.end_headers()

    def do_GET(self):
        self._log(None); self._json({})

    def _json(self, d):
        b = json.dumps(d).encode()
        self.send_response(200); self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(b))); self.end_headers(); self.wfile.write(b)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")
        self._log(body)
        if "count_tokens" in self.path:
            return self._json({"input_tokens": 100})
        steps = json.load(open(STEPS))
        tools = [t.get("name") for t in body.get("tools") or []]
        res = results(body.get("messages", []))
        if "Bash" in tools and len(res) < len(steps["tools"]):
            name, inp = steps["tools"][len(res)]
            block = {"type": "tool_use", "id": f"toolu_{len(res)}", "name": name, "input": {}}
            deltas = [{"type": "input_json_delta", "partial_json": json.dumps(inp)}]
            stop = "tool_use"
        else:
            text = steps["final"] + (" | " + ", ".join(r[0] for r in res) if "Bash" in tools else "")
            block = {"type": "text", "text": ""}
            deltas = [{"type": "text_delta", "text": text[i:i + 3]} for i in range(0, len(text), 3)]
            stop = "end_turn"
        self.send_response(200); self.send_header("content-type", "text/event-stream")
        self.send_header("connection", "close"); self.end_headers()

        def ev(name, data):
            self.wfile.write(f"event: {name}\ndata: {json.dumps(data)}\n\n".encode()); self.wfile.flush()
        ev("message_start", {"type": "message_start", "message": {"id": "m", "type": "message", "role": "assistant",
            "model": body.get("model"), "content": [], "stop_reason": None, "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": 1}}})
        i = 0
        if steps.get("thinking"):  # a signed thinking block first, streamed in tiny chunks
            th = steps["thinking"]
            ev("content_block_start", {"type": "content_block_start", "index": 0,
                                       "content_block": {"type": "thinking", "thinking": "", "signature": ""}})
            for k in range(0, len(th), 4):
                ev("content_block_delta", {"type": "content_block_delta", "index": 0,
                                           "delta": {"type": "thinking_delta", "thinking": th[k:k + 4]}})
            ev("content_block_delta", {"type": "content_block_delta", "index": 0,
                                       "delta": {"type": "signature_delta", "signature": "sig-" + str(len(th))}})
            ev("content_block_stop", {"type": "content_block_stop", "index": 0})
            i = 1
        ev("content_block_start", {"type": "content_block_start", "index": i, "content_block": block})
        for d in deltas:
            ev("content_block_delta", {"type": "content_block_delta", "index": i, "delta": d})
        ev("content_block_stop", {"type": "content_block_stop", "index": i})
        ev("message_delta", {"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None},
                             "usage": {"output_tokens": 1}})
        ev("message_stop", {"type": "message_stop"})
        self.close_connection = True


ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
