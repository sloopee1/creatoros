"""Original case-file graphics for commentary videos: tally board, two-column argument, charge sheet, nameplate.

Drawn from the script's own words. No outside material and no model.
"""
from __future__ import annotations

from .registry import Treatment, renderer, treatment
from .render import font
from .steps_motion import _ease, _film

PAPER, INK, RED, DIM, DARK = (236, 228, 208), (28, 26, 24), (178, 24, 34), (140, 130, 112), (14, 14, 18)
KINDS = ("tally", "columns", "charge", "nameplate")


def _split(s):
    return [x.strip() for x in str(s or "").split("|") if x.strip()]


def _fade(c, bg, k):
    return tuple(int(b + (a - b) * k) for a, b in zip(c, bg))


def _fit(d, text, size, width, bold=True):
    f = font(size, bold)
    while size > 12 and d.textlength(text, font=f) > width:
        size -= 2
        f = font(size, bold)
    return f


def _sheet(im, d, w, h):
    d.rectangle((0, 0, w, h), fill=DARK)
    d.rectangle((w * .1 + h * .012, h * .09 + h * .012, w * .9 + h * .012, h * .93 + h * .012), fill=(4, 4, 6))
    d.rectangle((w * .1, h * .09, w * .9, h * .93), fill=PAPER)


