"""A small 3D scene renderer in numpy (local, free, deterministic).

Meshes (cube, sphere, plane, cylinder) are built in code; objects carry a material and keyframed
position, rotation and scale; lights are directional or point; the camera has a position, a target, a
field of view and keyframes. Each triangle is rasterised with a depth buffer and Blinn-Phong shading at
its centre (flat shading), with supersampling for smoother edges.

It is a real renderer, but basic: no textures, shadows or reflections. Blender is the intended
production renderer for 3D; it is not installed in this workspace, so its adapter is defined and
refuses with that reason (see steps_methods.SCENE3D_RENDERERS).
"""
from __future__ import annotations

import math
import subprocess

import numpy as np


class SceneError(ValueError):
    pass


MESHES = ("cube", "sphere", "plane", "cylinder")


def mesh(kind: str, detail: int = 16):
    if kind == "cube":
        v = np.array([[x, y, z] for x in (-.5, .5) for y in (-.5, .5) for z in (-.5, .5)], float)
        f = [(0, 2, 3), (0, 3, 1), (4, 5, 7), (4, 7, 6), (0, 1, 5), (0, 5, 4), (2, 6, 7), (2, 7, 3), (0, 4, 6), (0, 6, 2),
             (1, 3, 7), (1, 7, 5)]
        return v, np.array(f)
    if kind == "plane":
        return np.array([[-.5, 0, -.5], [.5, 0, -.5], [.5, 0, .5], [-.5, 0, .5]], float), np.array([(0, 2, 1), (0, 3, 2)])
    if kind == "sphere":
        st, sl = detail, detail * 2
        v = [[math.sin(math.pi * i / st) * math.cos(2 * math.pi * j / sl), math.cos(math.pi * i / st),
              math.sin(math.pi * i / st) * math.sin(2 * math.pi * j / sl)] for i in range(st + 1) for j in range(sl)]
        f = []
        for i in range(st):
            for j in range(sl):
                a, b = i * sl + j, i * sl + (j + 1) % sl
                c, d = (i + 1) * sl + j, (i + 1) * sl + (j + 1) % sl
                f += [(a, c, b), (b, c, d)]
        return np.array(v) * 0.5, np.array(f)
    if kind == "cylinder":
        sl = detail * 2
        v = [[0.5 * math.cos(2 * math.pi * j / sl), y, 0.5 * math.sin(2 * math.pi * j / sl)] for y in (-.5, .5) for j in range(sl)]
        v += [[0, -.5, 0], [0, .5, 0]]
        f = []
        for j in range(sl):
            a, b, c, d = j, (j + 1) % sl, sl + j, sl + (j + 1) % sl
            f += [(a, c, b), (b, c, d), (2 * sl, a, b), (2 * sl + 1, d, c)]
        return np.array(v), np.array(f)
    raise SceneError(f"unknown mesh '{kind}'")


def _rot(deg):
    x, y, z = (math.radians(a) for a in deg)
    rx = np.array([[1, 0, 0], [0, math.cos(x), -math.sin(x)], [0, math.sin(x), math.cos(x)]])
    ry = np.array([[math.cos(y), 0, math.sin(y)], [0, 1, 0], [-math.sin(y), 0, math.cos(y)]])
    rz = np.array([[math.cos(z), -math.sin(z), 0], [math.sin(z), math.cos(z), 0], [0, 0, 1]])
    return rz @ ry @ rx


EASE = {"smooth": lambda u: u * u * (3 - 2 * u), "linear": lambda u: u}


def _key(obj, t, field, default, ease="smooth"):
    ks = [k for k in obj.get("keys", []) if field in k]
    base = obj.get(field, default)
    if not ks:
        return np.array(base, float)
    ks = sorted(ks, key=lambda k: k["t"])
    if t <= ks[0]["t"]:
        return np.array(ks[0][field], float)
    for a, b in zip(ks, ks[1:]):
        if a["t"] <= t <= b["t"]:
            u = EASE[ease]((t - a["t"]) / max(b["t"] - a["t"], 1e-9))
            return np.array(a[field], float) * (1 - u) + np.array(b[field], float) * u
    return np.array(ks[-1][field], float)


def check_scene(scenes: dict, name: str) -> dict:
    sc = (scenes.get("scenes3d") or {}).get(name)
    if sc is None:
        raise SceneError(f"3D scene '{name}' is not defined in the scene set")
    mats = sc.get("materials", {})
    if not sc.get("objects"):
        raise SceneError(f"3D scene '{name}' has no objects")
    for o in sc["objects"]:
        if o.get("mesh") not in MESHES:
            raise SceneError(f"3D scene '{name}': mesh '{o.get('mesh')}' is not one of {list(MESHES)}")
        if o.get("material") not in mats:
            raise SceneError(f"3D scene '{name}': material '{o.get('material')}' is not defined")
    if not sc.get("lights"):
        raise SceneError(f"3D scene '{name}' has no lights")
    for li in sc["lights"]:
        if li.get("type") not in ("directional", "point"):
            raise SceneError(f"3D scene '{name}': light type must be directional or point")
    if "camera" not in sc:
        raise SceneError(f"3D scene '{name}' has no camera")
    if sc.get("ease", "smooth") not in EASE:
        raise SceneError(f"3D scene '{name}': ease must be one of {list(EASE)}")
    return sc


