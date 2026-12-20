"""Run one registered production step on whatever machine holds the task.

The same function serves a remote worker (files move through signed links) and the local executor
(files come straight from the store). It never touches the database.
"""
from __future__ import annotations

import json
import os
import resource
import shutil
import tempfile
import time

from .ctx import Ctx, In
from .registry import STEPS, base_type, is_list, load_all


def run_step(payload: dict, fetch, put) -> dict:
    """payload: {step, version, config, item, inputs: {slot: ref | [ref]}, files: [sha]}.
    fetch(sha) -> local path; put(path) -> (sha, size). Returns {outputs: {...}, metrics: {...}}."""
    load_all()
    spec = STEPS.get(payload["step"])
    if spec is None:
        raise RuntimeError(f"step {payload['step']} is not registered on this worker")
    if spec.version != payload["version"]:
        raise RuntimeError(f"step {spec.id}: worker has version {spec.version}, task wants {payload['version']}")
    if payload.get("code") and payload["code"] != spec.code_hash:
        raise RuntimeError(f"step {spec.id}: this worker runs different code ({spec.code_hash}) from the control plane"
                           f" ({payload['code']}); update the worker")
    t0, r0 = time.monotonic(), _cpu()
    work = tempfile.mkdtemp(prefix="cos-step-")
    try:
        ins = {}
        for slot, ref in payload["inputs"].items():
            ins[slot] = [_in(r, fetch) for r in ref] if isinstance(ref, list) else _in(ref, fetch)
        files = {sha: fetch(sha) for sha in payload.get("files", [])}
        res = spec.handler(Ctx(ins, payload["config"], work, payload.get("item"), files))
        if set(res) != set(spec.outputs):
            raise RuntimeError(f"step {spec.id} returned {sorted(res)}, registered outputs are {sorted(spec.outputs)}")
        outputs, total = {}, 0
        for slot, o in res.items():
            atype = base_type(spec.outputs[slot])
            path = o.path
            if path is None:
                path = os.path.join(work, f"out-{slot}")
                with open(path, "w") as f:
                    if o.json is not None:
                        json.dump(o.json, f, sort_keys=True, separators=(",", ":"))
                    else:
                        f.write(o.text or "")
            sha, size = put(path)
            total += size
            outputs[slot] = {"type": atype, "sha": sha, "size": size, "media_type": _media(atype, path),
                             "meta": o.meta}
        a, c = resource.getrusage(resource.RUSAGE_SELF), resource.getrusage(resource.RUSAGE_CHILDREN)
        return {"outputs": outputs, "metrics": {"wall_ms": int((time.monotonic() - t0) * 1000),
                                                "cpu_ms": int((_cpu() - r0) * 1000), "output_bytes": total,
                                                "peak_rss_kb": max(a.ru_maxrss, c.ru_maxrss),   # process high-water mark
                                                "gpu_used": False}}   # no step uses a GPU yet
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _in(ref, fetch) -> In:
    return In(ref["type"], fetch(ref["sha"]), ref["sha"], ref.get("meta", {}))


def _cpu() -> float:
    a, b = resource.getrusage(resource.RUSAGE_SELF), resource.getrusage(resource.RUSAGE_CHILDREN)
    return a.ru_utime + a.ru_stime + b.ru_utime + b.ru_stime


def _media(atype, path) -> str:
    ext = os.path.splitext(path)[1].lower()
    return {".mp4": "video/mp4", ".wav": "audio/wav", ".png": "image/png", ".srt": "application/x-subrip"}.get(
        ext, "application/json" if atype not in ("script", "captions", "timeline") else "text/plain")


def is_list_slot(t: str) -> bool:
    return is_list(t)
