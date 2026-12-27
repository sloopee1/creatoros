"""Segment renderers and the built-in treatments.

A renderer turns one segment spec into a picture-only video file with exactly the number of frames
the spec asks for. All segments of a production share codec, size, frame rate and time base, so the
final assembly can join them without re-encoding. Every renderer is deterministic: the same spec and
the same input files give the same frames.
"""
from __future__ import annotations

import math
import os
import subprocess

from .registry import RENDERERS, Treatment, renderer, treatment

RENDERER_VERSION = 1   # part of every segment's cache key: bump it and every segment renders again


def font(size: int, bold: bool = True):
    from PIL import ImageFont
    for p in ("/usr/share/fonts/opentype/inter/Inter-Bold.otf" if bold else "/usr/share/fonts/opentype/inter/Inter-Regular.otf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()


def encode_args(spec) -> list[str]:
    fps = spec["fps"]
    return ["-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-r", str(fps),
            "-video_track_timescale", str(fps * 512), "-g", str(fps * 2), "-frames:v", str(spec["frames"]),
            "-movflags", "+faststart"]


def _ff(args: list[str]) -> None:
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", *args], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("ffmpeg failed: " + r.stderr.strip()[-400:])


def _motion_scale(spec, w, h) -> str:
    """Scale-and-crop to fill the frame, with an optional slow push in."""
    d = spec["frames"] / spec["fps"]
    m = spec["params"].get("motion", "none")
    if m == "push_inside":                          # a widescreen source keeps its black bars still and only the picture moves
        ih = int(round(w / 2.388 / 2)) * 2
        return (f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},crop={w}:{ih},"
                f"scale=w='{w}*(1+0.06*t/{max(d, 0.01)})':h=-2:eval=frame,crop={w}:{ih},pad={w}:{h}:0:{(h - ih) // 4 * 2}")
    amt = {"push": 0.06, "push_fast": 0.12}.get(m, 0.0)
    if amt:
        return (f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},"
                f"scale=w='{w}*(1+{amt}*t/{max(d, 0.01)})':h=-2:eval=frame,crop={w}:{h}")
    return f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}"


@renderer("footage")
def r_footage(spec, media, out, work):
    """A range of a source video. Holds the last frame if the source runs out (flagged by the plan)."""
    w, h = spec["size"]
    src = media["src"]
    start = float(spec["params"]["in"])
    d = spec["frames"] / spec["fps"]
    if spec["params"].get("freeze"):
        return _freeze(spec, src, start, out, work)
    vf = f"fps={spec['fps']},{_motion_scale(spec, w, h)},tpad=stop=-1:stop_mode=clone,setsar=1,format=yuv420p"
    hold = spec["params"].get("hold_from")           # picture stops here and the last frame stays; the sound goes on
    take = max(0.04, float(hold) - start) if hold is not None else d + 0.5
    if n := spec["params"].get("hold_frames"):       # freeze the last n frames, counted exactly; a slow push goes on over them
        vf = vf.replace(f"fps={spec['fps']},", f"fps={spec['fps']},trim=end_frame={spec['frames'] - int(n)},tpad=stop=-1:stop_mode=clone,", 1)
    _ff(["-ss", f"{start:.3f}", "-t", f"{take:.3f}", "-i", src, "-vf", vf, *encode_args(spec), out])