def render(scenes: dict, name: str, size, fps: int, seconds: float, out: str) -> dict:
    sc = check_scene(scenes, name)
    w, h = size
    ss = int(sc.get("render", {}).get("ssaa", 2))
    W, H = w * ss, h * ss
    n = max(1, round(seconds * fps))
    bg = np.array(sc.get("background", [18, 20, 28]), float)
    meshes = {o["mesh"]: mesh(o["mesh"], int(sc.get("render", {}).get("detail", 12))) for o in sc["objects"]}
    cam = sc["camera"]
    ff = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}",
                           "-r", str(fps), "-i", "-", "-vf", f"scale={w}:{h}:flags=area,format=yuv420p", "-c:v", "libx264",
                           "-preset", "veryfast", "-crf", "20", "-an", out], stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    tris_drawn = 0
    try:
        for fi in range(n):
            t = fi / max(n - 1, 1)
            ez = sc.get("ease", "smooth")
            eye = _key(cam, t, "position", [0, 1, 4], ez)
            tgt = _key(cam, t, "target", [0, 0, 0], ez)
            fov = float(_key(cam, t, "fov", 45, ez))
            fwd = tgt - eye
            fwd /= np.linalg.norm(fwd)
            right = np.cross(fwd, [0, 1, 0])
            right /= np.linalg.norm(right) or 1
            up = np.cross(right, fwd)
            f = 1 / math.tan(math.radians(fov) / 2)
            img = np.empty((H, W, 3), float)
            img[:] = bg
            zbuf = np.full((H, W), np.inf)
            for o in sc["objects"]:
                v, faces = meshes[o["mesh"]]
                m = sc["materials"][o["material"]]
                R = _rot(_key(o, t, "rotation", [0, 0, 0], ez))
                wv = (v * _key(o, t, "scale", [1, 1, 1], ez)) @ R.T + _key(o, t, "position", [0, 0, 0], ez)
                rel = wv - eye
                cz = rel @ fwd
                cx, cy = rel @ right, rel @ up
                with np.errstate(divide="ignore", invalid="ignore"):
                    px = (cx * f / cz * (H / 2)) + W / 2
                    py = H / 2 - (cy * f / cz * (H / 2))
                col = np.array(m.get("color", [200, 200, 200]), float)
                for a, b, c in faces:
                    if min(cz[a], cz[b], cz[c]) <= 0.05:
                        continue
                    p0, p1, p2 = wv[a], wv[b], wv[c]
                    nrm = np.cross(p1 - p0, p2 - p0)
                    ln = np.linalg.norm(nrm)
                    if ln == 0:
                        continue
                    nrm /= ln
                    cen = (p0 + p1 + p2) / 3
                    view = eye - cen
                    view /= np.linalg.norm(view)
                    if nrm @ view < 0:
                        nrm = -nrm if o["mesh"] == "plane" else nrm
                        if o["mesh"] != "plane":
                            continue                     # back face
                    shade = np.full(3, m.get("ambient", 0.15)) * col
                    for li in sc["lights"]:
                        lc = np.array(li.get("color", [255, 255, 255]), float) / 255 * li.get("intensity", 1.0)
                        if li["type"] == "directional":
                            L = -np.array(li["direction"], float)
                            att = 1.0
                        else:
                            L = np.array(li["position"], float) - cen
                            dist = np.linalg.norm(L)
                            att = 1 / (1 + 0.09 * dist + 0.032 * dist * dist)
                        L /= np.linalg.norm(L)
                        diff = max(nrm @ L, 0) * m.get("diffuse", 0.8)
                        hv = L + view
                        hv /= np.linalg.norm(hv)
                        spec = max(nrm @ hv, 0) ** m.get("shininess", 16) * m.get("specular", 0.2)
                        shade += (col * diff + 255 * spec) * lc * att
                    shade = np.clip(shade, 0, 255)
                    xs, ys = np.array([px[a], px[b], px[c]]), np.array([py[a], py[b], py[c]])
                    x0, x1 = max(int(xs.min()), 0), min(int(xs.max()) + 1, W)
                    y0, y1 = max(int(ys.min()), 0), min(int(ys.max()) + 1, H)
                    if x0 >= x1 or y0 >= y1:
                        continue
                    gx, gy = np.meshgrid(np.arange(x0, x1) + 0.5, np.arange(y0, y1) + 0.5)
                    d = (ys[1] - ys[2]) * (xs[0] - xs[2]) + (xs[2] - xs[1]) * (ys[0] - ys[2])
                    if abs(d) < 1e-12:
                        continue
                    l0 = ((ys[1] - ys[2]) * (gx - xs[2]) + (xs[2] - xs[1]) * (gy - ys[2])) / d
                    l1 = ((ys[2] - ys[0]) * (gx - xs[2]) + (xs[0] - xs[2]) * (gy - ys[2])) / d
                    l2 = 1 - l0 - l1
                    inside = (l0 >= 0) & (l1 >= 0) & (l2 >= 0)
                    if not inside.any():
                        continue
                    z = l0 * cz[a] + l1 * cz[b] + l2 * cz[c]
                    zb = zbuf[y0:y1, x0:x1]
                    win = inside & (z < zb)
                    zb[win] = z[win]
                    img[y0:y1, x0:x1][win] = shade
                    tris_drawn += 1
            ff.stdin.write(img.astype(np.uint8).tobytes())
        ff.stdin.close()
        if ff.wait() != 0:
            raise RuntimeError("ffmpeg failed: " + ff.stderr.read().decode()[-300:])
    finally:
        if ff.poll() is None:
            ff.kill()
    return {"frames": n, "seconds": round(n / fps, 4), "objects": len(sc["objects"]), "lights": len(sc["lights"]),
            "triangles_drawn": tris_drawn, "renderer": "builtin_raster", "ssaa": ss}
