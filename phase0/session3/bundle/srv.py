#!/usr/bin/env python3
"""Upload receiver for the third rented session. Standard library only.
PUT /k/<token>/put/<name>  -> streams the body to ROOT/<name>, answers size and sha256.
GET /k/<token>/ping        -> "ok". Anything without the token gets 404."""
import hashlib, http.server, os, sys, time
TOKEN = os.environ["TOK"]; ROOT = os.environ.get("ROOT", "/w/in"); PORT = int(os.environ.get("PORT", "8000")); PUB = os.environ.get("PUB", "/w/pub")
os.makedirs(ROOT, exist_ok=True)
class H(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def _send(self, code, text):
        b = text.encode(); self.send_response(code); self.send_header("Content-Length", str(len(b)))
        self.send_header("Connection", "close"); self.end_headers(); self.wfile.write(b)
    def _parts(self):
        p = self.path.split("?")[0].strip("/").split("/")
        return p[2:] if len(p) >= 3 and p[0] == "k" and p[1] == TOKEN else None
    def do_GET(self):
        p = self._parts()
        if p == ["ping"]: return self._send(200, "ok\n")
        if p and len(p) == 2 and p[0] == "get":
            f = os.path.join(PUB, os.path.basename(p[1]))
            if os.path.isfile(f):
                self.send_response(200); self.send_header("Content-Length", str(os.path.getsize(f)))
                self.send_header("Connection", "close"); self.end_headers()
                with open(f, "rb") as fh:
                    while True:
                        b = fh.read(1 << 20)
                        if not b: break
                        self.wfile.write(b)
                return
        self._send(404, "no\n")
    def do_PUT(self):
        p = self._parts()
        if not p or len(p) != 2 or p[0] != "put": return self._send(404, "no\n")
        name = os.path.basename(p[1]).replace("..", "_")
        if not name: return self._send(400, "bad name\n")
        n = int(self.headers.get("Content-Length", "-1"))
        if n < 0: return self._send(411, "length required\n")
        h = hashlib.sha256(); t0 = time.time(); got = 0; tmp = os.path.join(ROOT, name + ".part")
        with open(tmp, "wb") as f:
            while got < n:
                b = self.rfile.read(min(1 << 20, n - got))
                if not b: break
                f.write(b); h.update(b); got += len(b)
        if got != n:
            os.remove(tmp); return self._send(400, "short body\n")
        os.replace(tmp, os.path.join(ROOT, name)); dt = time.time() - t0
        line = f"{name} {got} {h.hexdigest()} {dt:.1f}s\n"
        with open(os.path.join(ROOT, "_received.log"), "a") as f: f.write(line)
        self._send(200, line)
    def log_message(self, *a): pass
http.server.ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