def _tally(p, w, h, t, total):
    items, n = _split(p.get("items")), int(p.get("n", 0) or 0)
    if not items or not 1 <= n <= len(items):
        raise RuntimeError("a tally needs items and n between 1 and their number")
    k = 1.0 if p.get("all") else _ease((t - 0.15) / 0.3)

    def paint(im):
        from PIL import ImageDraw
        d = ImageDraw.Draw(im)
        _sheet(im, d, w, h)
        d.text((w * .15, h * .14), str(p.get("title") or "The case for Doakes").upper(), font=font(int(h * .05)), fill=RED)
        step = h * .66 / len(items)
        for i, x in enumerate(items):
            y = h * .25 + i * step
            on = i < n - 1 or (i == n - 1 and k > 0)
            a = k if i == n - 1 else 1.0
            s = step * .5
            d.rectangle((w * .15, y, w * .15 + s, y + s), outline=INK if on else DIM, width=max(2, h // 300))
            if on:
                x0, y0 = w * .15 + s * .18, y + s * .52
                mid, end = (w * .15 + s * .42, y + s * .8), (w * .15 + s * .95, y + s * .05)
                a1, a2 = min(1, a * 2), max(0, a * 2 - 1)
                lw = max(4, h // 110)
                d.line((x0, y0, x0 + (mid[0] - x0) * a1, y0 + (mid[1] - y0) * a1), fill=RED, width=lw)
                if a2 > 0:
                    d.line((mid[0], mid[1], mid[0] + (end[0] - mid[0]) * a2, mid[1] + (end[1] - mid[1]) * a2), fill=RED, width=lw)
                d.text((w * .15 + s * 1.7, y + s * .5), x, font=_fit(d, x, int(step * .52), w * .62), fill=_fade(INK, PAPER, a), anchor="lm")
    return round(k, 3), paint


def _columns(p, w, h, t, total):
    sides = [(p.get("left", ""), _split(p.get("litems"))), (p.get("right", ""), _split(p.get("ritems")))]
    if not all(s[1] for s in sides):
        raise RuntimeError("columns need litems and ritems")
    count = sum(len(s[1]) for s in sides)
    each = total * .8 / count
    ks = [_ease((t - i * each) / .35) for i in range(count)]

    def paint(im):
        from PIL import ImageDraw
        d = ImageDraw.Draw(im)
        _sheet(im, d, w, h)
        d.rectangle((w * .5 - 1, h * .16, w * .5 + 1, h * .86), fill=DIM)
        i = 0
        for c, (head, items) in enumerate(sides):
            x = w * (.14 if c == 0 else .535)
            hd = str(head).upper()
            d.text((x, h * .19), hd, font=_fit(d, hd, int(h * .05), w * .33), fill=INK if c == 0 else RED)
            for j, it in enumerate(items):
                k = ks[i]
                i += 1
                if k > 0:
                    d.text((x + (1 - k) * w * .01, h * (.34 + j * .15)), it, font=_fit(d, it, int(h * .054), w * .33, False), fill=_fade(INK, PAPER, k))
    return tuple(round(k, 3) for k in ks), paint


def _charge(p, w, h, t, total):
    stamp = str(p.get("stamp") or "")
    at = min(1.0, total * .3)
    k = _ease((t - at) / .16) if stamp else 0.0

    def paint(im):
        from PIL import Image, ImageDraw
        d = ImageDraw.Draw(im)
        _sheet(im, d, w, h)
        sub = str(p.get("sub") or "")
        d.text((w * .5, h * .22), sub, font=_fit(d, sub, int(h * .05), w * .7, False), fill=INK, anchor="mm")
        d.rectangle((w * .2, h * .29, w * .8, h * .29 + max(2, h // 360)), fill=DIM)
        d.text((w * .5, h * .38), "CHARGE", font=font(int(h * .045)), fill=DIM, anchor="mm")
        d.text((w * .5, h * .5), str(p.get("text") or ""), font=_fit(d, str(p.get("text") or ""), int(h * .15), w * .7), fill=INK, anchor="mm")
        d.text((w * .5, h * .63), "VERDICT", font=font(int(h * .045)), fill=DIM, anchor="mm")
        if k > 0:
            f = _fit(d, stamp, int(h * .13), w * .5)
            b = d.textbbox((0, 0), stamp, font=f)
            tw, th, pad = b[2] - b[0], b[3] - b[1], int(h * .035)
            lay = Image.new("RGBA", (tw + pad * 2, th + pad * 2), (0, 0, 0, 0))
            ld = ImageDraw.Draw(lay)
            ld.rectangle((3, 3, lay.width - 4, lay.height - 4), outline=(*RED, 235), width=max(5, h // 110))
            ld.text((pad - b[0], pad - b[1]), stamp, font=f, fill=(*RED, 235))
            z = 1.6 - .6 * k
            lay = lay.resize((int(lay.width * z), int(lay.height * z))).rotate(6, expand=True, resample=Image.BICUBIC)
            lay.putalpha(lay.getchannel("A").point(lambda v: int(v * min(1, k * 1.3))))
            im.paste(lay, (int(w * .5 - lay.width / 2), int(h * .79 - lay.height / 2)), lay)
    return round(k, 3), paint


def _nameplate(p, w, h, t, total):
    k = _ease(t / .9)
    glint = -0.2 + 1.4 * min(1.0, t / max(1.0, total * .8))
    g = round(glint * 48) / 48                    # the light moves in small steps, so frames repeat and render fast

    def paint(im):
        from PIL import Image, ImageDraw, ImageFilter
        d = ImageDraw.Draw(im)
        d.rectangle((0, 0, w, h), fill=(10, 8, 8))
        q = Image.new("L", (w // 8, h // 8), 0)
        ImageDraw.Draw(q).ellipse((w // 8 * .14, -h // 8 * .2, w // 8 * .86, h // 8 * 1.02), fill=int(120 * k))
        im.paste(Image.new("RGB", (w, h), (92, 66, 34)), (0, 0), q.filter(ImageFilter.GaussianBlur(h // 60)).resize((w, h)))
        d = ImageDraw.Draw(im)
        # an empty display stand, then its brass plate
        d.polygon(((w * .3, h * .5), (w * .7, h * .5), (w * .76, h * .6), (w * .24, h * .6)), fill=_fade((214, 204, 184), (10, 8, 8), .35 + .65 * k))
        d.rectangle((w * .24, h * .6, w * .76, h), fill=(34, 24, 20))
        x0, y0, x1, y1 = int(w * .3), int(h * .67), int(w * .7), int(h * .88)
        plate = Image.new("RGB", (x1 - x0, y1 - y0), (168, 128, 58))
        pd = ImageDraw.Draw(plate)
        for x in range(plate.width):
            v = max(0.0, 1 - abs(x / plate.width - g) / .16)
            pd.line((x, 0, x, plate.height), fill=tuple(min(255, int(c * (.72 + .28 * k) + 95 * v)) for c in (168, 128, 58)))
        pd.rectangle((6, 6, plate.width - 7, plate.height - 7), outline=(74, 52, 20), width=max(2, h // 300))
        for cx in (.04, .96):
            r = h * .008
            pd.ellipse((plate.width * cx - r, plate.height / 2 - r, plate.width * cx + r, plate.height / 2 + r), fill=(74, 52, 20))
        name, sub = str(p.get("text") or ""), str(p.get("sub") or "")
        pd.text((plate.width / 2, plate.height * .38), name, font=_fit(pd, name, int(h * .085), plate.width * .84), fill=(40, 27, 10), anchor="mm")
        pd.text((plate.width / 2, plate.height * .76), sub, font=_fit(pd, sub, int(h * .034), plate.width * .8), fill=(62, 43, 16), anchor="mm")
        im.paste(plate, (x0, y0))
    return (round(k, 2), g), paint


@renderer("case_graphic")
def r_case(spec, media, out, work):
    w, h = spec["size"]
    p = spec["params"]
    fn = {"tally": _tally, "columns": _columns, "charge": _charge, "nameplate": _nameplate}.get(p.get("kind"))
    if fn is None:
        raise RuntimeError(f"case_graphic kind must be one of {KINDS}")
    total = spec["frames"] / spec["fps"]
    _film(spec, out, lambda i: fn(p, w, h, i / spec["fps"], total))


for _t in [
    Treatment("case_graphic", "Case-file graphic under narration", (), "narration", ("none",), ("cut",), "narration_over", "case_graphic", "own_work", ("static_ok",)),
    Treatment("case_card", "Case-file graphic on its own", (), "fixed", ("none",), ("cut",), "silent", "case_graphic", "own_work", ("static_ok",), {"seconds": 1.4}),
]:
    treatment(_t)
