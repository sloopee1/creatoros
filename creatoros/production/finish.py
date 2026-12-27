"""The finishing edit: the look a viewer sees, made from an already planned and rendered cut.

Input is the joined picture, the render plan, the script's beats and the word timings. Output is the
same cut (same frames, same sound positions) with word-by-word captions, clips framed on a desk or
shown full screen, moving transitions, a board between chapters, name tags, place stamps and
coloured banners. Movement sounds and the quiet music bed are synthesised here from sine waves and
seeded noise, so nobody else owns them.

What the script can ask for on a beat (all optional):
  look=full|framed            how the clip sits on screen
  trans=auto|cut|slide|slide_left|zoom|sweep   how the beat arrives
  say="First phrase.@0-1.4|Second phrase,@1.5-2.8"   what is said in a show line, with seconds from
                              the start of the line; without times the words are spread over the line
  tag="NAME/what they are@0.2-2.5"   tag_side=right    who is on screen
  place="SEASON 2@0.2-2.4"    where or when we are
  banner="red:THE THEORY@0-3" red, blue, plain or a #colour, across the top
  pop="$1.99@0.4-1.9"         one key word, big, over the picture
  pop_at=960,300              where that word goes: its left and top on a 1920 by 1080 picture (default: the middle)
  count="crime+arrest@3.2"    adds one to those running counts at that second; the counts are named once
                              for the video in the setting `counter`: "crime:CRIMES:#FF5C5C|arrest:ARRESTS:#F4F0E8"
  count_show=2.1              the second the empty count first appears
  quiet=1                     the music drops out under this beat
  board=0                     keep a title card as a plain card
Nothing here guesses who is on screen or what a clip says: a missing tag or show line stays missing
and is reported.
"""
from __future__ import annotations

import bisect
import contextlib
import hashlib
import json
import math
import os
import pathlib
import re
import subprocess
import sys
import wave

import numpy as np

FONTS = pathlib.Path(__file__).parent / "fonts"
SR = 48000
W, H = 1920, 1080                       # the layout is designed at this size and scaled to the video's
TL = {"zoom": 7, "slide": 9, "slide_left": 9, "drop": 9, "grow": 8, "sweep": 11}
TRANSITIONS = ("auto", "cut", "slide", "slide_left", "zoom", "sweep")
KEEP_WORDS = set("a an the of to in on at his her and for that he she by with is was it its or but who my your no not every one "
                 "so into from about i as has had did does if because just still even then more been being all this what when "
                 "while up those they".split())
MAX_PAINTERS = 2
PART_SECONDS = 12
START_WORDS = set("and but because who so that while for with from in than over until when as where".split())


class FinishError(ValueError):
    pass


def _norm(s):
    return re.sub(r"[^a-z0-9]", "", s.lower())


def timed(text: str, length: float) -> tuple[str, float, float]:
    """`WORDS@a-b` -> words, a, b in seconds from the start of the beat. No times: the first 2.6 seconds."""
    m = re.fullmatch(r"(.*?)@([\d.]+)-([\d.]+)", text.strip(), re.S)
    if not m:
        return text.strip(), 0.15, min(2.6, length)
    a, b = float(m.group(2)), float(m.group(3))
    if not 0 <= a < b:
        raise FinishError(f"'{text}': the end time must come after the start")
    return m.group(1).strip(), a, min(b, length)


def say_words(say: str, length: float) -> list[list]:
    """The words of a show line as [word, start, end, phrase number]."""
    parts = [p.strip() for p in say.split("|") if p.strip()]
    if not parts:
        return []
    timed_parts = [re.fullmatch(r"(.*?)@([\d.]+)-([\d.]+)", p, re.S) for p in parts]
    if any(timed_parts) and not all(timed_parts):
        raise FinishError("give every phrase of a show line its times, or none")
    if not all(timed_parts):
        size = [len(p) + 1 for p in parts]
        t, spans = 0.1, []
        for p, n in zip(parts, size):
            d = (length - 0.3) * n / sum(size)
            spans.append((p, t, t + d))
            t += d
    else:
        spans = [(m.group(1).strip(), float(m.group(2)), float(m.group(3))) for m in timed_parts]
    out = []
    for g, (p, a, b) in enumerate(spans):
        if not 0 <= a < b <= length + 0.25:
            raise FinishError(f"show line phrase '{p}' runs {a}-{b} s in a {length:.2f} s clip")
        ws = p.split()
        tot = sum(len(w) + 1 for w in ws)
        t = a
        for w in ws:
            d = (b - a) * (len(w) + 1) / tot
            out.append([w, t, t + d, g])
            t += d
    return out


def split_caption(ws: list[list]) -> list[list[list]]:
    """Group timed words into captions of up to 38 characters, breaking where a person would."""
    n, w = len(ws), [x[0] for x in ws]

    def cost(i, j):
        text = " ".join(w[i:j])
        if len(text) > 38 and j - i > 1:
            return 1e6
        c = max(0, len(text) - 32) ** 2 * .6 + max(0, 14 - len(text)) ** 2 * .25 + 6
        last = w[j - 1]
        if j < n:
            if re.search(r"[.?!]$", last):
                c -= 14
            elif re.search(r"[,:;]$", last):
                c -= 9
            else:
                c += 8 + (16 if _norm(last) in KEEP_WORDS else 0) + (12 if last.lower().endswith(("n't", "'s", "s'")) else 0)
                if _norm(w[j]) in START_WORDS:
                    c -= 7
                if last[:1].isupper() and w[j][:1].isupper() and j - 1 > 0:      # keep names together
                    c += 40
        for k in range(i, j - 1):
            c += 45 if re.search(r"[.?!]$", w[k]) else 12 if w[k].endswith(":") else 0
        return c
    best, back = [0.0] + [1e18] * n, [0] * (n + 1)
    for j in range(1, n + 1):
        for i in range(max(0, j - 10), j):
            v = best[i] + cost(i, j)
            if v < best[j]:
                best[j], back[j] = v, i
    cuts, j = [], n
    while j:
        cuts.append((back[j], j))
        j = back[j]
    return [ws[i:j] for i, j in reversed(cuts)]


