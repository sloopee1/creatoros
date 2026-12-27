"""The plain cut: every shot at its frames, with a slow push, dark scenes lifted and logos cropped. One piece for each line.

A piece is kept under a name made of everything that is in it, so changing one line paints that line and nothing else."""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import subprocess

import numpy as np

W, H, FPS = 1920, 1080, 24
VERSION = 1                    # raise it when the picture made here changes, so older pieces are not reused


def groups(base: list) -> list[list[dict]]:
    out = []
    for z in base:
        if out and out[-1][0]["id"] == z["id"]:
            out[-1].append(z)
        else:
            out.append([z])
    return out


def key(shots: list, crop: dict, files: dict, pictures: pathlib.Path) -> str:
    def what(z):
        if "src" in z:
            s = files[z["src"]].stat()
            return [z, crop.get(z["src"]), s.st_size, s.st_mtime_ns // 1_000_000_000]
        return [z, hashlib.sha256((pictures / z["img"]).read_bytes()).hexdigest()] if "img" in z else [z]
    return hashlib.sha256(json.dumps([VERSION, [what({k: v for k, v in z.items() if k != "id"}) for z in shots]], sort_keys=True).encode()).hexdigest()[:32]


def paint(shots: list, crop: dict, files: dict, pictures: pathlib.Path, out: pathlib.Path) -> None:
    import cv2
    cv2.setNumThreads(1)
    part = out.with_name(out.stem + ".part.mp4")
    e = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
                          "-vf", "scale=out_color_matrix=bt709", "-c:v", "libx264", "-preset", "veryfast", "-crf", "17", "-pix_fmt", "yuv420p", "-colorspace", "bt709",
                          "-color_primaries", "bt709", "-color_trc", "bt709", "-g", "48", "-threads", "1", "-video_track_timescale", str(FPS * 512), str(part)],
                         stdin=subprocess.PIPE)
    try:
        for z in shots:
            _shot(cv2, z, crop, files, pictures, e.stdin.write)
        e.stdin.close()
        if e.wait():
            raise RuntimeError("a piece of the cut could not be written")
    finally:
        if e.poll() is None:
            e.kill()
            e.wait()
    os.replace(part, out)


def _shot(cv2, z, crop, files, pictures, emit):
    n = z["n"]
    if "card" in z:
        emit(np.full((H, W, 3), (20, 18, 20), np.uint8).tobytes() * n)
        return
    lut = f = pr = None
    live = max(1, n - z.get("hold", 0) - z.get("skip", 0))                   # frames that move; the rest hold the last one
    if "img" in z:
        f = cv2.imdecode(np.frombuffer((pictures / z["img"]).read_bytes(), np.uint8), cv2.IMREAD_COLOR)
        if f.shape[:2] != (H, W):                   # a drawn card of another size sits whole on the dark ground
            k = min(W / f.shape[1], H / f.shape[0])
            q = cv2.resize(f, (round(f.shape[1] * k), round(f.shape[0] * k)), interpolation=cv2.INTER_AREA)
            g = np.full((H, W, 3), (20, 18, 20), np.uint8)
            y, x = (H - q.shape[0]) // 2, (W - q.shape[1]) // 2
            g[y:y + q.shape[0], x:x + q.shape[1]] = q
            f = g
    else:
        c = crop.get(z["src"])
        vf = (f"crop=iw*{c[2]}:ih*{c[2]}:iw*{c[0]}:ih*{c[1]}," if c else "") + f"scale={W}:{H}:flags=bicubic,fps={FPS}"
        a = max(0.0, z["a"] + z.get("skip", 0) / FPS - .004)          # a hair early, so rounding never loses the first frame
        pr = subprocess.Popen(["ffmpeg", "-v", "error", "-threads", "2", "-ss", f"{a:.4f}", "-t", f"{n / FPS + .4:.3f}", "-i", str(files[z["src"]]), "-an", "-sn", "-vf", vf,
                               "-frames:v", str(live), "-pix_fmt", "bgr24", "-f", "rawvideo", "-"], stdout=subprocess.PIPE, bufsize=1 << 24)
    try:
        for m in range(n):
            if pr and m < live:
                r = pr.stdout.read(W * H * 3)
                if len(r) == W * H * 3:
                    f = np.frombuffer(r, np.uint8).reshape(H, W, 3)
                elif f is None:
                    raise RuntimeError(f"the clip {z['src']} has no picture at {z['a']} seconds")
                if m == 0 and not crop.get(z["src"]) and z.get("lift", True):
                    y = f[::16, ::16].mean()
                    if y < 34:
                        lut = (255 * (np.arange(256) / 255) ** (.66 if y < 16 else .74 if y < 24 else .84)).astype(np.uint8)
            amount, p = (.012 if z["bite"] else .045), m / max(24, n)
            k = {"none": 1.0, "in": 1 + amount * p, "out": 1 + amount * p if z["bite"] else 1 + amount * (1 - p)}[z["push"]]
            g = f if k == 1 else cv2.warpAffine(f, np.float32([[k, 0, (1 - k) * W / 2], [0, k, (1 - k) * H * .45]]), (W, H), flags=cv2.INTER_LINEAR)
            emit((g if lut is None else cv2.LUT(g, lut)).tobytes())
    finally:
        if pr:
            pr.stdout.close()
            pr.kill()
            pr.wait()
