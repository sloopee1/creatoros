"""Kenji's look: clips in tilted paper frames, hand lettering, drawn icons and labels on a dotted dark ground, with a beat
under it. Every line is one or more scenes that the job describes; a scene's parts come in one after another, on a word
or by themselves. Painted one line at a time, so a change in one line paints that line and what moved after it."""
from __future__ import annotations

import functools
import hashlib
import json
import math
import os
import pathlib
import re
import subprocess

import numpy as np

from ..production import finish
from . import plan as P
from .job import JobError, find_phrase

W, H, FPS, SR = 1920, 1080, 24, 48000
VERSION = 1
FDIR = pathlib.Path(finish.FONTS)
FONTS = {"marker": "PermanentMarker-Regular.ttf", "hand": "PatrickHand-Regular.ttf", "block": "ArchivoBlack-Regular.ttf"}
COLOURS = {"ink": (21, 19, 31), "orange": (255, 122, 26), "peach": (255, 208, 168), "white": (255, 255, 255), "red": (229, 50, 45)}
INK, OR, PE, WH, RED = (COLOURS[k] for k in ("ink", "orange", "peach", "white", "red"))
MUSIC = ("main", "main2", "dark", "soft", "soft2", "none")


@functools.lru_cache(None)
def icons() -> dict:
    return json.loads((FDIR / "phosphor-fill.json").read_text())


# -- the plan -------------------------------------------------------------------------------------------

