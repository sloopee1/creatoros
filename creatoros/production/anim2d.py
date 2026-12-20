"""A small rigged 2D animation renderer (local, free, deterministic).

A rig is a tree of bones. Each bone has a length, a drawn shape and a colour, and hangs off its parent
at an angle. A pose sets bone angles; a sequence moves between poses over the scene's time; a camera
pans and zooms; a mouth opens while the narration speaks a word (lip sync from word timings).

Scene definitions are data (a scene_set artefact). This renderer draws simple flat-shaded shapes; it is a
real renderer, not a fixture, but its look is basic. A better 2D renderer (for example a Spine or Moho
exporter on the home PC) would be another adapter behind the same step.
"""
from __future__ import annotations

import math
import subprocess

from PIL import Image, ImageDraw


class SceneError(ValueError):
    pass


def _ease(x):
    return x * x * (3 - 2 * x)


def _interp(keys, t, field, default):
    """keys: [{"t": 0..1, field: value}] sorted. Linear-with-ease between neighbours; holds at the ends."""
    ks = [k for k in keys if field in k]
    if not ks:
        return default
    if t <= ks[0]["t"]:
        return ks[0][field]
    for a, b in zip(ks, ks[1:]):
        if a["t"] <= t <= b["t"]:
            u = _ease((t - a["t"]) / max(b["t"] - a["t"], 1e-9))
            va, vb = a[field], b[field]
            if isinstance(va, (int, float)):
                return va + (vb - va) * u
            if isinstance(va, list):
                return [x + (y - x) * u for x, y in zip(va, vb)]
            return va if u < 0.5 else vb
    return ks[-1][field]


def check_scene(scenes: dict, name: str) -> dict:
    sc = (scenes.get("scenes") or {}).get(name)
    if sc is None:
        raise SceneError(f"2D scene '{name}' is not defined in the scene set")
    rigs = scenes.get("rigs", {})
    chars = scenes.get("characters", {})
    for c in sc.get("cast", []):
        ch = chars.get(c.get("character"))
        if ch is None:
            raise SceneError(f"scene '{name}': character '{c.get('character')}' is not defined")
        rig = rigs.get(ch.get("rig"))
        if rig is None:
            raise SceneError(f"character '{c['character']}': rig '{ch.get('rig')}' is not defined")
        bones = {b["name"] for b in rig["bones"]}
        for b in rig["bones"]:
            if b.get("parent") and b["parent"] not in bones:
                raise SceneError(f"rig '{ch['rig']}': bone '{b['name']}' hangs off unknown bone '{b['parent']}'")
        for pname, pose in rig.get("poses", {}).items():
            unknown = set(pose) - bones
            if unknown:
                raise SceneError(f"rig '{ch['rig']}': pose '{pname}' moves unknown bones {sorted(unknown)}")
    for k in sc.get("sequence", []):
        if not 0 <= k.get("t", -1) <= 1:
            raise SceneError(f"scene '{name}': sequence times run from 0 to 1")
        ch = chars.get(k.get("character"))
        if ch and k.get("pose") and k["pose"] not in rigs[ch["rig"]].get("poses", {}):
            raise SceneError(f"scene '{name}': pose '{k['pose']}' is not defined on rig '{ch['rig']}'")
    return sc


def _pose_angles(rig, seq, character, t):
    """Blend the poses the sequence names for this character at time t."""
    keys = [k for k in seq if k.get("character") == character and k.get("pose")]
    poses = rig.get("poses", {})
    if not keys:
        return dict(poses.get("rest", {}))
    keys = sorted(keys, key=lambda k: k["t"])
    if t <= keys[0]["t"]:
        return dict(poses[keys[0]["pose"]])
    for a, b in zip(keys, keys[1:]):
        if a["t"] <= t <= b["t"]:
            u = _ease((t - a["t"]) / max(b["t"] - a["t"], 1e-9))
            pa, pb = poses[a["pose"]], poses[b["pose"]]
            return {n: pa.get(n, 0) + (pb.get(n, 0) - pa.get(n, 0)) * u for n in set(pa) | set(pb)}
    return dict(poses[keys[-1]["pose"]])


def _bone_points(rig, angles, origin, scale):
    """World position and angle of every bone's start and end."""
    out = {}
    for b in rig["bones"]:                       # parents are listed before children
        if b.get("parent"):
            p = out[b["parent"]]
            start, base = p["end"], p["angle"]
        else:
            start, base = origin, -90.0          # the root points up
        ang = base + float(b.get("angle", 0)) + float(angles.get(b["name"], 0))
        L = b["length"] * scale
        end = (start[0] + L * math.cos(math.radians(ang)), start[1] + L * math.sin(math.radians(ang)))
        out[b["name"]] = {"start": start, "end": end, "angle": ang, "bone": b}
    return out