def _freeze(spec, src, start, out, work):
    """One frame held with a slow push in; a hand-drawn ring closes around the chosen point in the first half second."""
    from PIL import Image, ImageDraw
    w, h = spec["size"]
    png = os.path.join(work, "freeze.png")
    _ff(["-ss", f"{start:.3f}", "-i", src, "-frames:v", "1", "-vf",
         f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}", png])
    im = Image.open(png).convert("RGB")
    ring, n, fps = spec["params"].get("ring"), spec["frames"], spec["fps"]
    p = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", str(fps), "-i", "-",
                          "-vf", "format=yuv420p", *encode_args(spec), out], stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    lay = None
    for i in range(n):
        f = im
        if ring:
            k = min(1.0, (i / fps) / 0.45)
            if k < 1 or lay is None:
                q = Image.new("RGBA", (w * 2, h * 2), (0, 0, 0, 0))
                cx, cy, r = ring[0] * w * 2, ring[1] * h * 2, ring[2] * h * 2
                ImageDraw.Draw(q).arc((cx - r * 1.12, cy - r, cx + r * 1.12, cy + r), -110, -110 + 372 * k, fill=(214, 22, 34, 255), width=max(8, h // 60))
                q = q.resize((w, h), Image.LANCZOS)
                lay = q if k == 1 else None
            f = im.copy()
            f.paste(q, (0, 0), q)
        z = 1 + 0.05 * i / max(1, n)
        cw, ch = w / z, h / z
        f = f.resize((w, h), Image.BICUBIC, box=((w - cw) / 2, (h - ch) / 2, (w + cw) / 2, (h + ch) / 2))
        p.stdin.write(f.tobytes())
    p.stdin.close()
    err = p.stderr.read().decode()
    if p.wait() != 0:
        raise RuntimeError("ffmpeg failed: " + err[-400:])


def _card_image(spec, path, w, h):
    from PIL import Image, ImageDraw
    p = spec["params"]
    bg = tuple(p.get("bg", (16, 16, 20)))
    fg = tuple(p.get("fg", (240, 232, 214)))
    accent = tuple(p.get("accent", (193, 18, 31)))
    im = Image.new("RGB", (w, h), bg)
    d = ImageDraw.Draw(im)
    title = p.get("text", "").upper()
    size = int(h * 0.12)
    f = font(size)
    while d.textlength(title, font=f) > w * 0.86 and size > 12:
        size -= 4
        f = font(size)
    tw = d.textlength(title, font=f)
    y = h / 2 - size * 0.6
    if p.get("label"):
        fl = font(int(h * 0.04))
        lw = d.textlength(p["label"], font=fl)
        d.text(((w - lw) / 2, y - h * 0.08), p["label"], font=fl, fill=accent)
    d.text(((w - tw) / 2, y), title, font=f, fill=fg)
    d.rectangle(((w - w * 0.12) / 2, y + size * 1.35, (w + w * 0.12) / 2, y + size * 1.35 + max(3, h // 160)), fill=accent)
    im.save(path)


def _still(spec, image, out, w, h, motion):
    n, fps = spec["frames"], spec["fps"]
    if motion in ("push", "kenburns"):
        z = f"min(1+0.0010*on,1.{'12' if motion == 'kenburns' else '06'})"
        pan = "x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'" if motion == "push" else "x='(iw-iw/zoom)*on/{n}':y='ih/2-(ih/zoom/2)'".format(n=max(n, 1))
        vf = (f"scale={w * 2}:{h * 2}:force_original_aspect_ratio=increase,crop={w * 2}:{h * 2},"
              f"zoompan=z='{z}':{pan}:d={n}:s={w}x{h}:fps={fps},setsar=1,format=yuv420p")
        _ff(["-loop", "1", "-framerate", str(fps), "-i", image, "-vf", vf, *encode_args(spec), out])
    else:
        vf = f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},setsar=1,format=yuv420p"
        _ff(["-loop", "1", "-framerate", str(fps), "-i", image, "-vf", vf, *encode_args(spec), out])


@renderer("title_card")
def r_title(spec, media, out, work):
    w, h = spec["size"]
    img = os.path.join(work, "card.png")
    _card_image(spec, img, w, h)
    _still(spec, img, out, w, h, spec["params"].get("motion", "push"))


@renderer("still")
def r_still(spec, media, out, work):
    w, h = spec["size"]
    _still(spec, media["image"], out, w, h, spec["params"].get("motion", "kenburns"))


@renderer("chart_bars")
def r_chart(spec, media, out, work):
    """A coded bar chart whose bars grow in. Values come from the beat, which cites its source."""
    from PIL import Image, ImageDraw
    w, h = spec["size"]
    p = spec["params"]
    data = p["data"]                                   # [[label, value], ...]
    unit = p.get("unit", "")
    top = max(v for _, v in data) or 1
    n, fps = spec["frames"], spec["fps"]
    proc = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}",
                             "-r", str(fps), "-i", "-", "-vf", "format=yuv420p", *encode_args(spec), out],
                            stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    fl, ft = font(int(h * 0.035)), font(int(h * 0.055))
    left, right, base, ceil = w * 0.12, w * 0.92, h * 0.82, h * 0.24
    bw = (right - left) / len(data) * 0.62
    for i in range(n):
        k = min(1.0, (i / fps) / 1.2)
        k = 1 - (1 - k) ** 3
        im = Image.new("RGB", (w, h), (14, 16, 22))
        d = ImageDraw.Draw(im)
        d.text((left, h * 0.08), p.get("title", ""), font=ft, fill=(240, 232, 214))
        d.line((left, base, right, base), fill=(120, 120, 130), width=2)
        for j, (lab, v) in enumerate(data):
            x = left + (j + 0.19) * (right - left) / len(data)
            y = base - (base - ceil) * (v / top) * k
            d.rectangle((x, y, x + bw, base), fill=(193, 18, 31) if j == len(data) - 1 else (200, 190, 170))
            d.text((x, base + h * 0.02), str(lab), font=fl, fill=(220, 214, 200))
            if k > 0.95:
                d.text((x, y - h * 0.05), f"{v:g}{unit}", font=fl, fill=(240, 232, 214))
        if p.get("source_note"):
            d.text((left, h * 0.93), p["source_note"], font=font(int(h * 0.022), bold=False), fill=(130, 130, 140))
        proc.stdin.write(im.tobytes())
    proc.stdin.close()
    err = proc.stderr.read().decode()
    if proc.wait() != 0:
        raise RuntimeError("ffmpeg failed: " + err[-400:])


@renderer("broken_for_tests")
def r_broken(spec, media, out, work):
    raise RuntimeError("deliberately broken renderer")


# -- built-in treatments --------------------------------------------------------------------------

for _t in [
    Treatment("footage", "Existing footage under narration", ("video_asset",), "narration", ("push", "none", "push_inside"),
              ("cut",), "narration_over", "footage", "asset_rights", ()),
    Treatment("bite", "A clip played with its own sound", ("video_asset",), "source", ("none", "push"),
              ("cut",), "source_audio", "footage", "asset_rights", ()),
    Treatment("title_card", "Typography card", (), "fixed", ("push", "none"), ("cut",), "silent",
              "title_card", "own_work", ("static_ok",), {"seconds": 1.6}),
    Treatment("text_on_screen", "Typography under narration", (), "narration", ("push", "none"), ("cut",),
              "narration_over", "title_card", "own_work", ("static_ok",)),
    Treatment("still_image", "A still image with slow camera motion", ("image",), "narration",
              ("kenburns", "push", "none"), ("cut",), "narration_over", "still", "asset_rights", ("static_ok",)),
    Treatment("stock_image", "Licensed stock still with motion", ("image",), "narration", ("kenburns", "push"),
              ("cut",), "narration_over", "still", "asset_rights", ("static_ok",)),
    Treatment("generated_image", "An image made by a generation step", ("generated_visual",), "narration",
              ("kenburns", "push", "none"), ("cut",), "narration_over", "still", "own_work", ("static_ok",)),
    Treatment("chart", "Coded chart animation", (), "narration", ("none",), ("cut",), "narration_over",
              "chart_bars", "own_work", ("static_ok",)),
]:
    treatment(_t)


def frames_between(t0: float, t1: float, fps: int) -> int:
    """Frames for a segment from t0 to t1, counted on the whole-video grid so lengths never drift."""
    return round(t1 * fps) - round(t0 * fps)


def ceil_frames(seconds: float, fps: int) -> int:
    return max(1, math.ceil(seconds * fps - 1e-6))


__all__ = ["RENDERERS", "RENDERER_VERSION", "frames_between"]
