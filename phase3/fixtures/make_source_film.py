"""Make 'The Keeper', an original 75-second test episode for the clip-commentary pipeline.

Own work, made by this script: coded pictures and placeholder voices (espeak-ng). It stands in for show
footage so the pipeline can be proven end to end without any footage whose rights are unclear.
Hard cuts between shots (so scene detection has real boundaries), camera motion inside shots, and
three dialogue lines that the commentary plays as bites.

    python phase3/fixtures/make_source_film.py OUT.mp4
"""
import math
import os
import subprocess
import sys
import tempfile

import numpy as np
from PIL import Image, ImageDraw

W, H, FPS = 1280, 720, 24
OUT = sys.argv[1] if len(sys.argv) > 1 else "keeper.mp4"

# (seconds, scene, speaker or None, line)
SHOTS = [
    (4.0, "ext_night", None, None),
    (3.5, "sea_storm", None, None),
    (4.0, "door", None, None),
    (4.5, "stairs_keeper", "keeper", "Nobody has climbed these stairs in forty years."),
    (3.0, "lamp", None, None),
    (4.0, "room_two", None, None),
    (3.5, "boat", None, None),
    (3.5, "window", None, None),
    (4.5, "visitor", "visitor", "Then who has been lighting the lamp every night?"),
    (3.0, "clock", None, None),
    (4.0, "ext_dawn", None, None),
    (3.5, "map_table", None, None),
    (3.0, "lamp_close", None, None),
    (5.0, "keeper_close", "keeper", "The light does not need a keeper. It needs a reason."),
    (4.0, "sea_calm", None, None),
    (4.0, "stairs_empty", None, None),
    (3.5, "ext_day", None, None),
    (4.0, "end_beam", None, None),
]
VOICES = {"keeper": ("en-gb+m1", 140), "visitor": ("en-us+f3", 160)}
PALETTE = {
    "ext_night": ((8, 12, 30), (40, 44, 80)), "sea_storm": ((30, 34, 44), (70, 80, 96)),
    "door": ((40, 30, 24), (90, 70, 50)), "stairs_keeper": ((30, 26, 22), (110, 90, 70)),
    "lamp": ((60, 40, 10), (200, 150, 60)), "room_two": ((28, 30, 40), (100, 96, 90)),
    "boat": ((40, 70, 110), (170, 160, 140)), "window": ((20, 24, 40), (60, 70, 110)),
    "visitor": ((34, 28, 40), (120, 100, 110)), "clock": ((50, 40, 30), (150, 130, 100)),
    "ext_dawn": ((90, 70, 110), (240, 170, 120)), "map_table": ((60, 46, 30), (170, 140, 100)),
    "lamp_close": ((90, 60, 10), (255, 200, 90)), "keeper_close": ((26, 22, 20), (100, 80, 64)),
    "sea_calm": ((80, 120, 160), (200, 210, 210)), "stairs_empty": ((26, 24, 22), (90, 80, 70)),
    "ext_day": ((110, 160, 210), (220, 230, 235)), "end_beam": ((6, 8, 20), (30, 30, 60)),
}


def grad(top, bottom):
    k = np.linspace(0, 1, H)[:, None, None]
    g = np.array(top)[None, None, :] * (1 - k) + np.array(bottom)[None, None, :] * k
    return np.repeat(g, W, axis=1).astype(np.uint8)


BG = {k: grad(*v) for k, v in PALETTE.items()}


def figure(d, x, y, s, col, mouth_open):
    d.ellipse((x - 26 * s, y - 120 * s, x + 26 * s, y - 68 * s), fill=(230, 200, 170))
    d.rounded_rectangle((x - 34 * s, y - 70 * s, x + 34 * s, y + 40 * s), 14, fill=col)
    d.ellipse((x - 12 * s, y - 104 * s, x - 4 * s, y - 96 * s), fill=(20, 20, 20))
    d.ellipse((x + 4 * s, y - 104 * s, x + 12 * s, y - 96 * s), fill=(20, 20, 20))
    h = (6 if mouth_open else 1.5) * s
    d.ellipse((x - 9 * s, y - 86 * s - h / 2, x + 9 * s, y - 86 * s + h / 2), fill=(90, 30, 30))


