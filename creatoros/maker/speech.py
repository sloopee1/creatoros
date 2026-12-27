"""The narrator's voice for a job, from credits that are already paid for, and never bought twice.

A line is looked for first: in the job's voice folder, then among the lines saved for the Episodes page. Only a line that is
nowhere is bought, and before the first one the whole script must fit the plan with what is held back for the finale. Each purchase is
written down before it is asked for. If this PC stops between asking and saving, the plan's own count says whether the
line was charged: if it was not, it is asked for again; if it may have been, a person decides."""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import time

from ..production import voice
from . import places
from .job import spoken


SETTLE = 60                    # seconds before the plan's count is trusted to show the last purchase


class Hold(RuntimeError):
    """The voice cannot be bought now. Nothing was spent. `person` says that waiting will not fix it."""

    def __init__(self, why, person=False):
        super().__init__(why)
        self.person = person


def plan_left() -> dict:
    """The characters left on the ElevenLabs plan, read from ElevenLabs now. Reading it is free."""
    key = os.environ.get("CREATOROS_ELEVENLABS_API_KEY", "")
    if os.environ.get("CREATOROS_ELEVENLABS_PREPAID") != "1" or not key:
        raise Hold("ElevenLabs is not set up on this PC. Run SET-ELEVENLABS-KEY.cmd once", person=True)
    try:
        with voice._http() as c:
            r = voice._patient(lambda: c.get(voice.EL_API + "/v1/user/subscription", headers={"xi-api-key": key}))
        if r.status_code != 200:
            raise Hold(f"ElevenLabs did not say how many characters are left (answer {r.status_code})")
        s = r.json()
        return {"left": int(s["character_limit"]) - int(s["character_count"]), "limit": int(s["character_limit"]), "used": int(s["character_count"]),
                "resets_at": s.get("next_character_count_reset_unix"), "read_at": time.time()}
    except Hold:
        raise
    except Exception as e:  # noqa: BLE001 - no network, or an answer in another shape: the number is unknown, never guessed
        raise Hold(f"ElevenLabs could not be reached ({type(e).__name__})") from None


def _have(folder: pathlib.Path, k: str) -> bool:
    try:
        return (folder / f"{k}.wav").stat().st_size > 44 and "word_times" in json.loads((folder / f"{k}.json").read_text())
    except (OSError, ValueError):
        return False


def _ledger(d: pathlib.Path) -> list[dict]:
    out = []
    try:
        for x in (d / "bought.jsonl").read_text().splitlines():
            try:
                out.append(json.loads(x))
            except ValueError:                      # the PC stopped while writing this line
                pass
    except OSError:
        pass
    return out


def _note(d: pathlib.Path, **kw):
    with open(d / "bought.jsonl", "a") as f:
        f.write(json.dumps({"at": round(time.time()), **kw}) + "\n")
        f.flush()
        os.fsync(f.fileno())


def spent(folder: pathlib.Path) -> int:
    """Characters this job has bought, counting any it may have been charged for."""
    by = {}
    for x in _ledger(folder / "voice"):
        by[x["ask"]] = 0 if x["state"] == "not_charged" else x.get("characters", by.get(x["ask"], 0))
    return sum(by.values())


def missing(folder: pathlib.Path, job: dict) -> list[tuple[str, str, str]]:
    """[(line id, words, key)] for the lines that are nowhere yet. Brings over the ones saved elsewhere."""
    d, spec, out, seen = folder / "voice", job["voice"]["voice"], [], set()
    for i, t in spoken(job):
        k = voice.saved_key(t, spec)
        if _have(d, k) or k in seen:
            continue
        if _have(places.saved_voice(), k):
            d.mkdir(parents=True, exist_ok=True)
            for x in (".wav", ".json"):
                shutil.copyfile(places.saved_voice() / (k + x), d / (k + x + ".part"))
                os.replace(d / (k + x + ".part"), d / (k + x))
            continue
        seen.add(k)
        out.append((i, t, k))
    return out


def _settle(d: pathlib.Path, allow_repeat: bool) -> None:
    """Lines that were asked for and never arrived."""
    state = {}
    for x in _ledger(d):
        state[x["ask"]] = {**state.get(x["ask"], {}), **x}
    for ask, x in state.items():
        if x["state"] != "asked":
            continue
        if _have(d, x["key"]):
            _note(d, ask=ask, key=x["key"], state="saved", characters=x["characters"])
        elif time.time() - x["at"] < SETTLE:
            raise Hold(f"line {x['line']} was asked for and did not arrive. In a minute CreatorOS looks whether it was charged, then carries on")
        elif plan_left()["used"] - x["used_before"] < x["characters"] * .4:
            _note(d, ask=ask, key=x["key"], state="not_charged", characters=0)
        elif allow_repeat:
            _note(d, ask=ask, key=x["key"], state="lost", characters=x["characters"])
        else:
            raise Hold(f"line {x['line']} was asked for just as this PC stopped, and ElevenLabs may have charged {x['characters']} characters for it."
                       " Asking again may use them a second time. Press Try again to allow that", person=True)


def speak(folder: pathlib.Path, job: dict, *, allowed: bool, allow_repeat: bool = False, stop=lambda: None, say=lambda done, of: None) -> int:
    """Voice what is missing. Returns the characters bought now."""
    d = folder / "voice"
    need = missing(folder, job)
    if not need:
        return 0
    n = sum(len(t) for _, t, _ in need)
    if not allowed:
        raise Hold(f"{n:,} characters of voice are needed, and you have not allowed CreatorOS to voice videos by itself yet. It is one button on the Morning page", person=True)
    d.mkdir(parents=True, exist_ok=True)
    _settle(d, allow_repeat)
    before = spent(folder)
    if before + n > places.VIDEO_CHARACTERS:
        raise Hold(f"this video has used {before:,} characters and needs {n:,} more. One video may use {places.VIDEO_CHARACTERS:,}", person=True)
    p, keep = plan_left(), places.held_back()
    hold = keep["characters"] if keep and keep["slug"] != folder.name else 0
    if n + places.KEEP_SPARE + hold > p["left"]:
        raise Hold(f"it needs {n:,} characters of voice and ElevenLabs has {p['left']:,} left" + (f", of which {hold:,} are kept for {keep['slug']}" if hold else "")
                   + ". Nothing was voiced")
    voice._plan.clear()
    bought, used = 0, p["used"]
    for k, (i, t, name) in enumerate(need):
        stop()
        say(k, len(need))
        ask = f"{name}-{time.time_ns()}"
        _note(d, ask=ask, key=name, line=i, state="asked", characters=len(t), used_before=used + bought)
        try:
            voice.save_line(str(d), t, job["voice"]["voice"])
        except voice.VoiceUnavailable as e:
            raise Hold(f"ElevenLabs did not voice line {i}: {e}"[:400]) from None
        except Exception as e:  # noqa: BLE001 - the connection broke with the answer on its way
            raise Hold(f"the connection to ElevenLabs broke on line {i} ({type(e).__name__})") from None
        _note(d, ask=ask, key=name, state="saved", characters=len(t))
        bought += len(t)
    return bought