def render(scenes: dict, name: str, size, fps: int, seconds: float, out: str, *, words=None, background_image=None):
    sc = check_scene(scenes, name)
    w, h = size
    n = max(1, round(seconds * fps))
    bg = sc.get("background", {})
    base_bg = None
    if background_image:
        base_bg = Image.open(background_image).convert("RGB").resize((w, h))
    ff = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}",
                           "-r", str(fps), "-i", "-", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                           "-pix_fmt", "yuv420p", "-an", out], stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        for f in range(n):
            t_abs = f / fps
            t = f / max(n - 1, 1)
            im = base_bg.copy() if base_bg else Image.new("RGB", (w, h), tuple(bg.get("color", (30, 34, 48))))
            d = ImageDraw.Draw(im)
            if not base_bg and bg.get("ground"):
                d.rectangle((0, h * bg.get("ground_at", 0.8), w, h), fill=tuple(bg["ground"]))
            cam = sc.get("camera", [])
            zoom = float(_interp(cam, t, "zoom", 1.0))
            cx, cy = _interp(cam, t, "center", [0.5, 0.5])

            def to_px(x, y):
                return ((x - cx) * zoom * w + w / 2, (y - cy) * zoom * h + h / 2)
            for p in sc.get("props", []):
                x0, y0 = to_px(*p["at"])
                pw, ph = p["size"][0] * zoom * w, p["size"][1] * zoom * h
                box = (x0 - pw / 2, y0 - ph, x0 + pw / 2, y0)
                (d.ellipse if p.get("shape") == "ellipse" else d.rectangle)(box, fill=tuple(p.get("color", (120, 120, 120))))
            speaking = any(a <= t_abs <= b for _, a, b in (words or []))
            for c in sc.get("cast", []):
                ch = scenes["characters"][c["character"]]
                rig = scenes["rigs"][ch["rig"]]
                ang = _pose_angles(rig, sc.get("sequence", []), c["character"], t)
                at = _interp([{"t": 0, "at": c["at"]}] + [k for k in sc.get("sequence", []) if k.get("character") == c["character"]
                                                         and "at" in k], t, "at", c["at"])
                scale = ch.get("scale", 1.0) * zoom * h / 720
                pts = _bone_points(rig, ang, to_px(*at), scale)
                colours = ch.get("colours", {})
                for name_, p in pts.items():
                    b = p["bone"]
                    col = tuple(colours.get(name_, b.get("colour", (220, 200, 170))))
                    wd = max(2, b.get("width", 16) * scale)
                    if b.get("shape") == "circle":
                        r = b["length"] * scale / 2
                        mx, my = (p["start"][0] + p["end"][0]) / 2, (p["start"][1] + p["end"][1]) / 2
                        d.ellipse((mx - r, my - r, mx + r, my + r), fill=col)
                    else:
                        d.line([p["start"], p["end"]], fill=col, width=int(wd))
                        r = wd / 2
                        for q in (p["start"], p["end"]):
                            d.ellipse((q[0] - r, q[1] - r, q[0] + r, q[1] + r), fill=col)
                m = rig.get("mouth")
                if m and m.get("bone") in pts:
                    hb = pts[m["bone"]]
                    mx = (hb["start"][0] + hb["end"][0]) / 2 + m.get("offset", [0, 0])[0] * scale
                    my = (hb["start"][1] + hb["end"][1]) / 2 + m.get("offset", [0, 0])[1] * scale
                    open_ = speaking and sc.get("lip_sync", True) and (int(t_abs * 8) % 2 == 0)
                    mh = (8 if open_ else 2) * scale
                    d.ellipse((mx - 7 * scale, my - mh / 2, mx + 7 * scale, my + mh / 2), fill=(60, 20, 20))
            ff.stdin.write(im.tobytes())
        ff.stdin.close()
        if ff.wait() != 0:
            raise RuntimeError("ffmpeg failed: " + ff.stderr.read().decode()[-300:])
    finally:
        if ff.poll() is None:
            ff.kill()
    return {"frames": n, "seconds": round(n / fps, 4), "lip_sync": bool(words) and sc.get("lip_sync", True),
            "characters": [c["character"] for c in sc.get("cast", [])]}