def build(job, ch, voice, sounds):
    """(everything the painter needs, the mixed voices)"""
    B = P.lengths(job, ch, voice)
    end = B[-1]["f1"]
    mix, shots, caps, chapters, talk, section, score = np.zeros((end * SR) // FPS + SR, np.float32), [], [], [], [], "", ""
    for b in B:
        x, i, t0, n = b["x"], b["id"], b["f0"] / FPS, b["f1"] - b["f0"]
        words, base = [], t0
        section, score = x.get("hud", section), x.get("score", score)
        if "card" in x:
            c = x["card"]
            chapters.append({"beat": i, "title": c["title"], "label": c.get("label", ""), "t": t0, "music": x.get("music", "")})
            section = x.get("hud", c["title"].upper())
            S = x.get("scenes") or [{"sweep": True, "elements": [{"text": c["title"].upper(), "x": 960, "y": 470, "size": 150, "colour": "red", "align": "centre", "width": 1700}]
                                     + ([{"label": c["label"], "x": 960, "y": 250, "align": "centre"}] if c.get("label") else [])}]
        elif "say" in x:
            y, words = voice[i]
            base, S = t0 + .05, x["scenes"]
            y = P.level(y, -19.0)
            mix[int(base * SR):int(base * SR) + len(y)] += y[:len(mix) - int(base * SR)]
            talk.append((base, base + len(y) / SR))
            for part in finish.split_caption([[w, base + a, base + e] for w, a, e in words]):
                caps.append({"w": [z[0] for z in part], "t": [z[1] for z in part], "end": part[-1][2], "kind": "say", "cap": 9e9})
        else:
            S = x["scenes"]
            y = sounds[i]
            mix[int(t0 * SR):int(t0 * SR) + len(y)] += y[:len(mix) - int(t0 * SR)]
            talk.append((t0, t0 + len(y) / SR))
            ws = finish.say_words("|".join(f"{w}@{a:.2f}-{e:.2f}" for w, a, e in x.get("captions") or []), n / FPS)
            for g in sorted({z[3] for z in ws}):
                for part in finish.split_caption([[w, t0 + a, t0 + e] for w, a, e, q in ws if q == g]):
                    caps.append({"w": [z[0] for z in part], "t": [z[1] for z in part], "end": part[-1][2], "kind": "show", "cap": b["f1"] / FPS})

        def at(phrase, after=0):
            k = find_phrase([w for w, _, _ in words], phrase, after)
            return k, base + words[k][1]
        starts, k = [], 0
        for j, s in enumerate(S):
            if s.get("on") and j:
                k, t = at(s["on"], k)
                starts.append(max(b["f0"], round((t - .06) * FPS)))
            else:
                starts.append(b["f0"] + (round(s["after"] * FPS) if j else 0))
        for j, s in enumerate(S):
            f0, f1 = starts[j], (starts[j + 1] if j + 1 < len(S) else b["f1"])
            if f1 - f0 < 2:
                continue
            els = []
            for q, e in enumerate(s["elements"]):
                e = dict(e)
                t = e.pop("after", None)
                if e.get("on") and words:
                    t = max(0.0, at(e.pop("on"))[1] - f0 / FPS - .04)
                e["t"] = t if t is not None else 0.0 if "clip" in e or "panel" in e else .06 + .07 * q
                els.append(e)
            shots.append({"line": i, "f0": f0, "f1": f1, "bg": s.get("background", "ink"), "sweep": bool(s.get("sweep")), "els": els, "section": str(section), "score": str(score), "k": j})
    caps.sort(key=lambda c: c["t"][0])
    for a, c in zip(caps, caps[1:] + [{"t": [end / FPS]}]):
        a["off"] = min(a["end"] + .35, c["t"][0], a["cap"])
    lay = {"n": end, "shots": shots, "caps": caps, "chapters": chapters, "talk": talk, "credit": job.get("credit", ""), "notice": job.get("notice", "")}
    return lay, mix[:end * SR // FPS]


def pieces(lay: dict) -> list[list[dict]]:
    out = []
    for s in lay["shots"]:
        if out and out[-1][0]["line"] == s["line"]:
            out[-1].append(s)
        else:
            out.append([s])
    return out


def _caps(lay, piece):
    a, b = piece[0]["f0"] / FPS, piece[-1]["f1"] / FPS
    return [c for c in lay["caps"] if c["t"][0] - .05 < b and c["off"] > a]


def key(lay, piece, files, pictures) -> str:
    src = {}
    for s in piece:
        for e in s["els"]:
            if "clip" in e:
                st = files[e["clip"]].stat()
                src[e["clip"]] = [st.st_size, st.st_mtime_ns // 1_000_000_000]
            elif "picture" in e:
                src[e["picture"]] = hashlib.sha256((pictures / e["picture"]).read_bytes()).hexdigest()
    return hashlib.sha256(json.dumps([VERSION, piece, _caps(lay, piece), src, lay["credit"], lay["notice"] if piece[0]["f0"] < 9 * FPS else ""], sort_keys=True).encode()).hexdigest()[:32]


# -- drawing --------------------------------------------------------------------------------------------

@functools.lru_cache(None)
def font(name, size):
    from PIL import ImageFont
    return ImageFont.truetype(str(FDIR / FONTS.get(name, name)), size)


def _sprite(im):
    a = np.array(im).astype(np.uint16)
    al = a[..., 3:4]
    return np.dstack([(a[..., :3] * al // 255)[..., ::-1], al]).astype(np.uint8)


def _shadow(im, off=8, op=150, blur=6, pad=24):
    from PIL import Image, ImageFilter
    w, h = im.size
    o = Image.new("RGBA", (w + 2 * pad, h + 2 * pad), (0, 0, 0, 0))
    m = Image.new("L", o.size, 0)
    m.paste(im.split()[3].point(lambda v: v * op // 255), (pad + off, pad + off))
    s = Image.new("RGBA", o.size, (0, 0, 0, 0))
    s.putalpha(m.filter(ImageFilter.GaussianBlur(blur)))
    o.alpha_composite(s)
    o.alpha_composite(im, (pad, pad))
    return o


def _rough(im, amount=2.0, seed=1):
    """A hand-cut edge."""
    import cv2
    from PIL import Image
    a = np.array(im)
    h, w = a.shape[:2]
    r = np.random.default_rng(seed)
    q = lambda: cv2.resize(r.normal(0, 1, (max(2, h // 14), max(2, w // 14))).astype(np.float32), (w, h), interpolation=cv2.INTER_CUBIC) * amount  # noqa: E731
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    return Image.fromarray(cv2.remap(a, xx + q(), yy + q(), cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT))


@functools.lru_cache(400)
def text(t, size, colour, highlight, name, width, align):
    """*words* are in the highlight colour, and / starts a new line."""
    from PIL import Image, ImageDraw
    f = font(name, size)
    sp, L, on = f.getlength(" ") * (1.15 if name == "marker" else 1.0), [], False
    for para in t.split("/"):
        cur, cw = [], 0.0
        for tk in para.split():
            st = on
            if tk.startswith("*"):
                st = on = True
                tk = tk[1:]
            m = re.match(r"(.*?)\*([.,?!:]*)$", tk)
            if m:
                tk = m[1] + m[2]
            x = f.getlength(tk)
            if cur and cw + sp + x > width:
                L.append((cur, cw))
                cur, cw = [], 0.0
            cw += x + (sp if cur else 0)
            cur.append((tk, st))
            if m:
                on = False
        L.append((cur, cw))
    lh, ww = int(size * 1.12), int(max(c for _, c in L)) + 40
    im = Image.new("RGBA", (ww, lh * len(L) + int(size * .45)), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    for k, (line, cw) in enumerate(L):
        x = 20 if align == "left" else (ww - cw) / 2
        for tk, st in line:
            d.text((x, k * lh + 4), tk, font=f, fill=COLOURS[highlight if st else colour])
            x += f.getlength(tk) + sp
    return _sprite(_shadow(_rough(im, 1.1, len(t)) if name == "marker" else im, 5, 170, 3, 16))


@functools.lru_cache(400)
def pill(t, back, fore, size, px=22, py=10, wide=0):
    from PIL import Image, ImageDraw
    f = font("block", size)
    w, h = max(wide, int(f.getlength(t)) + 2 * px), int(size * 1.25) + 2 * py
    im = Image.new("RGBA", (w + 12, h + 12), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((6, 6, w + 5, h + 5), 9, fill=back + (255,))
    d.text((6 + w / 2, 6 + h / 2), t, font=f, fill=fore, anchor="mm")
    return _sprite(_shadow(_rough(im, 1.0, 3 + len(t)), 5, 160, 3, 14))


@functools.lru_cache(200)
def icon(name, size, colour, back):
    from PIL import Image, ImageDraw, ImageFilter
    p = 20
    big = Image.new("L", (size + 2 * p + 14,) * 2, 0)
    ImageDraw.Draw(big).text((p + size / 2, p + size / 2), chr(icons()[name]), font=font("Phosphor-Fill.ttf", size), fill=255, anchor="mm")
    ol = big.filter(ImageFilter.MaxFilter(15))
    o = Image.new("RGBA", big.size, (0, 0, 0, 0))
    for c, m, at in ((back, ol, (12, 10)), (INK, ol, (0, 0)), (colour, big, (0, 0))):
        o.paste(Image.new("RGBA", big.size, c + (255,)), at, m)
    return _sprite(_shadow(_rough(o, 1.2, len(name)), 6, 130, 5, 18))


@functools.lru_cache(60)
def stamp(t, colour, size):
    from PIL import Image, ImageDraw
    f = font("marker", size)
    w, h = int(f.getlength(t)) + 80, int(size * 1.35) + 30
    im = Image.new("RGBA", (w + 20, h + 20), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((10, 10, w + 9, h + 9), 14, fill=INK + (225,), outline=colour + (255,), width=10)
    d.text((10 + w / 2, 10 + h / 2), t, font=f, fill=colour, anchor="mm")
    return _sprite(_rough(im, 2, 5))


@functools.lru_cache(40)
def panel(w, h):
    from PIL import Image, ImageDraw
    im = Image.new("RGBA", (w + 16, h + 16), (0, 0, 0, 0))
    ImageDraw.Draw(im).rounded_rectangle((8, 8, w + 7, h + 7), 16, fill=(34, 31, 48, 255), outline=OR + (255,), width=5)
    return _sprite(_shadow(_rough(im, 2, 1), 10, 150, 8))


@functools.lru_cache(40)
def frame(w, h, credit):
    """The paper frame a clip sits in; its picture goes in at (37, 37)."""
    from PIL import Image, ImageDraw
    im = Image.new("RGBA", (w + 26, h + 56), PE + (255,))
    ImageDraw.Draw(im).text((16, h + 27), credit, font=font("hand", 24), fill=(90, 70, 60))
    return _sprite(_shadow(im, 14, 190, 12))


@functools.lru_cache(4)
def ground(kind):
    base, dot, k = {"ink": (INK, OR, .2), "red": ((168, 26, 30), (20, 12, 20), .32), "orange": (OR, (120, 40, 0), .22)}[kind]
    yy, xx = np.mgrid[0:H + 160, 0:W + 160].astype(np.float32)
    u, v, p = (xx + yy) / math.sqrt(2), (xx - yy) / math.sqrt(2), 40.0
    r = np.hypot((u % p) - p / 2, (v % p) - p / 2)
    g = np.clip(1.05 - np.hypot((xx - W * .5) / W, (yy - H * .45) / H) * 1.35, 0, 1)
    m = np.clip(2.2 + 6.6 * (1 - g) - r + .5, 0, 1)[..., None] * k
    dc = np.array(dot, np.float32)
    o = (np.array(base, np.float32)[None, None] + 12 * g[..., None] * (dc / 255)) * (1 - m) + dc * m
    o += np.random.default_rng(3).normal(0, 1.6, o.shape[:2])[..., None]
    return np.clip(o, 0, 255).astype(np.uint8)[..., ::-1].copy()


@functools.lru_cache(300)
def _caption(words, now, show):
    from PIL import Image, ImageDraw
    f = font("block", 46)
    sw = f.getlength(" ")
    im = Image.new("RGBA", (int(sum(map(f.getlength, words)) + sw * (len(words) - 1)) + 80, 96), (0, 0, 0, 0))
    d, x = ImageDraw.Draw(im), 40.0
    d.rounded_rectangle((4, 6, im.width - 5, 89), 14, fill=INK + (215,))
    for j, w in enumerate(words):
        d.text((x, 46), w, font=f, fill=OR if j == now else PE if show else WH, anchor="lm", stroke_width=3, stroke_fill=INK)
        x += f.getlength(w) + sw
    return _sprite(im)


def blit(cv2, dst, sp, cx, cy, sc=1.0, rot=0.0, al=1.0):
    h, w = sp.shape[:2]
    if sc == 1 and rot == 0:
        x0, y0, bw, bh, g = round(cx - w / 2), round(cy - h / 2), w, h, sp
    else:
        r = math.radians(rot)
        c, s = math.cos(r) * sc, math.sin(r) * sc
        bw, bh = int(abs(w * c) + abs(h * s)) + 4, int(abs(w * s) + abs(h * c)) + 4
        x0, y0 = math.floor(cx - bw / 2), math.floor(cy - bh / 2)
        g = cv2.warpAffine(sp, np.float32([[c, -s, cx - x0 - (c * w - s * h) / 2], [s, c, cy - y0 - (s * w + c * h) / 2]]), (bw, bh), flags=cv2.INTER_LINEAR)
    X0, Y0, X1, Y1 = max(0, x0), max(0, y0), min(W, x0 + bw), min(H, y0 + bh)
    if X1 <= X0 or Y1 <= Y0:
        return
    g = g[Y0 - y0:Y1 - y0, X0 - x0:X1 - x0]
    if al < 1:
        g = cv2.convertScaleAbs(g, alpha=al)
    d = dst[Y0:Y1, X0:X1]
    cv2.add(cv2.multiply(d, cv2.cvtColor(cv2.subtract(255, g[..., 3]), cv2.COLOR_GRAY2BGR), scale=1 / 255), g[..., :3], dst=d)


class Clip:
    def __init__(self, path, start, stop, frames, width, box):
        import cv2
        c = cv2.VideoCapture(str(path))
        sw, sh = c.get(cv2.CAP_PROP_FRAME_WIDTH) or 608, c.get(cv2.CAP_PROP_FRAME_HEIGHT) or 1080
        c.release()
        y0, y1 = box
        self.w, self.h = width // 2 * 2, int(width * (y1 - y0) * sh / sw) // 2 * 2
        self.last = 10 ** 9 if stop is None else max(0, round((stop - start) * FPS) - 1)
        self.p = subprocess.Popen(["ffmpeg", "-v", "error", "-threads", "1", "-ss", f"{start + .002:.4f}", "-i", str(path), "-an", "-vf",
                                   f"fps={FPS},crop=iw:ih*{y1 - y0}:0:ih*{y0},scale={self.w}:{self.h}:flags=bicubic", "-frames:v", str(frames + 1),
                                   "-pix_fmt", "bgr24", "-f", "rawvideo", "-"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=1 << 22)
        self.f, self.i = None, -1

    def at(self, i):
        while self.i < min(i, self.last):
            r = self.p.stdout.read(self.w * self.h * 3)
            self.i += 1
            if len(r) == self.w * self.h * 3:
                self.f = np.frombuffer(r, np.uint8).reshape(self.h, self.w, 3)
        if self.f is None:
            raise JobError("a clip in a scene has no picture where the job starts it")
        return self.f

    def close(self):
        self.p.stdout.close()
        self.p.kill()
        self.p.wait()


back = lambda x: 1 + 2.2 * (x - 1) ** 3 + 1.2 * (x - 1) ** 2 if x < 1 else 1.0  # noqa: E731
ease = lambda x: 1 - (1 - min(1, max(0, x))) ** 3  # noqa: E731


def _element(e, s, q, n, files, pictures, credit):
    z = {"t": e["t"], "x": e.get("x", 960), "y": e.get("y", 430), "rot": e.get("turn", 0), "enter": "pop", "kind": ""}
    col = lambda k, d: COLOURS[e.get(k, d)]  # noqa: E731
    left = e.get("align", "left" if ("text" in e or "label" in e) else "centre") == "left"
    if "clip" in e:
        z["clip"] = Clip(files[e["clip"]], e["from"], e.get("to"), n, e.get("width", 530), e.get("box", [0, 1]))
        z["sp"], z["enter"], z["kind"] = frame(z["clip"].w, z["clip"].h, credit).copy(), "slide" if s["k"] % 2 else "up", "clip"
        if e.get("tag"):
            low = e.get("tag_at", .75)
            z["tag"] = (pill(e["tag"], OR, INK, 32, 20, 13, int(z["clip"].w * .8)), (low - .5) * z["clip"].h)
    elif "text" in e:
        size = e.get("size", 104)
        z["sp"], z["kind"] = text(e["text"], size, e.get("colour", "white" if s["bg"] != "orange" else "ink"), e.get("highlight", {"orange": "white", "red": "peach"}.get(s["bg"], "orange")),
                                  e.get("font", "marker"), e.get("width", 960), "left" if left else "centre"), "text"
        if left:
            z["x"] += z["sp"].shape[1] / 2 - 36
    elif "label" in e:
        b = col("colour", "ink" if s["bg"] == "orange" else "orange")
        z["sp"], z["rot"] = pill(e["label"], b, OR if b == INK else INK, e.get("size", 36)), z["rot"] or -1.5
        if left:
            z["x"] += z["sp"].shape[1] / 2 - 14
    elif "icon" in e:
        z["sp"], z["kind"] = icon(e["icon"], e.get("size", 240), col("colour", "peach"), RED if s["bg"] == "orange" else OR), "icon"
        z["rot"] = e.get("turn", -5)
    elif "stamp" in e:
        z["sp"], z["enter"], z["rot"] = stamp(e["stamp"], col("colour", "red"), e.get("size", 110)), "stamp", e.get("turn", -7)
    elif "panel" in e:
        z["sp"] = panel(*map(int, e["panel"]))
    else:
        from PIL import Image
        im = Image.open(pictures / e["picture"]).convert("RGBA")
        h = int(e.get("height", 480))
        z["sp"], z["kind"] = _sprite(_shadow(im.resize((max(1, round(im.width * h / im.height)), h), Image.LANCZOS))), "icon"
    return z


def frames(lay, piece, files, pictures, emit, want=None):
    """emit(frame number, picture) for each frame of one line."""
    import cv2
    cv2.setNumThreads(1)
    caps = _caps(lay, piece)
    for s in piece:
        n, D = s["f1"] - s["f0"], []
        try:
            for q, e in enumerate(s["els"]):
                D.append(_element(e, s, q, n, files, pictures, lay["credit"]))
            for m in range(n):
                i, T = s["f0"] + m, m / FPS
                for z in D:
                    if "clip" in z and T >= z["t"]:
                        fr = z["clip"].at(m - round(z["t"] * FPS))
                        z["sp"][37:37 + z["clip"].h, 37:37 + z["clip"].w, :3] = z["now"] = fr
                if want is not None and i not in want:
                    continue
                if s["bg"] == "blur" and any("now" in z for z in D):
                    fr = next(z["now"] for z in D if "now" in z)
                    b = cv2.GaussianBlur(cv2.resize(fr, (24, 34), interpolation=cv2.INTER_AREA)[8:24], (0, 0), 2.0)
                    c = cv2.addWeighted(cv2.resize(b, (W, H), interpolation=cv2.INTER_CUBIC), .42, ground("ink")[80:80 + H, 80:80 + W], .62, 0)
                else:
                    g = ground("ink" if s["bg"] == "blur" else s["bg"])
                    y, x = 80 - int(40 * math.sin(i / 170)), 80 - int(40 * math.cos(i / 210))
                    c = g[y:y + H, x:x + W].copy()
                for z in D:
                    if T >= z["t"]:
                        _place(cv2, c, z, T)
                if s["section"]:
                    g = pill(s["section"], (60, 56, 82), PE, 24, 16, 7)
                    blit(cv2, c, g, 30 + g.shape[1] / 2, 1036)
                if s["score"]:
                    g = pill(s["score"], (60, 56, 82), PE, 24, 16, 7)
                    blit(cv2, c, g, W - 30 - g.shape[1] / 2, 1036)
                if lay["notice"] and i < 9 * FPS and not s["section"]:
                    g = pill(lay["notice"], (60, 56, 82), PE, 24, 16, 7)
                    blit(cv2, c, g, 30 + g.shape[1] / 2, 1036)
                t = i / FPS
                cp = next((z for z in caps if z["t"][0] - .05 <= t < z["off"]), None)
                if cp:
                    blit(cv2, c, _caption(tuple(cp["w"]), max(0, sum(v <= t + .03 for v in cp["t"]) - 1), cp["kind"] == "show"), 960, 965)
                if s["sweep"] and m < 9:
                    x = int(-900 + m / 8 * 3600)
                    cv2.fillPoly(c, [np.int32([[x - 700, H], [x - 300, 0], [x + 260, 0], [x - 140, H]])], OR[::-1], cv2.LINE_AA)
                    cv2.fillPoly(c, [np.int32([[x - 880, H], [x - 480, 0], [x - 330, 0], [x - 730, H]])], RED[::-1], cv2.LINE_AA)
                emit(i, c)
        finally:
            for z in D:
                if "clip" in z:
                    z["clip"].close()


def _place(cv2, c, z, T):
    u = T - z["t"]
    p, sc, dx, dy, al, rot = min(1, u / .24), 1.0, 0.0, 0.0, 1.0, z["rot"]
    if z["enter"] == "pop":
        sc, al = (.55 + .45 * back(p) if p < 1 else 1.0), min(1, p * 2.5)
    elif z["enter"] == "up":
        dy, rot = (1 - ease(p)) * 420, rot + (1 - ease(p)) * 7
    elif z["enter"] == "slide":
        dx, rot = (1 - ease(p)) * (-500 if z["x"] < 960 else 500), rot - (1 - ease(p)) * 6
    elif z["enter"] == "stamp":
        al = min(1, u / .12)
        sc = 1 + 1.1 * (1 - al)
    x, y = z["x"] + dx, z["y"] + dy
    if z["kind"] == "clip":
        sc, rot, y = 1 + .035 * min(1, T / 4), rot + .35 * math.sin(T * .8 + z["x"]), y + 4 * math.sin(T * 1.1)
    elif z["kind"] == "icon":
        rot, y = rot + 2.2 * math.sin(T * 2.1 + z["x"] * .01), y + 5 * math.sin(T * 1.7 + z["x"] * .02)
    elif z["kind"] == "text" and p >= 1:
        sc = 1 + .012 * min(1, T / 4)
    blit(cv2, c, z["sp"], x, y, sc, rot, al)
    if "tag" in z:
        r, o = math.radians(rot), z["tag"][1]
        blit(cv2, c, z["tag"][0], x - math.sin(r) * o, y - 15 + math.cos(r) * o, 1, rot + 1.5)


def paint(lay, piece, files, pictures, out: pathlib.Path) -> None:
    part = out.with_name(out.stem + ".part.mp4")
    e = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-", "-vf",
                          "scale=out_color_matrix=bt709:out_range=tv", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-maxrate", "9M", "-bufsize", "18M",
                          "-pix_fmt", "yuv420p", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-g", "48", "-threads", "1",
                          "-video_track_timescale", str(FPS * 512), str(part)], stdin=subprocess.PIPE)
    try:
        frames(lay, piece, files, pictures, lambda i, f: e.stdin.write(f.tobytes()))
        e.stdin.close()
        if e.wait():
            raise RuntimeError("a scene could not be written")
    finally:
        if e.poll() is None:
            e.kill()
            e.wait()
    os.replace(part, out)


# -- sound: an original beat at 92 a minute, made here from sine waves and seeded noise -----------------------

def _filter(x, f, high=False):
    s, q = np.fft.rfft(x), np.fft.rfftfreq(len(x), 1 / SR)
    r = (np.maximum(q, 1e-3) / f) ** 4
    return np.fft.irfft(s * np.sqrt(r / (1 + r) if high else 1 / (1 + r)), len(x))


def bed(lay: dict, seed: int = 7) -> np.ndarray:
    n, bt = lay["n"] * SR // FPS, 60 / 92
    rng, bar, out = np.random.default_rng(seed), 4 * bt, np.zeros((n, 2), np.float32)
    hz = lambda k: 440 * 2 ** ((k - 69) / 12)  # noqa: E731

    def env(m, a, d):
        t = np.arange(m) / SR
        return np.minimum(t / a, 1) * np.exp(-t / d)
    m = int(.42 * SR)
    t = np.arange(m) / SR
    kick = np.sin(2 * np.pi * np.cumsum(46 + 90 * np.exp(-t / .03)) / SR) * np.exp(-t / .15)
    m = int(.22 * SR)
    clap = _filter(_filter(rng.normal(0, 1, m), 5200), 900, True) * env(m, .001, .06) * .7
    m = int(.12 * SR)
    hats = [_filter(rng.normal(0, 1, m), 7500, True) * env(m, .0005, d) * .45 for d in (.03, .09)]

    @functools.lru_cache(None)
    def bass(f, d):
        t = np.arange(int(d * SR)) / SR
        return _filter(np.sin(2 * np.pi * f * t) + .35 * np.sign(np.sin(2 * np.pi * f * t)), 320) * np.minimum(t / .008, 1) * np.clip((d - t) / .03, 0, 1)

    @functools.lru_cache(None)
    def pluck(f):
        t = np.arange(int(.5 * SR)) / SR
        return _filter(np.sin(2 * np.pi * f * t) + .5 * np.sin(4 * np.pi * f * t) + .25 * np.sin(6 * np.pi * f * t), 2600) * np.minimum(t / .003, 1) * np.exp(-t / .13)

    @functools.lru_cache(None)
    def pad(fs, d):
        t = np.arange(int(d * SR)) / SR
        x = sum(np.sin(2 * np.pi * f * c * t + p) + .4 * np.sin(4 * np.pi * f * c * t) for f in fs for c, p in ((1, 0), (1.004, 1.3), (.996, 2.1)))
        return _filter(x / len(fs) / 3, 900) * np.minimum(t / .5, 1) * np.clip((d - t) / .5, 0, 1)
    chords = {"main": [(45, (57, 60, 64)), (41, (53, 57, 60)), (48, (55, 60, 64)), (43, (55, 59, 62))],
              "dark": [(40, (52, 55, 59)), (40, (52, 55, 59)), (36, (52, 55, 60)), (38, (50, 54, 57))],
              "soft": [(41, (53, 57, 60)), (43, (55, 59, 62)), (45, (57, 60, 64)), (45, (57, 60, 64))]}

    def put(x, t, g, side=0.0):
        a = int(t * SR)
        k = min(len(x), n - a)
        if k > 0:
            out[a:a + k, 0] += x[:k] * g * (1 - max(0, side))
            out[a:a + k, 1] += x[:k] * g * (1 + min(0, side))
    parts = [(0.0, "hook")] + [(c["t"], c["music"] or ("main", "main2")[k % 2]) for k, c in enumerate(lay["chapters"]) if c["t"] > 0]
    for q, (t0, mode) in enumerate(parts):
        t1 = parts[q + 1][0] if q + 1 < len(parts) else lay["n"] / FPS
        md, t, b = {"hook": "dark", "main2": "main", "soft2": "soft"}.get(mode, mode), t0, 0
        while mode != "none" and t < t1 - .3:
            root, ch = chords[md][b % 4]
            put(pad(tuple(hz(k) for k in ch), round(min(bar + .4, t1 - t + .3), 3)), t, .16)
            beat = mode in ("main", "main2") or (mode == "dark" and b % 8 >= 2) or (mode == "soft2" and b > 1)
            for s in range(16):
                x = t + s * bt / 4
                if x >= t1 - .05:
                    break
                if beat:
                    if s in ((0, 10) if mode == "dark" else (0, 6, 10)):
                        put(kick, x, .55)
                    if (s in (4, 12) and mode != "dark") or (s == 12 and mode == "dark"):
                        put(clap, x, .2)
                    if s % 2 == 0 and mode in ("main", "main2"):
                        put(hats[s % 4 == 0], x + (.012 if s % 4 else 0), .16, .3)
                    if mode == "main2" and s in (3, 7, 15):
                        put(hats[0], x, .1, -.3)
                elif mode == "hook" and s in (0, 8):
                    put(kick, x, .5)
                if s in ((0, 3, 6, 10) if beat else (0,)):
                    put(bass(hz(root - 12 if root > 43 else root), bt * (.7 if beat else 2.5)), x, .2)
                if mode in ("main", "main2", "soft", "soft2") and s in ((0, 3, 6, 8, 11, 14) if b % 2 == 0 else (2, 5, 8, 10, 13)):
                    put(pluck(hz(ch[(s * 2 + b) % 3] + 12)), x, .085, .5 * (-1) ** s)
            t += bar
            b += 1
    on = np.zeros(n, np.float32)                    # quieter under speech
    for a, b in lay["talk"]:
        on[int(a * SR):int(b * SR)] = 1
    k = int(.18 * SR)
    c = np.concatenate([[0.0], np.cumsum(on)])
    i = np.arange(n)
    soft = (c[np.minimum(n, i + k // 2)] - c[np.maximum(0, i - k // 2)]) / k
    return out * (1 - .55 * soft)[:, None].astype(np.float32)


def sound(lay: dict, voices: np.ndarray, work: pathlib.Path, out: pathlib.Path, music_db: float) -> None:
    """The voices, the beat (its loudness set against theirs), and a whoosh or a pop where something comes in."""
    n = lay["n"] * SR // FPS
    b = bed(lay)
    rms = float(np.sqrt((b * b).mean())) or 1.0
    y = b * (10 ** ((music_db - 3) / 20) / rms)
    y += voices[:n, None]
    rng, m = np.random.default_rng(5), int(.34 * SR)
    t = np.linspace(0, 1, m)
    whoosh = _filter(_filter(rng.normal(0, 1, m), 2600), 350, True) * np.sin(np.pi * t ** .7) ** 2
    whoosh /= np.abs(whoosh).max()
    t = np.arange(int(.09 * SR)) / SR
    pop = np.sin(2 * np.pi * (520 + 900 * t) * t) * np.minimum(t / .002, 1) * np.exp(-t / .022)
    for s in lay["shots"]:
        for x, at, g in [(whoosh, s["f0"] / FPS - .06, .11 if s["sweep"] else .05)] + [(pop, s["f0"] / FPS + e["t"], .05) for e in s["els"] if "icon" in e or "label" in e or "stamp" in e]:
            a = max(0, int(at * SR))
            y[a:a + len(x)] += (x[:max(0, n - a)] * g)[:, None]
    finish._wav(str(work / "voices.wav"), y)
    finish.sound(str(work / "voices.wav"), {"duration": lay["n"] / FPS, "fps": FPS, "beats": [], "labels": []}, str(work), str(out), music=False, music_db=0, moves=False)
