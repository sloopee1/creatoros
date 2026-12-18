"""Narrated-documentary steps: source checking and generated visuals.

The documentary pipeline uses no downloaded footage. Its pictures are coded illustrations made here,
charts drawn from figures the script cites, typography, and (when the registry holds them) licensed
stock stills. Paid image or video generation sits behind the same step as another provider; with a
zero spending cap the engine refuses it before any call is made.
"""
from __future__ import annotations

import math
import random

from .ctx import Ctx, Out
from .registry import ConfigField, step
from .render import font

VISUAL_PROVIDERS = {
    "procedural": {"kind": "local_compute", "usd_per_run_estimate": "0", "basis": "own hardware"},
    "paid_image_api": {"kind": "paid_api", "usd_per_run_estimate": "0.04",
                       "basis": "estimate at list price for one image; not metered"},
}


@step("research.check", name="Check every claim has a source",
      description="Each narrated beat must cite at least one source id from the research record, and every cited "
                  "id must exist. Deterministic; a failure blocks the production for a person to fix.",
      inputs={"beats": "beats", "research": "research"}, outputs={"beats": "beats"},
      config={"require_sources": ConfigField(bool, True)}, expected_runtime_s=0.2,
      retry={"max_attempts": 1}, on_failure="block")
def s_research(ctx: Ctx):
    beats = ctx.inputs["beats"].json()
    res = ctx.inputs["research"].json()
    known = {s["id"]: s for s in res["sources"]}
    bad = []
    for b in beats["beats"]:
        if b["kind"] != "N":
            continue
        if ctx.config["require_sources"] and not b.get("sources"):
            bad.append(f"{b['id']} cites no source")
        for s in b.get("sources", []):
            if s not in known:
                bad.append(f"{b['id']} cites unknown source '{s}'")
    if bad:
        raise RuntimeError("unsourced or wrongly sourced lines: " + "; ".join(bad))
    for b in beats["beats"]:
        if b["treatment"] == "chart" and b.get("sources"):
            b["params"].setdefault("source_note", "Source: " + "; ".join(known[s]["title"] for s in b["sources"]))
    beats["sources"] = list(known.values())
    return {"beats": Out(json=beats)}


@step("visual.generate", name="Generate one visual",
      description="Makes the image for one generated-image beat. 'procedural' draws a coded illustration locally "
                  "(free, deterministic). Paid providers are refused while the spending cap is zero.",
      inputs={"beats": "beats"}, outputs={"image": "generated_visual"},
      config={"provider": ConfigField(str, "procedural", choices=tuple(VISUAL_PROVIDERS)),
              "width": ConfigField(int, 1920), "height": ConfigField(int, 1080)},
      expected_runtime_s=1.0, cost={"by_config": "provider", "options": VISUAL_PROVIDERS}, fan_out="beats", item_fields=("params",))
def s_visual(ctx: Ctx):
    if ctx.config["provider"] != "procedural":
        raise RuntimeError(f"visual provider {ctx.config['provider']} is not available")
    b = ctx.item
    scene = b["params"].get("scene", "sea")
    if scene not in SCENES:
        raise RuntimeError(f"beat {b['id']}: unknown scene '{scene}' (have {sorted(SCENES)})")
    out = ctx.out("visual.png")
    SCENES[scene](ctx.config["width"], ctx.config["height"], int(b["params"].get("seed", 1)), b["params"]).save(out)
    return {"image": Out(path=out, meta={"item": b["id"], "scene": scene, "provider": "procedural",
                                         "asset": f"generated:{b['id']}", "placeholder": False,
                                         "note": "coded illustration, own work"})}


# -- coded scenes (own work) ----------------------------------------------------------------------

def _sky(w, h, top, bottom):
    from PIL import Image
    im = Image.new("RGB", (w, h))
    px = im.load()
    for y in range(h):
        k = y / (h - 1)
        c = tuple(int(top[i] + (bottom[i] - top[i]) * k) for i in range(3))
        for x in range(w):
            px[x, y] = c
    return im


def _fast_sky(w, h, top, bottom):
    from PIL import Image
    col = Image.new("RGB", (1, h))
    for y in range(h):
        k = y / (h - 1)
        col.putpixel((0, y), tuple(int(top[i] + (bottom[i] - top[i]) * k) for i in range(3)))
    return col.resize((w, h))


