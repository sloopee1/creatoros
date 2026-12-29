"""A stand-in for the model behind the real Claude Code program: a small local server that answers with scripted steps.
Lets the tests see what the real program refuses, without a login and without asking any real model.

A script is a list of steps, one per request (or a function that gives the next step): {"text": "..."} or {"tool": "Read", "input": {...}} or {"status": 429, "error": {...}}."""
from __future__ import annotations

import http.server
import json
import threading


class Model:
    def __init__(self, steps=()):
        self.steps, self.seen, self.tools, self.auth = steps if callable(steps) else list(steps), [], [], []
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _json(self, code, body, headers=()):
                b = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(b)))
                for k, v in headers:
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(b)

            def do_GET(self):
                self._json(404, {"type": "error", "error": {"type": "not_found_error", "message": "no"}})

            do_HEAD = do_GET

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("content-length") or 0)) or b"{}")
                if not self.path.startswith("/v1/messages") or "count_tokens" in self.path:
                    return self._json(404, {"type": "error", "error": {"type": "not_found_error", "message": "no"}})
                if not body.get("tools"):                                    # titles and other side questions of the program itself
                    return self._stream([{"type": "text", "text": "ok"}], "end_turn")
                outer.seen.append(body)
                outer.auth.append({k: v for k, v in self.headers.items() if k.lower() in ("x-api-key", "authorization")})
                outer.tools = [t.get("name") for t in body["tools"]]
                step = outer.steps(body) if callable(outer.steps) else outer.steps.pop(0) if outer.steps else {"text": "Nothing more."}
                if step.get("status"):
                    return self._json(step["status"], {"type": "error", "error": step["error"]}, step.get("headers", ()))
                if "tool" in step:
                    n = len(outer.seen)
                    return self._stream([{"type": "tool_use", "id": f"toolu_{n:020d}", "name": step["tool"], "input": step["input"]}], "tool_use")
                self._stream([{"type": "text", "text": step["text"]}], "end_turn", step.get("pause", 0))

            def _stream(self, blocks, stop, pause=0):
                import time
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.send_header("connection", "close")
                self.end_headers()

                def ev(t, **k):
                    self.wfile.write(f"event: {t}\ndata: {json.dumps({'type': t, **k})}\n\n".encode())
                    self.wfile.flush()
                try:
                    ev("message_start", message={"id": f"msg_{time.time_ns()}", "type": "message", "role": "assistant", "model": "claude-test", "content": [], "stop_reason": None, "stop_sequence": None,
                                                 "usage": {"input_tokens": 1, "output_tokens": 1}})
                    for i, b in enumerate(blocks):
                        if b["type"] == "text":
                            ev("content_block_start", index=i, content_block={"type": "text", "text": ""})
                            words = b["text"].split(" ")
                            for k, w in enumerate(words):
                                ev("content_block_delta", index=i, delta={"type": "text_delta", "text": w + (" " if k < len(words) - 1 else "")})
                                if pause:
                                    time.sleep(pause)
                        else:
                            ev("content_block_start", index=i, content_block={**b, "input": {}})
                            ev("content_block_delta", index=i, delta={"type": "input_json_delta", "partial_json": json.dumps(b["input"])})
                        ev("content_block_stop", index=i)
                    ev("message_delta", delta={"stop_reason": stop, "stop_sequence": None}, usage={"output_tokens": 5})
                    ev("message_stop")
                except (BrokenPipeError, ConnectionResetError):
                    pass
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_port}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def results(self) -> list[str]:
        """What the program told the model about each tool it tried, in order."""
        out = []
        for m in (self.seen[-1]["messages"] if self.seen else []):
            for b in m["content"] if isinstance(m["content"], list) else []:
                if b.get("type") == "tool_result":
                    c = b.get("content")
                    out.append(c if isinstance(c, str) else " ".join(x.get("text", "") for x in c or []))
        return out

    def close(self):
        self.srv.shutdown()
