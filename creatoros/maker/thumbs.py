"""Thumbnails, painted from the job's own description: a ground, then stills, cut-outs, bars, lines and words on top of it.

A cut-out of a person arrives as a picture with a clear background; CreatorOS holds no model that could make one. Sizes and places
are on a 1280 by 720 picture."""
from __future__ import annotations

import io
import pathlib
import re
import subprocess

from .cards import FDIR
from .job import COLOUR, PICTURE

W, H, MOST = 1280, 720, 2_000_000
FONTS = {"inter": "InterDisplay-Black.otf", "block": "ArchivoBlack-Regular.ttf", "marker": "PermanentMarker-Regular.ttf"}
GROUND = {"colour", "glow", "still", "picture"}
IMAGE = {"clip", "at", "picture", "crop", "bright", "contrast", "colour", "sharpen"}
LAYER = {"image": {"image", "height", "x", "y", "outline", "outline_colour", "shadow", "fade", "shape", "turn"}, "box": {"box", "fill", "round"},
         "line": {"line", "fill", "width"}, "text": {"text", "size", "x", "y", "fill", "edge", "edge_width", "font", "from", "turn"}}


def sources(t: dict) -> list[dict]:
    out = [t["ground"]["image"]] if isinstance(t.get("ground"), dict) and isinstance(t["ground"].get("image"), dict) else []
    out += [x["image"] for x in t.get("layers") or [] if isinstance(x, dict) and isinstance(x.get("image"), dict)]
    return [x for x in out if "clip" in x or "picture" in x]


def problems(t: dict) -> list[str]:
    out = []
    num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)  # noqa: E731
    if set(t) - {"role", "file", "ground", "layers"} or not t.get("role"):
        out.append("it holds role, file, ground and layers")
    if not re.fullmatch(r"THUMB_[A-Za-z0-9_]{1,50}\.jpg", str(t.get("file"))):
        out.append("its file name must look like THUMB_A_who_got_him.jpg")
    g = t.get("ground")
    if not isinstance(g, dict) or len(g) != 1 or next(iter(g)) not in ("colour", "glow", "image"):
        out.append("ground is one of: colour, glow (two colours) or image")
    else:
        for c in ([g["colour"]] if "colour" in g else g.get("glow", [])):
            if not COLOUR.fullmatch(str(c)):
                out.append(f"'{c}' is not a colour like #D62D28")
        if "glow" in g and len(g["glow"]) != 2:
            out.append("glow needs two colours, the middle and the edge")

    def image(x):
        if not isinstance(x, dict) or set(x) - IMAGE or ("clip" in x) == ("picture" in x):
            out.append("an image is a clip with at (seconds), or a picture")
        elif "clip" in x and not num(x.get("at")):
            out.append("an image from a clip needs at, the second to take")
        elif "picture" in x and not PICTURE.fullmatch(str(x["picture"])):
            out.append(f"'{x['picture']}' is not a plain picture name")
        if isinstance(x, dict) and "crop" in x and not (isinstance(x["crop"], list) and len(x["crop"]) == 4 and all(map(num, x["crop"])) and x["crop"][2] > x["crop"][0] and x["crop"][3] > x["crop"][1]):
            out.append("crop is [left, top, right, bottom] on the still")
    if isinstance(g, dict) and "image" in g:
        image(g["image"])
    if not t.get("layers"):
        out.append("it has no layers")
    for x in t.get("layers") or []:
        kind = [k for k in LAYER if isinstance(x, dict) and k in x]
        if len(kind) != 1 or set(x) - LAYER[kind[0]]:
            out.append("a layer is one of: image, box, line, text, with the details the format lists")
            continue
        if kind[0] == "image":
            image(x["image"])
            if x.get("fade") and not (isinstance(x["fade"], list) and len(x["fade"]) == 3 and COLOUR.fullmatch(str(x["fade"][2]))):
                out.append("fade is [where it is all colour, where it is all picture, the colour]")
            if x.get("shape") and not (isinstance(x["shape"], list) and len(x["shape"]) >= 3):
                out.append("shape is a list of at least three corners")
        elif kind[0] == "text":
            if not (isinstance(x["text"], str) and x["text"].strip() and num(x.get("size")) and 10 <= x["size"] <= 500):
                out.append("text needs words and a size")
            if x.get("font", "inter") not in FONTS:
                out.append(f"font is one of {', '.join(FONTS)}")
        elif not (isinstance(x[kind[0]], list) and len(x[kind[0]]) == 4 and all(map(num, x[kind[0]]))):
            out.append(f"{kind[0]} is [left, top, right, bottom]")
        for k in ("fill", "edge", "outline_colour"):
            if k in x and not COLOUR.fullmatch(str(x[k])):
                out.append(f"'{x[k]}' is not a colour like #FFFFFF")
    return list(dict.fromkeys(out))


def _rgb(c):
    return tuple(int(c[i:i + 2], 16) for i in (1, 3, 5))


