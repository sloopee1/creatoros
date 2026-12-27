"""Every frame of a video looked at once, by code: leftover frames, flashes and a streaming service's logo wipe.

Looking at samples misses these. A shot that runs two frames past its source's own cut shows another shot for a
twelfth of a second; a blue Paramount+ wipe is on screen for about a second between two samples.

What it finds: a few frames of another shot at the edge of a planned shot, flashes, near-black frames, and a wipe's blue.
What it cannot find: a slow dissolve into another shot (no hard change), and a logo in another colour. A person or the
stand-in still has to look for those. The limits were set on the finished December videos, drawn and filmed.
"""
from __future__ import annotations

import subprocess

import numpy as np

TW, TH = 48, 27
MIN_RUN = 8                    # a picture on screen for fewer frames than this reads as a flash
LOGO_SHARE = 0.015             # share of the picture in the wipe's blue
WIPE_LEAD, WIPE_TAIL = 0.95, 0.75      # the '+' is on screen this long before the blue, and gone this long after it starts


def thumbs(path: str, fps: float | None = None):
    """Each frame as a tiny colour picture, in order, from one pass over the file."""
    vf = (f"fps={fps}," if fps else "") + f"scale={TW}:{TH}:flags=area,format=rgb24"
    p = subprocess.Popen(["ffmpeg", "-v", "error", "-i", path, "-map", "0:v:0", "-vf", vf, *(() if fps else ("-fps_mode", "passthrough")),
                          "-f", "rawvideo", "-"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=1 << 20)
    try:
        n = TW * TH * 3
        while len(raw := p.stdout.read(n)) == n:
            yield np.frombuffer(raw, np.uint8).reshape(TH, TW, 3).astype(np.int16)
        err = p.stderr.read().decode(errors="replace")
        if p.wait():
            raise RuntimeError("the frames could not be read: " + err.strip()[-300:])
    finally:
        p.kill()
        p.stdout.close()
        p.stderr.close()
        p.wait()


def logo_share(f) -> float:
    r, g, b = f[..., 0], f[..., 1], f[..., 2]
    return float(((r < 45) & (abs(g - 98) < 32) & (b > 205)).mean())


def _logos(shares, gap: int, peak: float) -> list[list[int]]:
    """Stretches in the wipe's blue, as [first, one past the last], kept only when the blue fills at least `peak` of the
    picture at some point. A real wipe fills it (0.98 measured); a cartoon sky or sea stays far below."""
    return [[a, b] for a, b in _group([k for k, x in enumerate(shares) if x > LOGO_SHARE], gap) if max(shares[a:b]) >= peak]


def wipes(path: str, fps: float = 12.0) -> list[list[float]]:
    """The stretches of a source video that hold a streaming-logo wipe, in seconds, with the lead-in and the way out."""
    return [[round(max(0.0, a / fps - WIPE_LEAD), 3), round(max(a / fps + WIPE_TAIL, b / fps + 0.1), 3)]
            for a, b in _logos([logo_share(f) for f in thumbs(path, fps)], int(fps // 2), 0.4)]


def scan(path: str, segments=()) -> dict:
    """Look at every frame. `segments` are the planned shots of footage as (first frame, one past the last, id). Returns
    how many frames were looked at and what was found.

    leftover: the first or last few frames of a planned shot belong to another shot of its source, because the source
              cuts there. Judged against how much that shot moves by itself, so fast action is not mistaken for a cut.
    flash:    another picture for under MIN_RUN frames, after which the first one is back.
    inside:   other quick changes within a shot. Drawn action does this all the time, so they are counted, not failed."""
    diff, small, share, black, prev = [0.0], [], [], [], None
    for k, f in enumerate(thumbs(path)):
        share.append(logo_share(f))
        if f.mean() < 5:
            black.append(k)
        if prev is not None:
            diff.append(float(np.abs(f - prev).mean()))
        small.append(f.astype(np.uint8))
        prev = f
    n = len(small)
    if not n:
        raise RuntimeError("the video has no frames")
    far = lambda a, b: float(np.abs(small[a].astype(np.int16) - small[b]).mean())  # noqa: E731
    left = []
    for a, b, sid in segments:
        b = min(b, n)
        if b - a < MIN_RUN + 2:
            continue
        for c in range(a + 1, min(a + MIN_RUN, b)):                 # frames a..c-1 are the odd ones out
            rest = diff[c + 1:min(b, c + 13)]
            if len(rest) >= 3 and diff[c] > 11 and diff[c] > (1.6 if c - a <= 3 else 2.0) * max(rest):
                left.append({"frame": a, "frames": c - a, "kind": "leftover", "edge": "start", "segment": sid})
                break
        for c in range(max(a + 1, b - MIN_RUN + 1), b):             # frames c..b-1 are
            rest = diff[max(a + 1, c - 12):c]
            if len(rest) >= 3 and diff[c] > 11 and diff[c] > (1.6 if b - c <= 3 else 2.0) * max(rest):
                left.append({"frame": c, "frames": b - c, "kind": "leftover", "edge": "end", "segment": sid})
                break
    known = {x for a, b, _ in segments for x in (a, b)}
    cuts = [0] + [i for i in range(1, n) if diff[i] > 11 and diff[i] > 2.6 * float(np.median(diff[max(1, i - 4):i] + diff[i + 1:i + 5] or [0.0]))] + [n]
    flash, inside = [], 0
    for a, b in zip(cuts, cuts[1:]):
        if b - a >= MIN_RUN or a == 0 or b == n or a in known or b in known:
            continue
        if far(a - 1, b) < 8:
            flash.append({"frame": a, "frames": b - a, "kind": "flash"})
        else:
            inside += 1
    return {"frames": n, "found": sorted(left + flash, key=lambda x: x["frame"]), "inside": inside,
            "logo": _logos(share, 2, 0.18), "black": _group(black, 2)}


def _group(ks: list[int], gap: int) -> list[list[int]]:
    """Frame numbers as [first, one past the last] stretches; a gap of up to `gap` frames does not end one."""
    out: list[list[int]] = []
    for k in ks:
        if out and k - out[-1][1] <= gap:
            out[-1][1] = k + 1
        else:
            out.append([k, k + 1])
    return out
