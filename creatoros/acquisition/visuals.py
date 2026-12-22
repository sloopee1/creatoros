"""Original visuals for a beat no permitted footage can serve, made by registered local steps.

Each option says why it fits or not; the first that fits wins, from most to least specific. Everything shown comes from
the script's own words and figures, so a replacement cannot introduce a fact. None of it imitates real footage. A line of
show dialogue is never recreated.
"""
from __future__ import annotations

import re

from .need import STOP, terms, words


def _safe(t: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[\[\]\"\\|=]", " ", t)).strip()


def phrases(text: str, longest: int = 5) -> list[str]:
    """The line cut at its natural pauses, then into short pieces, in order and complete."""
    out = []
    for part in re.split(r"(?<=[,.;:!?])\s+|\s+(?=and |but |because |while |until )", _safe(text)):
        w = part.split()
        while w:
            n = longest if len(w) > longest + 2 else len(w)
            out.append(" ".join(w[:n]))
            w = w[n:]
    return [p for p in out if p][:12]


def key_phrase(text: str) -> str:
    ps = phrases(text)
    return max(ps, key=lambda p: (len([w for w in words(p) if w.lower() not in STOP]), -ps.index(p))).strip(" ,.;:") if ps else ""


def years(text: str) -> list[tuple[str, str]]:
    """Years in the line with the words that follow or precede each."""
    out = []
    for m in re.finditer(r"\b(1[5-9]\d\d|20\d\d)\b", text):
        clause = next((c for c in re.split(r"[,.;!?]|\band\b|\bbut\b|\bthen\b", text) if m.group(0) in c), "")
        lab = _safe(re.sub(r"\b(?:in|by|from|since|until|around)?\s*" + m.group(0), " ", clause, flags=re.I))
        out.append((m.group(0), " ".join(lab.split()[:6])))
    return out if len({y for y, _ in out}) > 1 else []


def options(spec: dict, allowed: set[str]) -> list[dict]:
    from ..production.steps_doc import SCENES
    text, p, out = spec["text"], spec["params"], []

    def add(t, fits, why, params=None):
        if t not in allowed:
            fits, why = False, "this pipeline does not offer it"
        out.append({"treatment": t, "fits": bool(fits), "why": why, "params": params or {}})
    if spec["treatment"] == "bite":
        return [{"treatment": None, "fits": False, "why": "spoken show dialogue cannot be recreated without inventing it", "params": {}}]
    add("chart", bool(p.get("data")), "the line carries its own figures" if p.get("data") else "no figures in the script for this line",
        {k: p[k] for k in ("data", "title", "unit") if k in p})
    ys = years(text)
    add("timeline_graphic", ys, f"the line gives {len(ys)} dates" if ys else "fewer than two dates in the line",
        {"points": "|".join(f"{y}~{lab}" for y, lab in ys)})
    scene = next((s for s in SCENES if s in terms(text) or s in spec["subject"]), None)
    add("generated_image", scene, f"an original drawing of a {scene} exists" if scene else "no original drawing of this subject exists",
        {"scene": scene, "seed": "1"} if scene else {})
    add("kinetic_text", text, "sets the line's own words in motion", {"phrases": "|".join(phrases(text)), "strong": key_phrase(text)})
    add("text_on_screen", text, "shows the line's key phrase", {"text": key_phrase(text)})
    return out


def choose(spec, allowed) -> tuple[dict | None, list[dict]]:
    o = options(spec, allowed)
    return next((x for x in o if x["fits"]), None), o