def draw(scene, t, d_, speaking):
    im = Image.fromarray(BG[scene])
    d = ImageDraw.Draw(im, "RGBA")
    pan = int(40 * t)
    mouth = speaking and (int(t * 9) % 2 == 0)
    if scene.startswith("ext") or scene == "end_beam":
        sea = int(H * 0.7)
        d.rectangle((0, sea, W, H), fill=(14, 22, 40) if scene != "ext_day" else (60, 110, 150))
        cx = 820 - pan
        d.polygon([(cx - 34, sea), (cx + 34, sea), (cx + 20, 200), (cx - 20, 200)], fill=(230, 222, 206))
        d.rectangle((cx - 26, 150, cx + 26, 200), fill=(255, 230, 150))
        a = t * 0.9 + (0 if scene != "end_beam" else 2)
        L = 1600
        d.polygon([(cx, 175), (cx + L * math.cos(a - .08), 175 + L * math.sin(a - .08)),
                   (cx + L * math.cos(a + .08), 175 + L * math.sin(a + .08))], fill=(255, 240, 190, 70))
    elif scene.startswith("sea") or scene == "boat":
        for r in range(16):
            y = 300 + r * 28
            pts = [(x, y + (8 + r) * math.sin(x / 70 + t * (3 if scene == "sea_storm" else 1) + r)) for x in range(0, W + 40, 40)]
            d.line(pts, fill=(200, 210, 230, 120), width=3)
        if scene == "boat":
            bx = 300 + pan * 3
            d.polygon([(bx - 80, 420), (bx + 80, 420), (bx + 60, 450), (bx - 60, 450)], fill=(50, 34, 26))
            d.line((bx, 420, bx, 300), fill=(60, 50, 40), width=5)
    elif "stairs" in scene:
        for k in range(12):
            y = 700 - k * 50 + (pan % 50)
            d.rectangle((300 + k * 30, y, 980 - k * 30, y + 12), fill=(150, 130, 110))
        if scene == "stairs_keeper":
            figure(d, 640, 520, 1.6, (60, 70, 110), mouth)
    elif scene in ("lamp", "lamp_close"):
        r = 120 if scene == "lamp" else 220
        glow = 0.6 + 0.4 * math.sin(t * 4)
        d.ellipse((640 - r, 360 - r, 640 + r, 360 + r), fill=(255, 220, 120, int(200 * glow)))
        d.rectangle((600, 360 + r, 680, 700), fill=(80, 70, 60))
    elif scene in ("visitor", "keeper_close", "room_two"):
        d.rectangle((0, 560, W, H), fill=(60, 48, 40))
        if scene == "visitor":
            figure(d, 560 + pan // 2, 520, 1.9, (140, 40, 50), mouth)
        elif scene == "keeper_close":
            figure(d, 640, 640, 3.0, (60, 70, 110), mouth)
        else:
            figure(d, 420, 520, 1.5, (60, 70, 110), False)
            figure(d, 860, 520, 1.5, (140, 40, 50), False)
    elif scene == "door":
        d.rectangle((520 - pan // 3, 160, 760 - pan // 3, 700), fill=(70, 46, 30))
        d.ellipse((720 - pan // 3, 420, 736 - pan // 3, 436), fill=(220, 190, 90))
    elif scene == "window":
        d.rectangle((400, 140, 880, 560), fill=(18, 22, 44))
        d.line((640, 140, 640, 560), fill=(90, 80, 70), width=10)
        d.line((400, 350, 880, 350), fill=(90, 80, 70), width=10)
        d.ellipse((700 - pan, 200, 740 - pan, 240), fill=(240, 240, 220))
    elif scene == "clock":
        d.ellipse((440, 160, 840, 560), fill=(230, 220, 200))
        a = t * 2
        d.line((640, 360, 640 + 150 * math.sin(a), 360 - 150 * math.cos(a)), fill=(30, 30, 30), width=8)
        d.line((640, 360, 640 + 100 * math.sin(a / 12), 360 - 100 * math.cos(a / 12)), fill=(30, 30, 30), width=12)
    elif scene == "map_table":
        d.polygon([(200, 300), (1080, 300), (1200, 700), (80, 700)], fill=(120, 90, 60))
        d.rectangle((420 + pan // 4, 360, 860 + pan // 4, 600), fill=(220, 200, 160))
        d.line((480 + pan // 4, 420, 800 + pan // 4, 540), fill=(160, 40, 40), width=5)
    return np.asarray(im)


def main():
    tmp = tempfile.mkdtemp()
    sr = 48000
    total = sum(s[0] for s in SHOTS)
    audio = np.zeros(int(total * sr) + sr, np.float32)
    rng = np.random.default_rng(5)
    t0 = 0.0
    # audio first (ffmpeg reads the wav after the pipe opens, so write it before frames)
    for dur, scene, who, line in SHOTS:
        amb = rng.normal(0, 0.004 if "sea" in scene or scene.startswith("ext") else 0.0015, int(dur * sr)).astype(np.float32)
        audio[int(t0 * sr):int(t0 * sr) + len(amb)] += amb
        if who:
            v, rate = VOICES[who]
            w = os.path.join(tmp, "l.wav")
            subprocess.run(["espeak-ng", "-v", v, "-s", str(rate), "-w", w, line], check=True)
            raw = subprocess.run(["ffmpeg", "-v", "error", "-i", w, "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"],
                                 capture_output=True, check=True).stdout
            s = np.frombuffer(raw, np.float32) * 0.8
            i = int((t0 + 0.4) * sr)
            audio[i:i + len(s)] += s[: len(audio) - i]
        t0 += dur
    import wave
    with wave.open(os.path.join(tmp, "a.wav"), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(sr)
        f.writeframes((np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes())
    p = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS),
                          "-i", "-", "-i", os.path.join(tmp, "a.wav"), "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                          "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", "-shortest", OUT], stdin=subprocess.PIPE)
    for dur, scene, who, line in SHOTS:
        n = round(dur * FPS)
        for i in range(n):
            p.stdin.write(draw(scene, i / FPS, dur, who is not None).tobytes())
    p.stdin.close()
    p.wait()
    print(OUT, round(total, 2), "s")


if __name__ == "__main__":
    main()
