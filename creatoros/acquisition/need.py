"""What each script beat needs to show, read from the script itself.

A writer can say it outright, N[footage find="police car night" scene="rain street"]: ..., or leave it to the line. From
a line alone only plain, picturable things are taken. A line that names a person or place without a find= is not sent
to an outside search: a stranger who shares a character's name would be a false picture, so it gets an original visual.
"""
from __future__ import annotations

import re

from ..production.registry import TREATMENTS

STOP = set("""a an and are as at be been but by can could did do does for from had has have he her him his how i if in into is it its just
like more no not of on one or our out over she so some than that the their them then there these they this those to too under up was we were
what when where which while who why will with would you your about after again all also any because before being between both down each even
every few only other same such very now never ever""".split())
# Plain things a camera can show. Deliberately short: a word that is not here is not guessed at.
PICTURABLE = set("""airport alley ambulance apartment beach bird boat book bridge building bus camera candle car castle cat cave church city
classroom clock cloud coast computer corridor courthouse courtroom crowd desert desk dog door factory farm field fire fireworks fog forest gate
glacier harbour harbor helicopter highway hospital hotel house island keyboard kitchen lake lamp library lighthouse lightning map market money
moon motorway mountain museum newspaper ocean office park phone pier plane police prison rain railway river road roof room school sea ship sky
skyline snow stadium stairs star station statue storm street subway sun sunrise sunset taxi telephone temple tower train tree truck tunnel
typewriter valley volcano warehouse waterfall wave window""".split())


def stem(w: str) -> str:
    w = w.lower()
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    return w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith(("ss", "us", "is")) else w


def words(text: str) -> list[str]:
    return [w for w in re.findall(r"[A-Za-z][A-Za-z'-]*|\d{4}", text or "")]


def terms(text: str) -> list[str]:
    out = []
    for w in words(text):
        s = stem(re.sub(r"'s$", "", w))
        if s not in STOP and len(s) > 2 and s not in out:
            out.append(s)
    return out


def names(text: str) -> list[str]:
    """Capitalised words that do not start a sentence: people, places, titles."""
    out = []
    for sentence in re.split(r"(?<=[.!?:])\s+", text or ""):
        for w in words(sentence)[1:]:
            if w[0].isupper() and w.lower() not in STOP and w not in ("I", "I'm", "I've", "I'll", "I'd"):
                out.append(re.sub(r"'s$", "", w))
    return list(dict.fromkeys(out))


def spec_for(beat: dict, position: int, total: int, params: dict) -> dict:
    p, text = beat.get("params", {}), beat["text"]
    explicit = str(p.get("find") or "").strip()
    called = names(text)
    subject = terms(explicit) if explicit else ([] if called else [t for t in terms(text) if t in PICTURABLE][:2])
    w, h = int(params.get("width", 1280)), int(params.get("height", 720))
    secs = len(text.split()) / 2.75 + 0.2
    if beat["treatment"] == "bite":
        m = re.fullmatch(r"([\d.]+)-([\d.]+)", str(p.get("at", "")))
        secs = float(m.group(2)) - float(m.group(1)) if m else secs
    return {"beat": beat["id"], "text": text, "treatment": beat["treatment"], "subject": subject,
            "subject_from": "the script's find=" if explicit else "a name in the line; not searched outside" if called else "plain things named in the line",
            "names": called, "scene": terms(str(p.get("scene") or "")) if explicit else [], "media": "image" if TREATMENTS[beat["treatment"]].renderer == "still" else "video",
            "stills_ok": beat["treatment"] != "bite", "seconds": round(secs, 2), "aspect": f"{w}:{h}",
            "purpose": "opening" if position == 0 else "closing" if position == total - 1 else "supports the line",
            "optional": str(p.get("optional", "")) in ("1", "true", "yes"), "params": {k: v for k, v in p.items() if k != "shots"}}
