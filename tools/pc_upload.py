"""Send footage from this PC to CreatorOS. Resumable: run the same command again to continue.

    python pc_upload.py --url https://creatoros.example --token-file token.txt \\
        --channel <channel id> --rights "my own screen recording" clip.mp4 [more files...]

Only for footage you already have the right to use. The token (a CreatorOS tool token with the
"upload" scope) is read from a file and never printed. Standard library only (Python 3.10+).
Each part is checked on arrival; the whole file is checked before it is stored. Failed parts
are retried with growing pauses; if the program is stopped, the next run sends only what is missing.
--max-mbps caps the upload rate so the rest of the house keeps its connection.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

RETRIES = 6


class Failed(RuntimeError):
    pass


class Client:
    def __init__(self, url: str, token: str, max_mbps: float = 0, out=sys.stdout):
        u = urllib.parse.urlparse(url)
        if u.scheme != "https" and u.hostname not in ("127.0.0.1", "localhost"):
            raise Failed("refusing to send footage or the token over plain http")
        self.url, self.token, self.max_mbps, self.out = url.rstrip("/"), token, max_mbps, out

    def _call(self, method, path, body=None, data=None, headers=None, retry=True):
        hdrs = {"Authorization": "Bearer " + self.token, **(headers or {})}
        if body is not None:
            data, hdrs["Content-Type"] = json.dumps(body).encode(), "application/json"
        elif data is not None:
            hdrs["Content-Type"] = "application/octet-stream"
        for attempt in range(RETRIES if retry else 1):
            try:
                req = urllib.request.Request(self.url + path, data=data, method=method, headers=hdrs)
                with urllib.request.urlopen(req, timeout=120) as r:
                    return json.loads(r.read() or b"{}")
            except urllib.error.HTTPError as e:
                detail = json.loads(e.read() or b"{}").get("detail", "")
                if e.code < 500 and e.code not in (408, 429):
                    raise Failed(f"{e.code}: {detail}") from None
                err = f"{e.code}: {detail}"
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
                err = f"network: {getattr(e, 'reason', e)}"
            if attempt + 1 < (RETRIES if retry else 1):
                wait = min(60, 2 ** attempt)
                print(f"  retrying in {wait}s ({err})", file=self.out, flush=True)
                time.sleep(wait)
        raise Failed(f"gave up after {RETRIES} tries: {err}")

    def send(self, path: pathlib.Path, channel: str, rights: str) -> dict:
        size = path.stat().st_size
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                h.update(block)
        sha = h.hexdigest()
        print(f"{path.name}: {size / 1e6:.1f} MB, sha256 {sha[:12]}", file=self.out, flush=True)
        s = self._call("POST", "/upload/v1/start", {"channel_id": channel, "filename": path.name, "size": size,
                                                    "sha256": sha, "rights_statement": rights})
        if s["duplicate"]:
            print("  already in CreatorOS; nothing sent", file=self.out, flush=True)
            return {"duplicate": True, **s}
        sid, psize, total = s["session_id"], s["part_size"], s["parts_total"]
        have = set(s["received"])
        if have:
            print(f"  resuming: {len(have)} of {total} parts already there", file=self.out, flush=True)
        sent, started = 0, time.monotonic()
        with open(path, "rb") as f:
            for n in range(total):
                if n in have:
                    continue
                f.seek(n * psize)
                chunk = f.read(psize)
                t0 = time.monotonic()
                self._call("PUT", f"/upload/v1/{sid}/parts/{n}", data=chunk,
                           headers={"X-Part-SHA256": hashlib.sha256(chunk).hexdigest()})
                sent += len(chunk)
                if self.max_mbps:
                    floor = len(chunk) * 8 / (self.max_mbps * 1e6)
                    time.sleep(max(0.0, floor - (time.monotonic() - t0)))
                done = len(have) + 1
                have.add(n)
                rate = sent * 8 / 1e6 / max(time.monotonic() - started, 1e-6)
                print(f"  part {done}/{total} ({100 * done // total}%), {rate:.1f} Mbit/s", file=self.out, flush=True)
        out = self._call("POST", f"/upload/v1/{sid}/complete", {"rights_statement": rights})
        print(f"  stored and checked: footage {out['footage_id']}", file=self.out, flush=True)
        return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--url", required=True)
    ap.add_argument("--token-file", required=True)
    ap.add_argument("--channel", required=True)
    ap.add_argument("--rights", required=True, help="why you may use this footage")
    ap.add_argument("--max-mbps", type=float, default=0)
    ap.add_argument("files", nargs="+")
    a = ap.parse_args(argv)
    c = Client(a.url, pathlib.Path(a.token_file).read_text().strip(), a.max_mbps)
    bad = 0
    for f in a.files:
        try:
            c.send(pathlib.Path(f), a.channel, a.rights)
        except (Failed, OSError) as e:
            print(f"  FAILED: {e}", flush=True)
            bad += 1
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
