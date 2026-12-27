"""Everything that is particular to the machine this runs on: folders, limits and times. All of it can be set from outside
through the environment, and nothing else in the maker names a folder. Moving to a server means changing these."""
from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
import re
from zoneinfo import ZoneInfo

SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,60}")
VIDEO_CHARACTERS = 13000       # the most one video may use of the voice plan, however often it is changed
KEEP_SPARE = 1000              # always left on the plan
PAINTERS = 2                   # more than two at once ran the PC out of memory (26 Dec 2026)
MIN_FREE_GB = 8                # a video needs about 2 GB while it is made


def _p(env: str, default: str) -> pathlib.Path:
    return pathlib.Path(os.environ.get(env, default))


def episodes() -> pathlib.Path:
    return _p("CREATOROS_EPISODES", "/episodes")


def jobs() -> pathlib.Path:
    return episodes() / "_jobs"


def control() -> pathlib.Path:
    return episodes() / "_control"


def clips() -> pathlib.Path:
    return _p("CREATOROS_CLIPS", "/clips")


def work() -> pathlib.Path:
    """Pieces that can always be painted again. Never holds anything paid for."""
    return _p("CREATOROS_MAKING", "/making")


def saved_voice() -> pathlib.Path:
    """Lines voiced for videos made from the Episodes page. Read only here."""
    return _p("CREATOROS_VOICE_SAVED", "/data/voice-saved")


def tz() -> ZoneInfo:
    return ZoneInfo(os.environ.get("CREATOROS_TZ", "Australia/Sydney"))


def held_back() -> dict | None:
    """Characters kept for one coming video until it is voiced: CREATOROS_VOICE_HOLD="ep07-finale:13000". Hamdan's rule of
    27 Dec 2026 is 13,000 for the finale verdict (Sat 2 Jan). It ends by itself once that video exists."""
    m = re.fullmatch(r"([a-z0-9-]+):(\d+)", os.environ.get("CREATOROS_VOICE_HOLD", "ep07-finale:13000"))
    if not m:
        return None
    slug, n = m.group(1), int(m.group(2))
    d = episodes() / slug
    if any(d.glob("*_FINAL.mp4")) if d.is_dir() else False:
        return None
    return None if read(jobs() / slug / "status.json").get("voiced") else {"slug": slug, "characters": n}


# Claude's own runs, as scheduled on 27 Dec 2026 (claude/vault/daily-sop.md). CreatorOS cannot start or see them; it only
# knows when they are due. "every" is each day; otherwise the first three letters of the day.
def claude_runs() -> list[tuple[str, str, str]]:
    out = []
    for x in os.environ.get("CREATOROS_CLAUDE_RUNS", "every 02:11 the nightly run;sun 13:38 the Sunday research").split(";"):
        m = re.fullmatch(r"(every|mon|tue|wed|thu|fri|sat|sun) (\d\d:\d\d) (.+)", x.strip().lower().replace("sunday", "Sunday"), re.I)
        if m:
            out.append((m.group(1).lower(), m.group(2), m.group(3)))
    return out


def next_claude_run(now: dt.datetime | None = None) -> tuple[dt.datetime, str] | None:
    now, best = (now or dt.datetime.now(dt.timezone.utc)).astimezone(tz()), None
    for day, hm, name in claude_runs():
        h, m = map(int, hm.split(":"))
        for k in range(9):
            at = dt.datetime.combine(now.date() + dt.timedelta(days=k), dt.time(h, m), tz())
            if at > now and day in ("every", f"{at:%a}".lower()):
                if best is None or at < best[0]:
                    best = (at, name)
                break
    return best


def read(path: pathlib.Path, default=None):
    """A JSON file, or the default when it is missing or half written."""
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {} if default is None else default


def write(path: pathlib.Path, body) -> None:
    """In one step: whoever reads it sees the old file or the new one, never half of one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    t = path.with_name(f".{path.name}.{os.getpid()}.part")
    t.write_text(json.dumps(body, indent=1, ensure_ascii=False) if not isinstance(body, str) else body, encoding="utf-8")
    for n in range(5):                      # Windows refuses to replace a file while someone has it open
        try:
            t.replace(path)
            return
        except PermissionError:
            if n == 4:
                raise
            import time
            time.sleep(.2 * (n + 1))


def clip_files() -> dict[str, pathlib.Path]:
    """Every official clip held, by its YouTube id: ID.mp4 in a src or library folder."""
    out, root = {}, clips()
    for f in sorted(root.rglob("*.mp4")) if root.is_dir() else []:
        if re.fullmatch(r"[\w-]{11}", f.stem) and re.search(r"/src[^/]*/|/library/", "/" + f.relative_to(root).as_posix()):
            out.setdefault(f.stem, f)
    return out


# What a finished video of each channel looks and sounds like, taken from the videos that passed in December 2026.
# Voice and tempo are the channel preset's (phase10/channels/setup.json); the maker has no database, so they are here too, and
# tests/test_channel_identity.py fails when the two differ.
CASE = {"theme": "casefile", "ground": "", "highlight": "", "edge": ""}
CHANNELS = {
    "Character Trial": {
        "voice": "UgBBYS2sOqTuMpoF3BR0;model=eleven_multilingual_v2;stability=0.5;style=0;speed=1.0", "tempo": .955, "gap": .36, "card": 2.1,
        "music_db": -24.5, "engine": "clips", "look": {"accent": "#D62D28", "second": "#285FAC", "paper": "#F4F0E8", **CASE}},
    "Marlo Does Lore": {
        "voice": "TWUKKXAylkYxxlPe4gx0;model=eleven_v4;stability=0.4;style=0.25", "tempo": .985, "gap": .24, "card": 2.1,
        "music_db": -24.0, "engine": "clips", "look": {"accent": "#FF3D7F", "second": "#12B5B0", "paper": "#EFFBFA", **CASE}},
    "Benny Rewinds": {
        "voice": "c6SfcYrb2t09NHXiT80T;model=eleven_v4;stability=0.4;similarity_boost=0.8;style=0.25;speed=0.94", "tempo": .925, "gap": .42, "card": 2.0,
        "music_db": -24.0, "engine": "clips",
        "look": {"accent": "#FF5C5C", "second": "#3D6BFF", "paper": "#FFF6E0", "theme": "retro", "ground": "#24124A", "highlight": "#FFD23F", "edge": "#FFF6E0"}},
    "Kenji Rambles": {
        "voice": "IKne3meq5aSn9XLyUdCD;model=eleven_v4;stability=0.4;style=0.25", "tempo": .953, "gap": .13, "card": 1.5,
        "music_db": -24.0, "engine": "cards", "look": {}},
}