def layout(plan: dict, beats: list[dict], timing: dict, cfg: dict) -> dict:
    """Everything the painter needs, decided once: looks, transitions, captions, labels, chapters, sounds."""
    params = {b["id"]: b.get("params", {}) for b in beats}
    text = {b["id"]: b.get("text", "") for b in beats}
    fps = plan["fps"]
    fr = lambda t: round(t * fps)  # noqa: E731
    rows, caps, labels, chapters, missing = [], [], [], [], []
    keys = [k.split(":") for k in (cfg.get("counter") or "").split("|") if k.strip()]
    if any(len(k) != 3 for k in keys):
        raise FinishError("counter is name:WORDS:#colour, with | between counts")
    state, events = {k[0]: 0 for k in keys}, []
    vo = {a["beat"]: a["t"] for a in plan["audio"] if a["kind"] == "vo"}
    run = 0
    for b in plan["beats"]:
        p, t0, t1 = params.get(b["id"], {}), b["t0"], b["t1"]
        tr = b["treatment"]
        if tr == "title_card" and cfg["board"] and p.get("board", "1") != "0":
            mode, run = "board", 0
            chapters.append({"beat": b["id"], "title": p.get("text") or text.get(b["id"], ""), "label": p.get("label", "")})
        elif tr == "bite":
            mode = "full"
        elif tr == "footage":
            run += 1
            mode = {"full": "full", "framed": "win", "": "full" if run % 3 == 0 else "win"}.get(p.get("look", ""))
            if mode is None:
                raise FinishError(f"beat {b['id']}: look must be full or framed")
        else:
            mode = "card"
        if tr == "bite" and p.get("look") == "framed":
            mode = "win"
        t = p.get("trans", "auto")
        if t not in TRANSITIONS:
            raise FinishError(f"beat {b['id']}: trans must be one of {', '.join(TRANSITIONS)}")
        rows.append({"id": b["id"], "f0": fr(t0), "f1": fr(t1), "mode": mode, "treatment": tr, "trans": t,
                     "quiet": p.get("quiet", "0") not in ("0", ""), "cap": False})
        # words
        if tr == "bite":
            if p.get("say"):
                ws = [[w, t0 + a, t0 + e, g] for w, a, e, g in say_words(p["say"], t1 - t0)]
                for g in sorted({x[3] for x in ws}):
                    for part in split_caption([x for x in ws if x[3] == g]):
                        caps.append({"kind": "line", "words": [x[0] for x in part], "t": [x[1] for x in part],
                                     "end": part[-1][2], "cap": t1})
                rows[-1]["cap"] = True
            elif p.get("say_none", "0") == "0":
                missing.append(b["id"])
        elif b["id"] in vo and tr not in ("kinetic_text", "text_on_screen"):
            ws = [[w, vo[b["id"]] + a, vo[b["id"]] + e] for w, a, e in timing[b["id"]]["words"]]
            for part in split_caption(ws):
                caps.append({"kind": "vo", "words": [x[0] for x in part], "t": [x[1] for x in part], "end": part[-1][2]})
            rows[-1]["cap"] = True
        if p.get("count_show") and keys:
            events.append({"i": fr(t0 + float(p["count_show"])), "state": dict(state), "up": []})
        for one in [x for x in p.get("count", "").split("||") if x.strip()]:
            names, _, at = one.partition("@")
            up = names.strip().split("+")
            if not at or any(u not in state for u in up):
                raise FinishError(f"beat {b['id']}: count needs names from the counter setting and a time, like crime@3.2")
            state.update({u: state[u] + 1 for u in up})
            events.append({"i": fr(t0 + float(at)), "state": dict(state), "up": up})
        for kind in ("tag", "place", "banner", "pop"):
            for one in [x for x in p.get(kind, "").split("||") if x.strip()]:
                tx, a, e = timed(one, t1 - t0)
                lab = {"kind": kind, "i0": fr(t0 + a), "i1": fr(t0 + e)}
                if kind == "tag":
                    name, _, role = tx.partition("/")
                    lab.update(text=name.strip().upper(), role=role.strip(), right=p.get("tag_side") == "right")
                elif kind == "banner":
                    colour, _, words = tx.partition(":")
                    if (colour not in ("red", "blue", "plain") and not re.fullmatch(r"#[0-9A-Fa-f]{6}", colour)) or not words:
                        raise FinishError(f"beat {b['id']}: banner needs red:, blue:, plain: or a colour like #FF5C5C: and its words")
                    lab.update(text=words.strip().upper(), colour=colour)
                else:
                    lab["text"] = tx.upper()
                    if kind == "pop" and p.get("pop_at"):
                        m = re.fullmatch(r"(\d{1,4}),(\d{1,4})", p["pop_at"])
                        if not m or int(m.group(1)) >= W or int(m.group(2)) >= H:
                            raise FinishError(f"beat {b['id']}: pop_at is the left and top of the word on a 1920 by 1080 picture, like 960,300")
                        lab.update(x=int(m.group(1)), y=int(m.group(2)))
                labels.append(lab)
    caps.sort(key=lambda c: c["t"][0])
    for a, b in zip(caps, caps[1:]):
        a["off"] = min(a["end"] + .35, b["t"][0], a.get("cap", 9e9))
    if caps:
        caps[-1]["off"] = min(caps[-1]["end"] + .3, caps[-1].get("cap", 9e9))
    for k, r in enumerate(rows):                       # how each beat arrives
        r["T"] = _transition(rows, k)
    # the picture on each chapter's board tile: the longest clip of the first footage beat that follows it
    for c in chapters:
        i = next(k for k, r in enumerate(rows) if r["id"] == c["beat"])
        c["at"] = None
        for r in rows[i + 1:]:
            if r["mode"] == "board":
                break
            segs = [s for s in plan["segments"] if s["beat"] == r["id"] and s["renderer"] == "footage"]
            if segs:
                s = max(segs, key=lambda s: s["frames"])
                c["at"] = (s["t0"] + s["t1"]) / 2
                break
    return {"fps": fps, "frames": plan["frames"], "size": plan["size"], "duration": plan["duration"], "beats": rows, "caps": caps,
            "labels": labels, "tracker": {"keys": keys, "events": events} if events else None, "chapters": chapters, "missing_lines": missing,
            "segments": [{"f0": fr(s["t0"]), "f1": fr(s["t1"]), "beat": s["beat"], "footage": s["renderer"] == "footage",
                          "freeze": bool(s["params"].get("freeze")), "src": s["media"].get("src", "")} for s in plan["segments"]]}


def _transition(rows, k):
    if k == 0:
        return None
    a, b = rows[k - 1]["mode"], rows[k]["mode"]
    want = rows[k]["trans"]
    if want == "cut":
        return None
    if want != "auto" and "board" not in (a, b):
        return want
    if "board" in (a, b):
        return "zoom"
    if "card" in (a, b):
        return "slide"
    if rows[k]["treatment"] == "bite":
        return "zoom" if k % 2 else None
    if b == "win" and a == "full":
        return "drop"
    if b == "full" and a == "win":
        return "grow"
    return ("slide", "sweep", "slide_left")[k % 3]


# -- pictures ----------------------------------------------------------------------------------

def ease(x):
    return 1 - (1 - min(1, max(0, x))) ** 3


def io(x):
    x = min(1, max(0, x))
    return x * x * (3 - 2 * x)


def rgb(hex_):
    h = hex_.lstrip("#")
    if not re.fullmatch(r"[0-9A-Fa-f]{6}", h):
        raise FinishError(f"'{hex_}' is not a colour like #D62D28")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


