"""Worker runtime. Standard library only, and no database access by design.

A worker knows the control plane's address and its own token. It reports what the machine can
do, asks for a task it is able to run, keeps the lease alive while it works, and reports the
result. It runs only steps registered here.

    python -m creatoros.worker.runtime          (reads CREATOROS_URL and CREATOROS_WORKER_TOKEN)
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

STEPS = {}


def step(name):
    def register(fn):
        STEPS[name] = fn
        return fn
    return register


@step("echo")
def _echo(payload: dict) -> dict:
    return {"echo": payload}


@step("sleep_then_hash")
def _sleep_then_hash(payload: dict) -> dict:
    """A stand-in for real work: takes a while, then gives an answer that depends only on the input."""
    time.sleep(float(payload.get("seconds", 0)))
    return {"digest": hashlib.sha256(str(payload.get("text", "")).encode()).hexdigest()}


CURRENT = threading.local()   # the client and lease of the task being run, for steps that move files


@step("production")
def _production(payload: dict) -> dict:
    """Run one registered production step. Inputs arrive through signed links; outputs leave the same way."""
    from creatoros.production.execute import run_step   # needs the production libraries in this image
    client, ident = CURRENT.client, CURRENT.ident
    cache = os.environ.get("CREATOROS_CACHE_DIR", os.path.join(os.path.expanduser("~"), ".creatoros-cache"))
    os.makedirs(cache, exist_ok=True)
    urls = payload.get("urls", {})

    def fetch(sha):
        dest = os.path.join(cache, sha)
        if not os.path.exists(dest):
            url = urls.get(sha)
            if url is None:
                raise RuntimeError(f"no link for file {sha[:12]}")
            download(client.base + url if url.startswith("/") else url, dest, sha)
        return dest

    def put(path):
        h, n = hashlib.sha256(), 0
        with open(path, "rb") as f:
            while b := f.read(1 << 20):
                h.update(b)
                n += len(b)
        sha = h.hexdigest()
        r = client.post("/worker/v1/upload-url", {**ident, "sha": sha, "size": n})
        if not r.get("exists"):
            url = r["url"]
            upload(client.base + url if url.startswith("/") else url, path)
        return sha, n
    res = run_step(payload, fetch, put)
    res["worker"] = os.environ.get("CREATOROS_WORKER_NAME", platform.node())
    return res


def output_hash(result: dict) -> str:
    return hashlib.sha256(json.dumps(result, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


# -- files --------------------------------------------------------------------------------

def download(url: str, dest: str, expected_sha: str) -> int:
    """Fetch a file through a signed link and refuse it if its bytes do not match its hash."""
    h, n, tmp = hashlib.sha256(), 0, dest + ".part"
    with urllib.request.urlopen(url, timeout=60) as r, open(tmp, "wb") as f:
        while b := r.read(1 << 20):
            f.write(b)
            h.update(b)
            n += len(b)
    if h.hexdigest() != expected_sha:
        os.unlink(tmp)
        raise ValueError("downloaded file does not match its hash")
    os.replace(tmp, dest)
    return n


def upload(url: str, path: str) -> None:
    """Send a file through a signed upload link."""
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        # An explicit type: urllib otherwise labels the body as a web form, which S3 services reject.
        req = urllib.request.Request(url, data=f, method="PUT",
                                     headers={"Content-Length": str(size), "Content-Type": "application/octet-stream"})
        with urllib.request.urlopen(req, timeout=600) as r:
            r.read()


# -- start-up probe ---------------------------------------------------------------

def _cpu_limit() -> float:
    """Processor share the container may really use, not the host's core count."""
    try:
        quota, period = open("/sys/fs/cgroup/cpu.max").read().split()
        if quota != "max":
            return round(int(quota) / int(period), 2)
    except (OSError, ValueError):
        pass
    return float(os.cpu_count() or 1)


def _run(cmd: list[str], timeout: float = 20) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout + p.stderr)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)