def _waves(d, w, h, y0, rng, col):
    for row in range(14):
        y = y0 + row * (h - y0) / 14
        amp = 3 + row * 0.8
        pts = [(x, y + amp * math.sin(x / (40 + row * 6) + rng.random() * 6)) for x in range(0, w + 20, 20)]
        d.line(pts, fill=col, width=2 + row // 4)


def scene_lighthouse(w, h, seed, p):
    from PIL import ImageDraw
    rng = random.Random(seed)
    im = _fast_sky(w, h, (10, 14, 34), (40, 46, 78))
    d = ImageDraw.Draw(im, "RGBA")
    for _ in range(140):
        x, y = rng.random() * w, rng.random() * h * 0.55
        d.ellipse((x, y, x + 2, y + 2), fill=(230, 230, 255, rng.randint(80, 220)))
    sea = int(h * 0.68)
    d.rectangle((0, sea, w, h), fill=(12, 20, 38))
    _waves(d, w, h, sea, rng, (40, 60, 96, 160))
    cx = int(w * 0.64)
    d.polygon([(cx - 120, sea), (cx + 160, sea), (cx + 90, sea - 50), (cx - 70, sea - 40)], fill=(24, 24, 30))
    base, top = sea - 40, int(h * 0.22)
    d.polygon([(cx - 46, base), (cx + 46, base), (cx + 26, top), (cx - 26, top)], fill=(226, 220, 206))
    for k in range(3):
        y = base - (k + 1) * (base - top) / 4
        d.rectangle((cx - 40, y - 18, cx + 40, y), fill=(178, 32, 38))
    d.rectangle((cx - 34, top - 70, cx + 34, top), fill=(255, 236, 170))
    d.polygon([(cx - 44, top - 70), (cx + 44, top - 70), (cx, top - 120)], fill=(40, 40, 46))
    ang = float(p.get("beam", 200))
    for spread, alpha in ((14, 40), (8, 70), (4, 110)):
        a0, a1 = math.radians(ang - spread), math.radians(ang + spread)
        L = w * 1.2
        d.polygon([(cx, top - 35), (cx + L * math.cos(a0), top - 35 + L * math.sin(a0)),
                   (cx + L * math.cos(a1), top - 35 + L * math.sin(a1))], fill=(255, 240, 190, alpha))
    return im


def scene_lens(w, h, seed, p):
    """A cross-section of a stepped (Fresnel) lens next to a plain lens, drawn as a diagram."""
    from PIL import ImageDraw
    im = _fast_sky(w, h, (18, 22, 30), (28, 32, 42))
    d = ImageDraw.Draw(im, "RGBA")
    f = font(int(h * 0.04))
    cy = h // 2
    for ox, label, stepped in ((int(w * 0.28), "ordinary lens", False), (int(w * 0.68), "stepped lens", True)):
        if not stepped:
            d.ellipse((ox - 70, cy - 230, ox + 70, cy + 230), fill=(150, 200, 230, 150), outline=(200, 230, 250))
        else:
            for k in range(7):
                y0 = cy - 230 + k * 66
                d.polygon([(ox - 6, y0), (ox + 6 + (3 - abs(k - 3)) * 9, y0 + 33), (ox - 6, y0 + 66)],
                          fill=(150, 200, 230, 170), outline=(200, 230, 250))
        for k in range(-3, 4):
            y = cy + k * 60
            d.line((ox - 330, y, ox - 70 if not stepped else ox - 8, y), fill=(255, 226, 140, 200), width=3)
            d.line((ox + (70 if not stepped else 30), y, ox + 300, cy + k * 8), fill=(255, 226, 140, 200), width=3)
        tw = d.textlength(label, font=f)
        d.text((ox - tw / 2, cy + 270), label, font=f, fill=(230, 226, 214))
    return im


def scene_sea(w, h, seed, p):
    from PIL import ImageDraw
    rng = random.Random(seed)
    im = _fast_sky(w, h, (60, 84, 120), (180, 170, 150))
    d = ImageDraw.Draw(im, "RGBA")
    sea = int(h * 0.55)
    d.rectangle((0, sea, w, h), fill=(30, 52, 80))
    _waves(d, w, h, sea, rng, (120, 150, 180, 150))
    sx = int(w * (0.3 + 0.4 * rng.random()))
    d.polygon([(sx - 90, sea + 6), (sx + 90, sea + 6), (sx + 70, sea + 34), (sx - 70, sea + 34)], fill=(40, 30, 26))
    d.line((sx, sea + 6, sx, sea - 150), fill=(60, 50, 40), width=6)
    d.polygon([(sx + 4, sea - 145), (sx + 4, sea - 20), (sx + 80, sea - 30)], fill=(230, 222, 200))
    return im


def scene_coast(w, h, seed, p):
    """A schematic coastline with lighthouse markers."""
    from PIL import ImageDraw
    rng = random.Random(seed)
    im = _fast_sky(w, h, (26, 50, 74), (20, 40, 62))
    d = ImageDraw.Draw(im, "RGBA")
    pts, x = [], 0
    while x <= w:
        pts.append((x, int(h * 0.35 + 90 * math.sin(x / 210) + rng.randint(-20, 20))))
        x += 40
    d.polygon(pts + [(w, 0), (0, 0)], fill=(196, 182, 150))
    for i in range(5):
        px, py = pts[2 + i * (len(pts) // 6)]
        d.ellipse((px - 10, py - 10, px + 10, py + 10), fill=(255, 220, 120))
        d.ellipse((px - 60, py - 60, px + 60, py + 60), outline=(255, 220, 120, 120), width=3)
    return im


SCENES = {"lighthouse": scene_lighthouse, "lens": scene_lens, "sea": scene_sea, "coast": scene_coast}