def _image(x, files, pictures):
    from PIL import Image, ImageEnhance, ImageFilter
    if "clip" in x:
        r = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{x['at']}", "-i", str(files[x["clip"]]), "-frames:v", "1", "-vf", "scale=1920:-2", "-f", "image2pipe", "-c:v", "png", "-"],
                           capture_output=True).stdout
        if not r:
            raise RuntimeError(f"the clip {x['clip']} has no picture at {x['at']} seconds for the thumbnail")
        im = Image.open(io.BytesIO(r)).convert("RGBA")
    else:
        im = Image.open(pictures / x["picture"]).convert("RGBA")
    if x.get("crop"):
        im = im.crop(tuple(map(int, x["crop"])))
    a, c = im.getchannel("A"), im.convert("RGB")
    c = ImageEnhance.Color(ImageEnhance.Contrast(ImageEnhance.Brightness(c).enhance(x.get("bright", 1))).enhance(x.get("contrast", 1))).enhance(x.get("colour", 1))
    if x.get("sharpen"):
        c = c.filter(ImageFilter.UnsharpMask(2, 60, 2))
    c.putalpha(a)
    return c


def paint(t: dict, files: dict, pictures: pathlib.Path, out: pathlib.Path) -> None:
    import numpy as np
    from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont
    g = t["ground"]
    if "image" in g:
        cv = _image(g["image"], files, pictures).resize((W, H), Image.LANCZOS).convert("RGB").convert("RGBA")
    elif "glow" in g:
        yy, xx = np.mgrid[0:H, 0:W]
        k = np.clip(np.hypot((xx - 880) / 900, (yy - 330) / 620), 0, 1)[..., None]
        cv = Image.fromarray((np.array(_rgb(g["glow"][0])) * (1 - k) + np.array(_rgb(g["glow"][1])) * k).astype(np.uint8)).convert("RGBA")
    else:
        cv = Image.new("RGBA", (W, H), _rgb(g["colour"]) + (255,))
    for x in t["layers"]:
        d = ImageDraw.Draw(cv)
        if "box" in x:
            d.rounded_rectangle(tuple(x["box"]), x.get("round", 0), fill=_rgb(x.get("fill", "#000000")))
        elif "line" in x:
            d.line(tuple(x["line"]), fill=_rgb(x.get("fill", "#FFFFFF")), width=int(x.get("width", 16)))
        elif "text" in x:
            f, e = ImageFont.truetype(str(FDIR / FONTS[x.get("font", "inter")]), int(x["size"])), int(x.get("edge_width", 12 if "edge" in x else 0))
            lay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            ImageDraw.Draw(lay).text((x.get("x", 0), x.get("y", 0)), x["text"], font=f, fill=_rgb(x.get("fill", "#FFFFFF")), stroke_width=e, stroke_fill=_rgb(x.get("edge", "#000000")),
                                     anchor={"left": None, "middle": "mm", "left middle": "lm"}.get(x.get("from", "left")))
            cv.alpha_composite(lay.rotate(x["turn"], resample=Image.BICUBIC, center=(x.get("x", 0), x.get("y", 0))) if x.get("turn") else lay)
        else:
            im = _image(x["image"], files, pictures)
            h = int(x.get("height", H))
            im = im.resize((max(1, round(im.width * h / im.height)), h), Image.LANCZOS)
            if x.get("turn"):
                im = im.rotate(x["turn"], expand=True, resample=Image.BICUBIC)
            P = 60                                  # room, so an outline does not end at the picture's edge
            p = Image.new("RGBA", (W + 2 * P, H + 2 * P), (0, 0, 0, 0))
            p.paste(im, (int(x.get("x", 0)) + P, int(x.get("y", 0)) + P), im)
            a = p.getchannel("A")
            if x.get("shape"):
                m = Image.new("L", p.size, 0)
                ImageDraw.Draw(m).polygon([(u + P, v + P) for u, v in x["shape"]], fill=255)
                a = ImageChops.multiply(a, m)
                p.putalpha(a)
            layers = []
            if x.get("shadow"):
                s = Image.new("RGBA", p.size, (0, 0, 0, 0))
                s.putalpha(ImageChops.offset(a.filter(ImageFilter.GaussianBlur(22)), 14, 10).point(lambda v: int(v * .6)))
                layers.append(s)
            if x.get("outline"):
                o = Image.new("RGBA", p.size, _rgb(x.get("outline_colour", "#FFFFFF")) + (0,))
                o.putalpha(a.point(lambda v: 255 if v > 110 else 0).filter(ImageFilter.MaxFilter(int(x["outline"]) * 2 + 1)).filter(ImageFilter.GaussianBlur(1)))
                layers.append(o)
            for q in (*layers, p):
                cv.alpha_composite(q.crop((P, P, P + W, P + H)))
            if x.get("fade"):
                x0, x1, c = x["fade"]
                k = np.clip((x1 - np.arange(W)) / (x1 - x0), 0, 1)[None, :, None]
                k = k * k * (3 - 2 * k)
                cv = Image.fromarray((np.array(cv.convert("RGB")) * (1 - k) + np.array(_rgb(c)) * k).astype(np.uint8)).convert("RGBA")
    for q in (93, 88, 82, 74):
        b = io.BytesIO()
        cv.convert("RGB").save(b, "JPEG", quality=q)
        if b.tell() < MOST:
            break
    tmp = out.with_name(out.name + ".part")
    tmp.write_bytes(b.getvalue())
    tmp.replace(out)