def probe() -> tuple[dict, list[str]]:
    """What this machine can do, found by trying it. A card that cannot encode is not tagged as able to."""
    caps: dict = {"python": platform.python_version(), "platform": platform.platform(), "cpu_limit": _cpu_limit()}
    tags = ["cpu"]
    if shutil.which("ffmpeg"):
        code, out = _run(["ffmpeg", "-hide_banner", "-version"])
        caps["ffmpeg"] = out.splitlines()[0] if code == 0 and out else "present, version unreadable"
        tags.append("ffmpeg")
        code, out = _run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                          "testsrc2=size=1280x720:rate=30:duration=1", "-c:v", "h264_nvenc", "-f", "null", "-"])
        caps["card_encode"] = "works" if code == 0 else "not usable: " + out.strip().splitlines()[-1][:160] if out.strip() else "not usable"
        if code == 0:
            tags.append("nvenc")
    if shutil.which("nvidia-smi"):
        code, out = _run(["nvidia-smi", "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader"])
        if code == 0 and out.strip():
            caps["card"] = out.strip().splitlines()[0]
            tags.append("gpu")
    return caps, tags


# -- protocol -----------------------------------------------------------------------

class Client:
    def __init__(self, base_url: str, token: str):
        self.base, self.token = base_url.rstrip("/"), token

    def post(self, path: str, body: dict, timeout: float = 15) -> dict:
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode(), method="POST",
                                     headers={"Authorization": "Bearer " + self.token, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())


def run_one(client: Client, lease_seconds: float) -> str | None:
    """Lease and run one task. Returns the outcome, or None when there was nothing to do."""
    task = client.post("/worker/v1/lease", {"lease_seconds": lease_seconds})["task"]
    if task is None:
        return None
    ident = {"task_id": task["id"], "lease_token": task["lease_token"]}
    lost = threading.Event()
    finished = threading.Event()

    def keep_alive():
        while not finished.wait(lease_seconds / 3):
            try:
                if not client.post("/worker/v1/heartbeat", {**ident, "lease_seconds": lease_seconds})["alive"]:
                    lost.set()
                    return
            except (urllib.error.URLError, OSError):
                pass   # the control plane may be restarting; the lease decides, not this call

    threading.Thread(target=keep_alive, daemon=True).start()
    try:
        fn = STEPS.get(task["kind"])
        if fn is None:
            return client.post("/worker/v1/fail", {**ident, "error": f"step {task['kind']} is not registered"})["outcome"]
        CURRENT.client, CURRENT.ident = client, ident
        try:
            result = fn(task["payload"])
        except Exception as e:  # noqa: BLE001 - any failure of the step is reported, not hidden
            return client.post("/worker/v1/fail", {**ident, "error": f"{type(e).__name__}: {e}"})["outcome"]
        if lost.is_set():
            return "abandoned"
        return client.post("/worker/v1/complete", {**ident, "result": result, "output_hash": output_hash(result)})["outcome"]
    finally:
        finished.set()


def main() -> None:
    client = Client(os.environ["CREATOROS_URL"], os.environ["CREATOROS_WORKER_TOKEN"])
    lease_seconds = float(os.environ.get("CREATOROS_LEASE_SECONDS", "30"))
    idle_exit = float(os.environ.get("CREATOROS_IDLE_EXIT", "0"))      # 0 = run until stopped
    max_jobs = int(os.environ.get("CREATOROS_MAX_JOBS", "0"))           # 0 = no limit (burst workers set one)
    extra = [t for t in os.environ.get("CREATOROS_EXTRA_TAGS", "").split(",") if t]
    caps, tags = probe()
    tags = sorted(set(tags) | set(extra))
    done = 0
    hello = client.post("/worker/v1/hello", {"capabilities": caps, "tags": tags})
    print(f"worker {hello['name']} ready, tags {tags}", flush=True)
    last = time.time()
    while True:
        try:
            outcome = run_one(client, lease_seconds)
        except urllib.error.HTTPError as e:
            if e.code == 401:                     # token revoked: this worker has been shut down
                print("token revoked; shutting down", flush=True)
                return
            print(f"control plane refused: {e}", flush=True)
            outcome = None
        except (urllib.error.URLError, OSError) as e:
            print(f"control plane unreachable: {e}", flush=True)
            outcome = None
        if outcome is None:
            if idle_exit and time.time() - last > idle_exit:
                return
            time.sleep(0.3)
        else:
            print(f"task {outcome}", flush=True)
            last = time.time()
            done += 1
            if max_jobs and done >= max_jobs:
                print(f"reached its limit of {max_jobs} tasks; shutting down", flush=True)
                return


if __name__ == "__main__":
    sys.exit(main())