class Painter:
    """Paints finished frames at 1920x1080. Deterministic: the same layout, video and look give the same frames."""

    def __init__(self, video: str, lay: dict, look: dict):
        import cv2
        self.cv = cv2
        cv2.setNumThreads(1)
        self.video, self.L = video, lay
        self.fps = lay["fps"]
        self.accent, self.paper, self.second = rgb(look["accent"]), rgb(look["paper"]), rgb(look["second"])
        self.theme = look.get("theme", "casefile")
        self.ground, self.edge, self.hi = rgb(look.get("ground") or "#1A1A1A"), rgb(look.get("edge") or look["paper"]), rgb(look.get("highlight") or look["accent"])
        self.ink = (255, 255, 255) if .299 * self.hi[0] + .587 * self.hi[1] + .114 * self.hi[2] < 150 else (24, 14, 46)
        self.SA = [s["f0"] for s in lay["segments"]]
        self.BA = [b["f0"] for b in lay["beats"]]
        self.C1 = [round(c["t"][0] * self.fps) - 1 for c in lay["caps"]]
        self.wide = set(lay.get("wide", []))
        self.cache, self._fonts, self._board = {}, {}, None
        self._desk()
        self._sweep_strip()
        self.shadow = {k: self._shadow(self.geo(k)) for k in (False, True)}
        for x in lay["labels"]:
            x["sprite"] = self._label(x)

    def font(self, kind, size):
        from PIL import ImageFont
        k = (kind, size)
        if k not in self._fonts:
            f, z = (FONTS / "ArchivoBlack-Regular.ttf", round(size * .86)) if self.theme == "retro" else (FONTS / f"InterDisplay-{kind}.otf", size)
            self._fonts[k] = ImageFont.truetype(str(f), z)
        return self._fonts[k]

    # the desk the framed clips lie on
    def _desk(self):
        if self.theme == "retro":
            return self._retro()
        cv, rng = self.cv, np.random.default_rng(4)
        bw, bh = 2160, 1220
        yy, xx = np.mgrid[0:bh, 0:bw].astype(np.float32)
        nz = cv.GaussianBlur(rng.normal(0, 1, (bh, bw)).astype(np.float32), (0, 0), 1.1) * 5 + cv.resize(
            cv.GaussianBlur(rng.normal(0, 1, (153, 270)).astype(np.float32), (0, 0), 6), (bw, bh), interpolation=cv.INTER_CUBIC) * 45
        base = 26 + nz
        bg = np.stack([base * 1.02, base * .98, base], -1)
        for k in range(-6, 20):
            cv.line(bg, (k * 190, 0), (k * 190 - 420, bh), (36, 34, 35), 1, cv.LINE_AA)
        for k in range(1, 8):
            cv.line(bg, (0, k * 160), (bw, k * 160 - 60), (33, 31, 32), 1, cv.LINE_AA)
        g = np.exp(-(((xx - 300) / 620) ** 2 + ((yy - 1050) / 420) ** 2)) * 95 + np.exp(-(((xx - 1950) / 520) ** 2 + ((yy - 120) / 380) ** 2)) * 60
        top = max(self.accent)
        for c in range(3):
            bg[..., c] += g * max(.1, self.accent[c] / top * (1 if self.accent[c] == top else .8))
        self.desk = np.clip(bg, 0, 255).astype(np.uint8)

    def _retro(self):
        """A flat colour with small shapes from an old TV ident scattered over it."""
        from PIL import Image, ImageDraw
        rng, bw, bh = np.random.default_rng(4), 2160, 1220
        im = Image.new("RGB", (bw * 2, bh * 2), self.ground)
        d = ImageDraw.Draw(im)
        soft = [tuple(int(g + (c - g) * k) for g, c in zip(self.ground, col)) for col, k in ((self.accent, .34), (self.hi, .30), (self.paper, .16))]
        for y in range(9):
            for x in range(15):
                cx, cy = (x + .5 * (y % 2)) * 300 + int(rng.integers(-60, 61)), y * 290 + int(rng.integers(-60, 61))
                q, col, r = int(rng.integers(0, 4)), soft[int(rng.integers(0, 3))], int(rng.integers(26, 48))
                if q == 0:
                    d.ellipse((cx - r, cy - r, cx + r, cy + r), outline=col, width=10)
                elif q == 1:
                    d.line([(cx - r * 2 + k * r, cy + (r // 2 if k % 2 else -r // 2)) for k in range(5)], fill=col, width=11, joint="curve")
                elif q == 2:
                    d.polygon([(cx, cy - r), (cx + r, cy + r), (cx - r, cy + r)], outline=col, width=10)
                else:
                    d.line((cx - r, cy, cx + r, cy), fill=col, width=12)
                    d.line((cx, cy - r, cx, cy + r), fill=col, width=12)
        self.desk = np.array(im.resize((bw, bh), Image.LANCZOS))

    def geo(self, wide):
        if self.theme == "retro":                          # room above for a count, room below for the words
            return (110, 104, 1700, 712) if wide else (232, 98, 1456, 819)
        return (110, 96, 1700, 712) if wide else (192, 44, 1536, 864)

    def _shadow(self, geo):
        cv, (x, y, w, h) = self.cv, geo
        m = np.full((H, W), 255, np.uint8)
        cv.rectangle(m, (x - 6, y + 4), (x + w + 6, y + h + 22), 70, -1)
        m = cv.resize(cv.GaussianBlur(cv.resize(m, (480, 270)), (0, 0), 7), (W, H))
        return cv.merge([m] * 3)

    def _sweep_strip(self):
        x = np.arange(960)[None, :] + np.arange(270)[:, None] * .5
        c = np.array(self.accent, np.float32)
        s = np.exp(-((x - 520) / 90) ** 2)[..., None] * (c * .8 + 40) + np.exp(-((x - 560) / 26) ** 2)[..., None] * np.array([120, 140, 120])
        self.strip = self.cv.resize(np.clip(s, 0, 255).astype(np.uint8), (3840, 1080))

    def sweep(self, f, p):
        o = int((1 - p) * 1919)
        return self.cv.add(f, self.cv.convertScaleAbs(self.strip[:, o:o + W], alpha=.68 * math.sin(math.pi * p)))

    def cam(self, f, s, dy=0.0):
        return self.cv.warpAffine(f, np.float32([[s, 0, (1 - s) * W / 2], [0, s, (1 - s) * H / 2 + dy]]), (W, H),
                                  flags=self.cv.INTER_LINEAR, borderMode=self.cv.BORDER_REPLICATE)

    def framed(self, f, i, b0, b1, wide, drop=0.0):
        cv = self.cv
        p = (i % 960) / 960
        ox, oy = int(120 + 110 * math.sin(2 * math.pi * p)), int(70 + 60 * math.cos(2 * math.pi * p))
        base = self.desk[oy:oy + H, ox:ox + W]
        c = base.copy() if drop else cv.multiply(base, self.shadow[wide], scale=1 / 255)
        x, y, w, h = self.geo(wide)
        pic = cv.resize(f[140:940] if wide else f, (w, h), interpolation=cv.INTER_AREA)
        y += int(drop)
        if y < H:
            cv.rectangle(c, (x - 5, y - 5), (x + w + 4, min(H, y + h + 4)), self.edge, -1)
            e = min(H, y + h)
            c[y:e, x:x + w] = pic[:e - y]
            for cx in (x - 5, x + w - 47):
                cv.rectangle(c, (cx, y - 5), (cx + 51, y - 1), self.accent, -1)
        return self.cam(c, 1 + .03 * (i - b0) / max(1, b1 - b0))

    # words and labels
    @staticmethod
    def _sprite(im):
        a = np.array(im)
        return a[..., :3].astype(np.uint16), a[..., 3:].astype(np.uint16)

    @staticmethod
    def _paste(f, sp, x, y, al=1.0):
        c, a = sp
        h, w = a.shape[:2]
        x0, y0, x1, y1 = max(0, x), max(0, y), min(W, x + w), min(H, y + h)
        if x1 <= x0 or y1 <= y0:
            return
        c, a = c[y0 - y:y1 - y, x0 - x:x1 - x], a[y0 - y:y1 - y, x0 - x:x1 - x]
        if al < 1:
            a = (a * al).astype(np.uint16)
        r = f[y0:y1, x0:x1]
        f[y0:y1, x0:x1] = ((r * (255 - a) + c * a + 127) // 255).astype(np.uint8)

    def _caption_image(self, k, active):
        from PIL import Image, ImageDraw
        if (k, active) in self.cache:
            return self.cache[k, active]
        if len(self.cache) > 40:
            self.cache.clear()
        c = self.L["caps"][k]
        line = c["kind"] == "line"
        kind, size = ("ExtraBoldItalic" if line else "ExtraBold"), 64
        while True:
            f = self.font(kind, size)
            sp = f.getlength(" ") + 3
            w = [f.getlength(x) for x in c["words"]]
            total = sum(w) + sp * (len(w) - 1)
            if total <= 1660 or size <= 30:
                break
            size = max(30, min(size - 2, int(size * 1660 / total)))
        im = Image.new("RGBA", (int(total) + 80, 130), (0, 0, 0, 0))
        sh = Image.new("L", im.size, 0)
        d, pos, x = ImageDraw.Draw(sh), [], 40
        for q, word in enumerate(c["words"]):
            pos.append(x)
            d.text((x, 88), word, font=f, fill=255, anchor="ls", stroke_width=6)
            x += w[q] + sp
        s = np.array(sh)
        s = self.cv.max(self.cv.GaussianBlur(s, (0, 0), 9), s)
        im = Image.merge("RGBA", [Image.new("L", im.size, 8)] * 3 + [Image.fromarray(s)])
        d = ImageDraw.Draw(im)
        d.rounded_rectangle((pos[active] - 11, 30, pos[active] + w[active] + 11, 106), 12, fill=self.hi + (255,))
        for q, word in enumerate(c["words"]):
            d.text((pos[q], 88), word, font=f, fill=self.ink if q == active else (255, 226, 150) if line else (255, 255, 255), anchor="ls")
        self.cache[k, active] = self._sprite(im)
        return self.cache[k, active]

    def caption(self, f, i, y):
        k = bisect.bisect_right(self.C1, i) - 1
        if k < 0:
            return
        c, t = self.L["caps"][k], i / self.fps + .02
        if t > c["off"]:
            return
        s = self._caption_image(k, max(0, bisect.bisect_right(c["t"], t + .04) - 1))
        n = i - self.C1[k]
        self._paste(f, s, (W - s[1].shape[1]) // 2, y - 65 + (6 if n == 0 else 3 if n == 1 else 0), .65 if n == 0 else 1)

    def _label(self, x):
        from PIL import Image, ImageDraw
        if x["kind"] == "tag":
            f1, f2 = self.font("Black", 58), self.font("Bold", 31)
            w = int(max(f1.getlength(x["text"]), f2.getlength(x["role"]))) + 70
            im = Image.new("RGBA", (w, 146 if x["role"] else 96), (0, 0, 0, 0))
            d = ImageDraw.Draw(im)
            d.rectangle((0, 0, *im.size), fill=(14, 13, 15, 225))
            d.rectangle((0, 0, 11, im.size[1]), fill=self.accent + (255,))
            d.text((36, 68), x["text"], font=f1, fill=self.paper, anchor="ls")
            soft = tuple(int(c * .55 + 255 * .45) for c in self.accent)
            d.text((37, 118), x["role"], font=f2, fill=soft, anchor="ls")
            return self._sprite(im)
        if x["kind"] == "pop":                             # one key word, big, over the picture
            f = self.font("Black", 116)
            im = Image.new("RGBA", (int(f.getlength(x["text"])) + 60, 170), (0, 0, 0, 0))
            ImageDraw.Draw(im).text((30, 130), x["text"], font=f, fill=self.hi, anchor="ls", stroke_width=11, stroke_fill=(16, 10, 34))
            return self._sprite(im)
        size = 52 if x["kind"] == "banner" else 44
        f = self.font("Black", size)
        w = int(f.getlength(x["text"])) + 60
        fill = rgb(x["colour"]) if x.get("colour", "").startswith("#") else {"blue": self.second, "plain": (20, 19, 22)}.get(x.get("colour"), self.accent)
        im = Image.new("RGBA", (w, size + 38), fill + (240,))
        light = .299 * fill[0] + .587 * fill[1] + .114 * fill[2] > 165
        ImageDraw.Draw(im).text((30, size + 14), x["text"], font=f, fill=(24, 14, 46) if light else (255, 255, 255), anchor="ls")
        return self._sprite(im)

    def labels(self, f, i):
        for x in self.L["labels"]:
            if x["i0"] <= i < x["i1"]:
                e = min(ease((i - x["i0"]) / 7), ease((x["i1"] - i) / 5))
                s = x["sprite"]
                w = s[1].shape[1]
                vis = max(1, int(w * e))
                if x["kind"] == "pop":
                    self._paste(f, s, x.get("x", (W - w) // 2), x.get("y", 560) + int(26 * (1 - e)), e)
                    continue
                low = 72 if self.L.get("tracker") else 0       # under the running count
                px, py = {"place": (70 + 2 * low, 64 + low), "banner": ((W - w) // 2, 34 + low)}.get(
                    x["kind"], ((1690 - w) if x.get("right") else 230, 730))
                self._paste(f, (s[0][:, :vis], s[1][:, :vis]), px, py)

    def tracker(self, f, i):
        """A running count across the top, for a video that keeps score."""
        t = self.L.get("tracker")
        k = -1 if not t else bisect.bisect_right([e["i"] for e in t["events"]], i) - 1
        if k < 0:
            return
        from PIL import Image, ImageDraw
        e = t["events"][k]
        n = i - e["i"]
        hot = tuple(e["up"]) if n < 22 else ()
        key = ("tracker", k, bool(hot))
        if key not in self.cache:
            big, small, x = self.font("Black", 50), self.font("Black", 30), 26
            im = Image.new("RGBA", (1700, 74), (0, 0, 0, 0))
            d = ImageDraw.Draw(im)
            w = 26 + sum(int(big.getlength(str(e["state"][c[0]])) + small.getlength(c[1])) + 46 for c in t["keys"])
            d.rounded_rectangle((0, 0, w, 73), 18, fill=tuple(int(c * .55) for c in self.ground) + (246,), outline=self.edge + (255,), width=3)
            for q, label, col in t["keys"]:
                v = str(e["state"][q])
                d.text((x, 54), v, font=big, fill=rgb(col), anchor="ls")
                x += int(big.getlength(v)) + 10
                d.text((x, 52), label, font=small, fill=(255, 255, 255) if q in hot else (206, 200, 226), anchor="ls")
                x += int(small.getlength(label)) + 36
            self.cache[key] = self._sprite(im.crop((0, 0, w + 1, 74)))
        s = self.cache[key]
        self._paste(f, s, (W - s[1].shape[1]) // 2, 6 + (int(round(7 * math.sin(n * 1.1) * math.exp(-n / 5))) if hot else 0))

    # the board between chapters
    def _make_board(self):
        from PIL import Image, ImageDraw
        cv, ch = self.cv, self.L["chapters"]
        n = len(ch)
        cols = max(1, min(5, math.ceil(math.sqrt(n * 1.7))))
        rows = math.ceil(n / cols)
        tw, th, gx, gy = 900, 506, 1040, 820
        self.bw, self.bh = max(W, cols * gx + 260), max(H + 100, rows * gy + 200)
        f = cv.convertScaleAbs(cv.resize(self.desk, (self.bw, self.bh), interpolation=cv.INTER_CUBIC), alpha=1.25)
        im = Image.fromarray(f)
        d = ImageDraw.Draw(im)
        rng = np.random.default_rng(11)
        self.tiles = []
        for k, c in enumerate(ch):
            r, q = divmod(k, cols)
            x = 120 + q * gx + (gx // 2 if r % 2 and (r + 1) * cols > n and n > cols else 0) + int(rng.integers(-25, 26))
            y = 100 + r * gy + int(rng.integers(-45, 46))
            x = min(x, self.bw - tw - 60)
            self.tiles.append((x, y))
            d.rectangle((x + 14, y + 18, x + tw + 34, y + th + 168), fill=(8, 8, 9))
            d.rectangle((x, y, x + tw + 20, y + th + 150), fill=self.paper)
            if c.get("at") is not None:
                p = grab(self.video, c["at"], self.L["size"])
                if p is not None:
                    if self.is_wide(round(c["at"] * self.fps)):
                        p = p[140:940, 250:1672]
                    im.paste(Image.fromarray(cv.resize(p, (tw, th), interpolation=cv.INTER_AREA)), (x + 10, y + 10))
            title, z = c["title"].upper(), 58
            while self.font("Black", z).getlength(title) > tw - 30 and z > 22:
                z -= 2
            d.text((x + 22, y + th + 58), c["label"], font=self.font("Bold", 32), fill=self.accent, anchor="ls")
            d.text((x + 20, y + th + 124), title, font=self.font("Black", z), fill=(20, 18, 20), anchor="ls")
        self.pins = [(x + tw // 2 + 10, y + 16) for x, y in self.tiles]
        self._board = np.array(im)

    def chapter(self, k, n):
        cv = self.cv
        if self._board is None:
            self._make_board()
        mid = lambda j: (self.tiles[j][0] + 460, self.tiles[j][1] + 328)  # noqa: E731
        a, sa = (mid(k - 1), 1.45) if k else ((self.bw / 2, self.bh / 2), max(W / self.bw, H / self.bh, .5))
        b, e = mid(k), io(n / 15)
        s = sa + (1.45 - sa) * e - (.48 * math.sin(math.pi * e) if k else 0) + .05 * max(0, n - 15) / 24
        s = max(s, W / self.bw, H / self.bh)
        x = min(max(a[0] + (b[0] - a[0]) * e, W / 2 / s), self.bw - W / 2 / s)
        y = min(max(a[1] + (b[1] - a[1]) * e, H / 2 / s), self.bh - H / 2 / s)
        m = np.float32([[s, 0, W / 2 - s * x], [0, s, H / 2 - s * y]])
        f = cv.warpAffine(self._board, m, (W, H), flags=cv.INTER_LINEAR, borderMode=cv.BORDER_REFLECT)
        q = lambda p: (int((s * p[0] + m[0, 2]) * 16), int((s * p[1] + m[1, 2]) * 16))  # noqa: E731
        for j in range(1, k + 1):                       # the string from tile to tile
            u, p0, p1 = (1 if j < k else e), self.pins[j - 1], self.pins[j]
            cv.line(f, q(p0), q((p0[0] + (p1[0] - p0[0]) * u, p0[1] + (p1[1] - p0[1]) * u)), self.accent, max(2, int(5 * s)), cv.LINE_AA, 4)
        for p in self.pins:
            cv.circle(f, q(p), int(13 * s * 16), self.accent, -1, cv.LINE_AA, 4)
        v = abs(io((n + 1) / 15) - io(n / 15)) * math.hypot(b[0] - a[0], b[1] - a[1]) * s
        return cv.blur(f, (int(min(61, v * .45)), 1)) if k and v > 25 else f

    # putting a frame together
    def seg(self, i):
        return self.L["segments"][bisect.bisect_right(self.SA, i) - 1]

    def bidx(self, i):
        return bisect.bisect_right(self.BA, i) - 1

    def is_wide(self, i):
        return self.seg(i)["src"] in self.wide

    def body(self, f, i, drop=0.0):
        b = self.L["beats"][self.bidx(i)]
        if b["mode"] == "board":
            return self.chapter(next(k for k, c in enumerate(self.L["chapters"]) if c["beat"] == b["id"]), i - b["f0"])
        s, wide = self.seg(i), self.is_wide(i)
        if b["mode"] == "win":
            return self.framed(f, i, b["f0"], b["f1"], wide, drop)
        if b["mode"] == "card":
            return self.cam(f, .88, -44) if b["cap"] else self.cam(f, 1 + .02 * (i - b["f0"]) / max(1, b["f1"] - b["f0"]))
        n = i - s["f0"]
        if not wide and s["f0"] != b["f0"] and b["treatment"] != "bite" and n < 6 and (s["f0"] // 3) % 2 == 0:
            return self.cam(f, 1 + .055 * (1 - ease(n / 6)))
        return f

    def caption_y(self, i):
        b = self.L["beats"][self.bidx(i)]
        return {"win": 948 if self.is_wide(i) else 1010 if self.theme == "retro" else 1002, "card": 992}.get(b["mode"], 950)

    def _join(self, T, hold, o, n, i):
        cv, L = self.cv, TL[T]
        p = (n + 1) / L
        if T in ("slide", "slide_left"):
            e = io(p)
            x, v = int(W * e), abs(io(p) - io(n / L)) * W
            if x >= W:
                return o
            q = np.empty_like(o)
            if T == "slide":
                q[:, :W - x], q[:, W - x:] = hold[:, x:], o[:, :x]
            else:
                q[:, x:], q[:, :x] = hold[:, :W - x], o[:, W - x:]
            return cv.blur(q, (int(max(1, min(101, v * .35))), 1))
        if T == "zoom":
            if n < 3:
                z = self.cam(hold, 1 + .12 * (n + 1) ** 1.5)
                return cv.resize(cv.GaussianBlur(cv.resize(z, (W // 2, H // 2)), (0, 0), 1 + n * 2), (W, H))
            e = 1 - ease((n - 2) / 4)
            z = self.cam(o, 1 + .16 * e)
            return cv.convertScaleAbs(z, alpha=1, beta=18 * e)
        if T == "grow":
            e = ease(p)
            sc = .8 + .2 * e
            w2, h2 = int(W * sc) // 2 * 2, int(H * sc) // 2 * 2
            q, y, x = hold.copy(), min(int(44 * (1 - e)), H - h2), (W - w2) // 2
            q[y:y + h2, x:x + w2] = cv.resize(o, (w2, h2), interpolation=cv.INTER_AREA)
            return q
        return hold.copy() if T == "sweep" and n < 2 else o

    def run(self, i0, i1, emit, want=None):
        """emit(i, frame) for i0 <= i < i1. Decodes from an earlier beat start so the beat before a transition exists."""
        B = self.L["beats"]
        s = B[self.bidx(max(0, i0 - 5 * self.fps))]["f0"]
        pr = subprocess.Popen(["ffmpeg", "-v", "error", "-ss", f"{max(0, s / self.fps - .01):.4f}", "-i", self.video, "-map", "0:v",
                               "-frames:v", str(i1 - s), "-vf", f"scale={W}:{H}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                              stdout=subprocess.PIPE, bufsize=1 << 24)
        hold = None
        try:
            for i in range(s, i1):
                raw = pr.stdout.read(W * H * 3)
                if len(raw) < W * H * 3:
                    raise FinishError(f"the joined picture ends at frame {i}, planned {self.L['frames']}")
                k = self.bidx(i)
                b = B[k]
                n, T = i - b["f0"], b["T"]
                L = TL.get(T, 0)
                need = i >= i0 and (want is None or i in want)
                last = i == b["f1"] - 1
                if not (need or last):
                    continue
                f = np.frombuffer(raw, np.uint8).reshape(H, W, 3)
                o = self.body(f, i, (1 - ease((n + 1) / L)) * 1040 + .001 if T == "drop" and n < L and hold is not None else 0.0)
                nxt = o
                if n < L and hold is not None and T != "drop":
                    o = self._join(T, hold, o, n, i)
                if T == "sweep" and n < L:
                    o = self.sweep(o, (n + 1) / (L + 1))
                if need:
                    o = o.copy()
                    after_board = k and B[k - 1]["mode"] == "board" and n < 4
                    if b["cap"] and not after_board:
                        self.caption(o, i, self.caption_y(i))
                    elif k and not b["cap"] and b["mode"] not in ("board", "card"):
                        self.caption(o, i, self.caption_y(i))      # the last word of the line before may still be on
                    if b["mode"] != "board":
                        self.tracker(o, i)
                    self.labels(o, i)
                    emit(i, o)
                if last:
                    hold = nxt.copy()
        finally:
            pr.stdout.close()
            pr.kill()
            pr.wait()


def grab(video, t, size):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t:.3f}", "-i", video, "-frames:v", "1", "-vf", f"scale={W}:{H}",
                          "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(H, W, 3) if len(raw) == W * H * 3 else None


def find_wide(video, lay) -> list[str]:
    """Sources whose picture carries black bars top and bottom (a wider film shape), judged over all their shots."""
    seen: dict[str, list] = {}
    for s in lay["segments"]:
        if s["footage"] and len(seen.get(s["src"], [])) < 6:
            f = grab(video, (s["f0"] + s["f1"]) / 2 / lay["fps"], lay["size"])
            if f is not None:
                seen.setdefault(s["src"], []).append(bool(f[8:110, ::16].max() < 26 and f[-110:-8, ::16].max() < 26 and f[200:880].max() > 40))
    return sorted(k for k, v in seen.items() if sum(v) / len(v) > .75)


@contextlib.contextmanager
def _slot():
    """One of the MAX_PAINTERS places to paint in. Each painter needs about half a gigabyte; more than two at once ran the
    PC out of memory (26 Dec 2026). The places are locks on files, so they hold across processes and end with them."""
    import fcntl
    import tempfile
    import time
    files = [open(os.path.join(tempfile.gettempdir(), f"creatoros-painter-{k}.lock"), "w") for k in range(MAX_PAINTERS)]
    try:
        while True:
            for f in files:
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    yield
                    return
                except BlockingIOError:
                    continue
            time.sleep(0.2)
    finally:
        for f in files:
            f.close()


def _part(job):
    """One stretch of the video, in its own process."""
    video, lay, look, a, b, out = job
    w, h = lay["size"]
    e = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(lay["fps"]),
                          "-i", "-", "-vf", f"scale={w}:{h}:out_color_matrix=bt709", "-c:v", "libx264", "-preset", "veryfast", "-crf", "19",
                          "-pix_fmt", "yuv420p", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
                          "-video_track_timescale", str(lay["fps"] * 512), "-threads", "2", out], stdin=subprocess.PIPE)
    Painter(video, lay, look).run(a, b, lambda i, f: e.stdin.write(f.tobytes()))
    e.stdin.close()
    if e.wait():
        raise FinishError("the finished picture could not be encoded")


def _cuts(lay: dict, a: int, b: int, k: int) -> list[tuple[int, int]]:
    """a..b in about k stretches, each starting where a beat starts."""
    starts = [x["f0"] for x in lay["beats"] if a < x["f0"] < b]
    inner = {min(starts, key=lambda x: abs(x - a - (b - a) * j / k)) for j in range(1, k)} if starts else set()
    c = sorted({a, b} | inner)
    return list(zip(c, c[1:]))


def paint(video: str, lay: dict, look: dict, work: str, out: str, procs: int = MAX_PAINTERS) -> None:
    """The whole picture in one go: paint in stretches, then join them without encoding again."""
    lay["wide"] = find_wide(video, lay)
    n = lay["frames"]
    _paint(video, lay, look, work, out, _cuts(lay, 0, n, max(1, min(procs * 4, n // (lay["fps"] * 8) or 1))), procs)


def _paint(video, lay, look, work, out, spans, procs=MAX_PAINTERS):
    parts, todo, live = [], [], []
    for j, (a, b) in enumerate(spans):
        parts.append(os.path.join(work, f"part{j:02d}.mp4"))
        spec = os.path.join(work, f"part{j:02d}.json")
        with open(spec, "w") as f:
            json.dump([video, lay, look, a, b, parts[-1]], f)
        todo.append(spec)
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(pathlib.Path(__file__).parents[2]), os.environ.get("PYTHONPATH", "")])}
    try:
        while todo or live:
            while todo and len(live) < max(1, min(procs, MAX_PAINTERS)):
                live.append(subprocess.Popen([sys.executable, "-m", "creatoros.production.finish", todo.pop(0)], env=env,
                                             stderr=subprocess.PIPE, text=True))
            p = live.pop(0)
            err = p.communicate()[1]
            if p.returncode:
                raise FinishError("a stretch of the finished picture failed: " + err.strip()[-300:])
    finally:
        for p in live:
            p.kill()
            p.wait()
    join(parts, [b - a for a, b in spans], lay["fps"], work, out)


def join(parts: list[str], frames: list[int], fps: int, work: str, out: str) -> None:
    lst = os.path.join(work, "parts.txt")
    pathlib.Path(lst).write_text("".join(f"file '{os.path.abspath(p)}'\nduration {n / fps:.6f}\n" for p, n in zip(parts, frames)))
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", out], capture_output=True, text=True)
    if r.returncode:
        raise FinishError("the finished parts could not be joined: " + r.stderr[-200:])


# -- painting only what changed ------------------------------------------------------------------
# The finished picture is made of stretches of about PART_SECONDS. A stretch's key is made of everything that can be seen
# in it: the cut's own frames there, the captions, labels, transitions and chapter pictures that fall in it, and the look.
# A repair that touches one line therefore gives new keys to the stretches it shows in and leaves every other key as it
# was, and a stretch whose key was seen before is taken from the earlier render instead of being painted.

def frame_hashes(video: str) -> list[str]:
    """One hash for each decoded frame, in order."""
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", video, "-map", "0:v:0", "-fps_mode", "passthrough", "-f", "framehash", "-hash", "murmur3", "-"], capture_output=True, text=True)
    if r.returncode:
        raise FinishError("the frames could not be read: " + r.stderr[-300:])
    return [x.rsplit(",", 1)[1].strip() for x in r.stdout.splitlines() if x and x[0] != "#"]


def digest_of(hashes: list[str]) -> str:
    return hashlib.sha256("\n".join(hashes).encode()).hexdigest()


def split(video: str, lay: dict, look: dict) -> list[dict]:
    """The stretches of this finishing edit, each with its key. Sets lay["wide"]."""
    lay["wide"] = find_wide(video, lay)
    hs, n, fps = frame_hashes(video), lay["frames"], lay["fps"]
    if len(hs) != n:
        raise FinishError(f"the joined picture has {len(hs)} frames, planned {n}")
    return [{"id": f"p{j:03d}", "a": a, "b": b, "key": _key(lay, look, hs, a, b)}
            for j, (a, b) in enumerate(_cuts(lay, 0, n, max(1, round(n / (fps * PART_SECONDS)))))]


def _key(lay, look, hs, a, b) -> str:
    fps, B, wide = lay["fps"], lay["beats"], set(lay["wide"])
    k = bisect.bisect_right([x["f0"] for x in B], max(0, a - 5 * fps)) - 1
    s = B[k]["f0"]                                     # the painter starts here, to have the picture before a transition
    beats = [x for x in B if x["f0"] < b and x["f1"] > s]
    seen = {"v": 1, "look": look, "fps": fps, "size": lay["size"], "span": [s, a, b], "frames": digest_of(hs[s:b]),
            "before": B[k - 1]["mode"] if k else None, "beats": beats,
            "segments": [[x["f0"], x["f1"], x["src"] in wide] for x in lay["segments"] if x["f0"] < b and x["f1"] > s],
            "caps": [c for c in lay["caps"] if c["t"][0] * fps - 2 < b and c["off"] * fps + 2 > s],
            "labels": [{q: v for q, v in x.items() if q != "sprite"} for x in lay["labels"] if x["i0"] < b and x["i1"] > s],
            "tracker": lay.get("tracker")}
    if any(x["mode"] == "board" for x in beats):       # the board shows every chapter, with a still from each
        near = [[] if c["at"] is None else hs[max(0, int(c["at"] * fps) - 1):int(c["at"] * fps) + 3] for c in lay["chapters"]]
        at = [None if c["at"] is None else next((x["src"] in wide for x in reversed(lay["segments"]) if x["f0"] <= round(c["at"] * fps)), False) for c in lay["chapters"]]
        seen["chapters"] = [lay["chapters"], near, at]
    return hashlib.sha256(json.dumps(seen, sort_keys=True).encode()).hexdigest()


def paint_stretch(video: str, lay: dict, look: dict, a: int, b: int, work: str, out: str) -> dict:
    """One stretch, by at most two painters. Says which frames came out, so the join can prove it used them unchanged."""
    _paint(video, lay, look, work, out, _cuts(lay, a, b, 2))
    hs = frame_hashes(out)
    if len(hs) != b - a:
        raise FinishError(f"the stretch {a}-{b} came out with {len(hs)} frames")
    return {"a": a, "b": b, "frames": len(hs), "picture": digest_of(hs)}


def prove(video: str, parts: list[dict]) -> None:
    """Decode the joined picture and check every stretch is in it, frame for frame."""
    hs, c = frame_hashes(video), 0
    for p in parts:
        if p["a"] != c or digest_of(hs[p["a"]:p["b"]]) != p["picture"]:
            raise FinishError(f"frames {p['a']}-{p['b']} are not the ones that were painted")
        c = p["b"]
    if c != len(hs):
        raise FinishError(f"the joined picture has {len(hs)} frames, painted {c}")


# -- sound -------------------------------------------------------------------------------------

def bed(seconds: float, chord_seed: int = 7) -> np.ndarray:
    """An original quiet bed: slow minor-key pads, a soft low pulse and a little air."""
    n = int(round(seconds * SR))
    rng = np.random.default_rng(chord_seed)
    out = np.zeros((n, 2), np.float32)
    hz = lambda m: 440 * 2 ** ((m - 69) / 12)  # noqa: E731
    prog = [[45, 57, 60, 64], [41, 53, 57, 64], [43, 55, 58, 62], [40, 52, 56, 59], [45, 57, 60, 67], [50, 53, 57, 65], [41, 56, 60, 63], [40, 52, 59, 62]]
    bar, i = 9.0, 0
    while i * bar < seconds:
        c, d, a = prog[(i + (i // 8) * 3) % 8], bar + 4.5, int(i * bar * SR)
        m = min(int(d * SR), n - a)
        if m <= 0:
            break
        t = np.arange(m) / SR
        env = np.minimum(1, t / 3.5) * np.minimum(1, np.maximum(0, d - t) / 4.5)
        env = env * env * (3 - 2 * env)
        for q, note in enumerate(c):
            f = hz(note)
            for det, side in ((-.22, 0), (.0, 2), (.25, 1)):
                ph, s = rng.random() * 6.28, np.zeros(m, np.float32)
                for h, g in ((1, 1), (2, .34), (3, .13), (4, .05)):
                    s += (g * np.sin(2 * np.pi * f * h * t * (1 + det / 600) + ph * h + .5 * np.sin(2 * np.pi * .11 * t + q))).astype(np.float32)
                s *= (env * (.5 if q == 0 else .3) * (1 + .18 * np.sin(2 * np.pi * .07 * t + q * 1.7))).astype(np.float32)
                if side != 1:
                    out[a:a + m, 0] += s * .8
                if side != 0:
                    out[a:a + m, 1] += s * .8
        for b in (0, 4.5):
            k = a + int(b * SR)
            mm = min(int(1.2 * SR), n - k)
            if mm > 0:
                u = np.arange(mm) / SR
                out[k:k + mm] += (np.sin(2 * np.pi * (48 * u + 5 * (1 - np.exp(-u * 18)))) * np.exp(-u * 5) * np.minimum(1, u / .02) * .9)[:, None].astype(np.float32)
        i += 1
    air = np.convolve(rng.standard_normal(n).astype(np.float32), np.ones(24) / 24, "same").astype(np.float32) * .25
    out[:, 0] += air
    out[:, 1] += np.roll(air, 731)
    out /= np.abs(out).max() * 1.3
    f = min(n // 4, 2 * SR)
    if f:
        out[:f] *= np.linspace(0, 1, f)[:, None]
        out[-f:] *= np.linspace(1, 0, f)[:, None]
    return out


def _band(x, a, b):
    """A band of noise, by zeroing the rest of its spectrum with soft edges (no scipy needed)."""
    s, f = np.fft.rfft(x), np.fft.rfftfreq(len(x), 1 / SR)
    return np.fft.irfft(s / (1 + (a / np.maximum(f, 1)) ** 4) / (1 + (f / b) ** 4), len(x))


def movement(lay: dict) -> np.ndarray:
    """Whooshes for moves, a low hit under each chapter, a tick for a label."""
    n = int(round(lay["duration"] * SR))
    o, r, fps = np.zeros((n, 2), np.float32), np.random.default_rng(7), lay["fps"]

    def whoosh(d, lo, hi):
        m = int(d * SR)
        t, x = np.linspace(0, 1, m), r.normal(0, 1, m)
        y = (_band(x, lo, lo * 2.5) * (1 - t) + _band(x, hi * .5, hi) * t * .6) * np.sin(np.pi * t ** .7) ** 2
        return y / np.abs(y).max()

    def put(y, t, g, pan=0.0):
        i = max(0, int(t * SR))
        y = y[:max(0, n - i)]
        o[i:i + len(y), 0] += y * g * (1 - pan)
        o[i:i + len(y), 1] += y * g * (1 + pan)
    t = np.arange(int(.9 * SR)) / SR
    hit = np.sin(2 * np.pi * (46 * t + 66 * (1 - np.exp(-t * 18)) / 18)) * np.exp(-t * 5) + .12 * _band(r.normal(0, 1, len(t)), 150, 900) * np.exp(-t * 40)
    hit /= np.abs(hit).max()
    t = np.arange(int(.05 * SR)) / SR
    tick = _band(r.normal(0, 1, len(t)), 1500, 5000) * np.exp(-t * 120)
    tick /= np.abs(tick).max()
    for b in lay["beats"][1:]:
        at, T = b["f0"] / fps, b["T"]
        if b["mode"] == "board":
            put(whoosh(.7, 200, 2600), at, .13)
            put(hit, at + .6, .30)
        elif T in ("slide", "slide_left", "drop"):
            put(whoosh(.42, 300, 3200), at - .06, .075, .25 if T == "slide_left" else -.25)
        elif T in ("zoom", "grow"):
            put(whoosh(.34, 160, 1500), at - .08, .07)
        elif T == "sweep":
            put(whoosh(.6, 900, 5000), at - .05, .035)
    for x in lay["labels"]:
        put(tick, x["i0"] / fps, .09)
        put(tick, x["i0"] / fps + .09, .06)
    return o


def _wav(path, x):
    with wave.open(path, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())


def sound(mix: str, lay: dict, work: str, out: str, *, music: bool, music_db: float, moves: bool) -> None:
    cmd, graph, names = ["ffmpeg", "-v", "error", "-y", "-i", mix], ["[0:a]aresample=48000[v]"], ["[v]"]
    if music:
        b = bed(lay["duration"]) * 10 ** (music_db / 20)
        for q in lay["beats"]:
            if q["quiet"]:                              # half a second out, the beat in silence, half a second back
                i, j, f = int(q["f0"] / lay["fps"] * SR), int(q["f1"] / lay["fps"] * SR), SR // 2
                a = max(0, i - f)
                b[a:i] *= np.linspace(1, 0, i - a)[:, None]
                b[i:j] = 0
                b[j:j + f] *= np.linspace(0, 1, len(b[j:j + f]))[:, None]
        _wav(os.path.join(work, "bed.wav"), b)
        cmd += ["-i", os.path.join(work, "bed.wav")]
        names.append(f"[{len(names)}:a]")
    if moves:
        _wav(os.path.join(work, "moves.wav"), movement(lay))
        cmd += ["-i", os.path.join(work, "moves.wav")]
        names.append(f"[{len(names)}:a]")
    graph.append("".join(names) + f"amix=inputs={len(names)}:normalize=0:duration=first[m]")

    def render(gain, dst):
        r = subprocess.run(cmd + ["-filter_complex", ";".join(graph) + f";[m]volume={gain:.2f}dB,alimiter=limit=0.84:level=0[o]", "-map", "[o]",
                                  "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", dst], capture_output=True, text=True)
        if r.returncode:
            raise FinishError("the final sound could not be mixed: " + r.stderr[-300:])
        log = subprocess.run(["ffmpeg", "-nostats", "-i", dst, "-af", "ebur128", "-f", "null", "-"], capture_output=True, text=True).stderr
        return float(re.findall(r"I:\s+(-?[\d.]+) LUFS", log)[-1])
    level = render(0.0, out)                            # the bed and the movements shift the loudness, so measure and correct it
    if abs(level + 14) > .4 and level > -60:
        render(max(-6.0, min(6.0, -14 - level)), out)


def report(lay: dict) -> dict:
    """What the finishing edit did, counted, and what the script left out."""
    b = lay["beats"]
    return {"captions": len(lay["caps"]), "show_lines_without_captions": lay["missing_lines"],
            "framed": sum(x["mode"] == "win" for x in b), "full_screen": sum(x["mode"] == "full" for x in b),
            "moving_transitions": sum(bool(x["T"]) for x in b), "chapters": len(lay["chapters"]),
            "labels": len(lay["labels"]), "wide_sources": len(lay.get("wide", []))}


__all__ = ["layout", "paint", "sound", "report", "FinishError", "json"]


if __name__ == "__main__":
    with open(sys.argv[1]) as _f:
        _job = json.load(_f)
    with _slot():
        _part(_job)
