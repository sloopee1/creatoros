"""Original motion graphics drawn from a line's own words and dates. No outside material and no model.

- kinetic_text      : the line's phrases arrive in turn, its key phrase in the accent colour
- timeline_graphic  : the dates a line names, on one axis, appearing in order
"""
from __future__ import annotations

import subprocess

from .registry import Treatment, renderer, treatment
from .render import encode_args, font

BG, FG, DIM, ACCENT = (14, 16, 22), (240, 232, 214), (120, 120, 130), (200, 242, 90)


def _film(spec, out, draw):
    """Draw every frame; frames that repeat the one before are sent again without redrawing."""
    from PIL import Image
    w, h = spec["size"]
    p = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", str(spec["fps"]), "-i", "-",
                          "-vf", "format=yuv420p", *encode_args(spec), out], stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    last_key, data = None, b""
    for i in range(spec["frames"]):
        key, fn = draw(i)
        if key != last_key:
            im = Image.new("RGB", (w, h), BG)
            fn(im)
            data, last_key = im.tobytes(), key
        p.stdin.write(data)
    p.stdin.close()
    err = p.stderr.read().decode()
    if p.wait() != 0:
        raise RuntimeError("ffmpeg failed: " + err[-400:])


def _ease(x):
    x = min(1.0, max(0.0, x))
    return 1 - (1 - x) ** 3


def _mix(c, k):
    return tuple(int(b + (a - b) * k) for a, b in zip(c, BG))


@renderer("kinetic_text")
def r_kinetic(spec, media, out, work):
    from PIL import Image, ImageDraw
    w, h = spec["size"]
    ph = [x for x in str(spec["params"].get("phrases", "")).split("|") if x.strip()]
    strong = str(spec["params"].get("strong", "")).lower()
    if not ph:
        raise RuntimeError("kinetic_text needs phrases")
    pages = [ph[i:i + 3] for i in range(0, len(ph), 3)]           # three phrases a page keeps the type large
    probe = ImageDraw.Draw(Image.new("RGB", (8, 8)))
    size = int(h * 0.115)
    while size > 14 and max(probe.textlength(x, font=font(size)) for x in ph) > w * 0.84:
        size -= 2
    f, lead = font(size), int(size * 1.42)
    each = max(1, int(spec["frames"] * 0.9 / len(ph)))            # the last tenth holds the finished page

    def draw(i):
        n = min(len(ph) - 1, i // each)
        page, k = pages[n // 3], _ease((i - n * each) / max(1, spec["fps"] * 0.28))
        upto = n % 3

        def paint(im):
            d = ImageDraw.Draw(im)
            y = (h - lead * len(page)) / 2
            for j, t in enumerate(page[:upto + 1]):
                a = k if j == upto else 1.0
                hot = strong and (t.lower().strip(" ,.;:") == strong)
                d.text((w * 0.08 + (1 - a) * w * 0.03, y + j * lead), t, font=f, fill=_mix(ACCENT if hot else FG, a))
            d.rectangle((w * 0.08, h * 0.9, w * 0.08 + w * 0.84 * (n + k) / len(ph), h * 0.9 + max(2, h // 240)), fill=DIM)
        return (n, round(k, 3)), paint
    _film(spec, out, draw)


@renderer("timeline_graphic")
def r_timeline(spec, media, out, work):
    from PIL import ImageDraw
    w, h = spec["size"]
    pts = [x.split("~", 1) for x in str(spec["params"].get("points", "")).split("|") if "~" in x]
    if len(pts) < 2:
        raise RuntimeError("timeline_graphic needs at least two dates")
    ys = [int(y) for y, _ in pts]
    lo, hi = min(ys), max(ys)
    xs = [w * 0.14 + (w * 0.72) * ((y - lo) / (hi - lo) if hi > lo else 0.5) for y in ys]
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    for a, b in zip(order, order[1:]):                            # keep labels apart when dates are close
        xs[b] = max(xs[b], xs[a] + w * 0.2)
    over = max(0, max(xs) - w * 0.88)
    xs = [x - over for x in xs]
    big, small = font(int(h * 0.08)), font(int(h * 0.036), bold=False)
    each = max(1, int(spec["frames"] * 0.8 / len(pts)))

    def draw(i):
        n = min(len(pts) - 1, i // each)
        k = _ease((i - n * each) / max(1, spec["fps"] * 0.5))

        def paint(im):
            d = ImageDraw.Draw(im)
            y = h * 0.52
            d.rectangle((w * 0.08, y - 1, w * 0.92, y + max(1, h // 360)), fill=DIM)
            for j in range(n + 1):
                a = k if j == n else 1.0
                col = ACCENT if j == n else FG
                r = h * 0.014 * a
                d.ellipse((xs[j] - r, y - r, xs[j] + r, y + r), fill=_mix(col, a))
                d.text((xs[j], y - h * 0.05), pts[j][0], font=big, fill=_mix(col, a), anchor="ms")
                line, yy = "", y + h * 0.05
                for word in pts[j][1].split() + [None]:
                    if word is None or d.textlength((line + " " + word).strip(), font=small) > w * 0.18:
                        d.text((xs[j], yy), line, font=small, fill=_mix(FG, a), anchor="ma")
                        yy, line = yy + h * 0.05, word or ""
                    else:
                        line = (line + " " + word).strip()
        return (n, round(k, 3)), paint
    _film(spec, out, draw)


for _t in [
    Treatment("kinetic_text", "The line's own words in motion", (), "narration", ("none",), ("cut",), "narration_over", "kinetic_text", "own_work", ("static_ok",)),
    Treatment("timeline_graphic", "The dates a line names, on one axis", (), "narration", ("none",), ("cut",), "narration_over", "timeline_graphic",
              "own_work", ("static_ok",)),
]:
    treatment(_t)
