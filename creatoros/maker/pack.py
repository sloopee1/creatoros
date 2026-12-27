"""POST-PACK.md: what Hamdan pastes into YouTube, with chapter times read from the video's own cards."""
from __future__ import annotations

import datetime as dt

from . import places


def clock(s: float) -> str:
    s = round(s)
    return f"{s // 60}:{s % 60:02d}"


def chapters(job: dict, cards: list[tuple[str, str, float]]) -> list[tuple[str, str]]:
    """[(time, name)] from [(card id, title, seconds)]. YouTube wants the first at 0:00 and at least 10 seconds between two."""
    p, out = job["post"], []
    for i, title, t in cards:
        if t < 10:
            continue
        if out and t - out[-1][0] < 10:
            continue
        out.append((t, p.get("chapters", {}).get(i, title)))
    return [("0:00", p.get("opening") or job["title"])] + [(clock(t), n) for t, n in out]


def text(job: dict, file: str, seconds: float, cards: list) -> str:
    p, at = job["post"], dt.datetime.fromisoformat(job["slot"]).astimezone(places.tz())
    ch = "Chapters\n" + "\n".join(f"{t} {n}" for t, n in chapters(job, cards))
    out = [f"# {job['channel']}: {job['title']}, post pack", "", f"**File:** {file} ({clock(seconds)})",
           f"**Slot:** {at:%a} {at.day} {at:%b %Y, %H:%M} Sydney. Upload Private, wait for YouTube's copyright check, then Schedule."]
    if p.get("before"):
        out.append(f"**Before it goes public:** {p['before']}")
    T = job["thumbnails"]
    out += ["", "## Title", job["title"], "", "## Thumbnails" + (" (Test & Compare)" if len(T) > 1 else ""), *(f"- {t['role']}: {t['file']}" for t in T), "",
            "## Description (paste exactly)", p["description"].replace("{chapters}", ch).strip(), "", "## Tags", ", ".join(p["tags"]), "", "## Settings",
            *(f"- {s}" for s in p.get("settings") or ["Film & Animation. Not made for kids. Altered content: No"])]
    if p.get("pinned"):
        out.append(f"- Pinned comment: \"{p['pinned']}\"")
    return "\n".join(out) + "\n"
