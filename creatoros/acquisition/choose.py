"""Eligibility and pairwise choice. Each comparison is settled by the first criterion on which two files differ, in a fixed
order, and stored with the facts behind it. There is no score."""
from __future__ import annotations

from .need import terms


def problems(spec: dict, f: dict) -> str:
    """Why this file cannot serve this beat, or ''. Every subject word must be in what the source says about the file."""
    have = set(terms(f["text"]))
    missing = [t for t in spec["subject"] if t not in have]
    if not spec["subject"] or missing:
        return "does not show: " + ", ".join(missing or ["anything named in the line"])
    if f["media"] == "image" and not spec["stills_ok"]:
        return "a still cannot replace spoken footage"
    w, h = int(f.get("width") or 0), int(f.get("height") or 0)
    if w and h:
        aw, ah = (int(x) for x in spec["aspect"].split(":"))
        if (w >= h) != (aw >= ah):
            return "wrong way up for this video"
        if max(w, h) < (640 if f["media"] == "video" else 1000):
            return f"too small ({w}x{h})"
    if f["media"] == "video":
        if f.get("seconds") and f["seconds"] < spec["seconds"] + 0.6:
            return f"too short ({f['seconds']:.1f} s, needs {spec['seconds'] + 0.6:.1f} s)"
        if f.get("seconds", 0) > 900:
            return "too long to be about one thing"
    return ""


CRITERIA = [  # (name, key; lower wins)
    ("not already used in this video", lambda s, f: f.get("used_here", 0)),
    ("already approved in the library", lambda s, f: 0 if f["source"] == "library" else 1),
    ("shows more of the scene asked for", lambda s, f: -len(set(s["scene"]) & set(terms(f["text"])))),
    ("not used on this channel before", lambda s, f: f.get("used_channel", 0)),
    ("moving picture where footage was asked for", lambda s, f: 0 if f["media"] == s["media"] else 1),
    ("full resolution", lambda s, f: 0 if max(f.get("width") or 0, f.get("height") or 0) >= 1280 or not f.get("width") else 1),
    ("fewer conditions on its licence", lambda s, f: (f.get("rights") or {}).get("strength", 0)),
    ("ranked higher by its source", lambda s, f: f.get("rank", 0)),
]


def better(spec, a, b) -> tuple[dict, dict, str, dict]:
    for name, key in CRITERIA:
        x, y = key(spec, a), key(spec, b)
        if x != y:
            w, l = (a, b) if x < y else (b, a)
            return w, l, name, {"winner": key(spec, w), "loser": key(spec, l)}
    return a, b, "equal on everything; the first found is kept", {}


def tournament(spec, files) -> tuple[dict, list]:
    best, log = files[0], []
    for f in files[1:]:
        w, l, why, ev = better(spec, best, f)
        log.append((w, l, why, ev))
        best = w
    return best, log
