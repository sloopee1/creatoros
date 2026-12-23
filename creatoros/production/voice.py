"""Voice providers behind one interface, so the production voice can be switched later.

- placeholder_espeak: runs locally, free. Engineering use only; a video that uses it can never be production-ready.
- elevenlabs_prepaid: the owner's current ElevenLabs voice, paid for only with credits already bought on his plan
  (approved by Hamdan, 21 Dec 2026). Before every line the worker reads the plan's remaining characters and refuses
  the line if voicing it would go past them or if any overage is already on the account, so it can never create a
  new charge. It runs only on a worker where the owner entered the key himself (SET-ELEVENLABS-KEY.cmd on the PC).
- elevenlabs: pay-as-you-go use. Refused while the monthly cap is zero.
- openvoice: local, candidate only. Refused until the model is installed and approved.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time

import httpx

EL_API = "https://api.elevenlabs.io"
EL_RESERVE_CHARS = 500          # always leave this many characters unused on the plan
EL_DEFAULT_VOICE = "Mark - Natural Conversations"
EL_MODEL = "eleven_multilingual_v2"
EL_SETTINGS = {"stability": 0.5, "similarity_boost": 0.75, "style": 0.0, "use_speaker_boost": True, "speed": 1.0}


def _http():                    # replaced in tests
    return httpx.Client(timeout=120)

PROVIDERS = {
    "placeholder_espeak": {"cost": {"kind": "local_compute", "usd_per_run_estimate": "0", "basis": "own hardware"},
                           "placeholder": True, "quality": "placeholder, robotic"},
    "elevenlabs": {"cost": {"kind": "paid_api", "usd_per_run_estimate": "0.02",
                            "basis": "estimate: about 150 characters a line at list price; not metered"},
                   "placeholder": False, "quality": "production candidate (current channel voice)"},
    "elevenlabs_prepaid": {"cost": {"kind": "prepaid_credits", "usd_per_run_estimate": "0",
                                    "basis": "credits already paid on the owner's ElevenLabs plan; a line is refused if it would go"
                                             " past the plan's remaining characters, so no new charge is possible"},
                           "placeholder": False, "quality": "production (the channel's current voice)"},
    "openvoice": {"cost": {"kind": "local_compute", "usd_per_run_estimate": "0", "basis": "own hardware"},
                  "placeholder": False, "quality": "candidate, pending blind test"},
}


class VoiceUnavailable(RuntimeError):
    pass


def _patient(send):
    """Call ElevenLabs; when it answers 429 (slow down) wait as long as it asks, or 5, 10, 20, 40 s, then try again."""
    for n in range(5):
        r = send()
        if r.status_code != 429 or n == 4:
            return r
        try:
            wait = float(r.headers.get("retry-after", ""))
        except ValueError:
            wait = 5 * 2 ** n
        time.sleep(min(60.0, max(1.0, wait)))


_plan: dict = {}                # last plan reading and the characters spent since, so not every line asks again
PLAN_FRESH_S, PLAN_MARGIN = 120, 20000


def synthesize(provider: str, text: str, voice: str, out_wav: str, rate_wpm: int = 165) -> dict:
    """Write 48 kHz mono speech to out_wav. Returns {'placeholder': bool, 'provider': ...}."""
    if provider == "placeholder_espeak":
        if not shutil.which("espeak-ng"):
            raise VoiceUnavailable("espeak-ng is not installed on this worker")
        raw = out_wav + ".raw.wav"
        r = subprocess.run(["espeak-ng", "-v", voice or "en-us+m3", "-s", str(rate_wpm), "-w", raw, text],
                           capture_output=True, text=True)
        if r.returncode:
            raise VoiceUnavailable("espeak-ng failed: " + r.stderr[-200:])
        # trim leading and trailing silence, resample, keep 80 ms of air at each end
        r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", raw, "-af",
                            "silenceremove=start_periods=1:start_threshold=-50dB,areverse,"
                            "silenceremove=start_periods=1:start_threshold=-50dB,areverse,"
                            "adelay=80,apad=pad_dur=0.08,volume=1.6",
                            "-ar", "48000", "-ac", "1", out_wav], capture_output=True, text=True)
        os.unlink(raw)
        if r.returncode:
            raise VoiceUnavailable("ffmpeg failed on the voice file: " + r.stderr[-200:])
        return {"provider": provider, "placeholder": True}
    if provider == "elevenlabs_prepaid":
        return _elevenlabs_prepaid(text, voice, out_wav)
    if provider == "elevenlabs":
        if os.environ.get("CREATOROS_ELEVENLABS_ENABLED") != "1":
            raise VoiceUnavailable("ElevenLabs is not enabled for CreatorOS (paid; monthly cap is zero)")
        raise VoiceUnavailable("ElevenLabs gateway is not built in Phase 3")
    if provider == "openvoice":
        raise VoiceUnavailable("OpenVoice is not installed or approved (blind voice test pending)")
    raise VoiceUnavailable(f"unknown voice provider {provider}")


# -- ElevenLabs on already-paid credits --------------------------------------------------------

def credit_check(c: httpx.Client, key: str, need: int) -> dict:
    """Refuse unless the plan's remaining characters cover this line plus a reserve, and no overage exists."""
    p = _plan.get(key)
    if p and time.time() - p["read"] < PLAN_FRESH_S and p["left"] - p["spent"] - need > PLAN_MARGIN:
        p["spent"] += need      # far from the limit and read moments ago: count it here
        return {**p["info"], "characters_left_before": p["left"] - p["spent"] + need}
    _plan.pop(key, None)
    r = _patient(lambda: c.get(EL_API + "/v1/user/subscription", headers={"xi-api-key": key}))
    if r.status_code != 200:
        raise VoiceUnavailable(f"could not read the ElevenLabs plan (HTTP {r.status_code}); nothing was voiced")
    s = r.json()
    used, limit = int(s.get("character_count") or 0), int(s.get("character_limit") or 0)
    over = s.get("current_overage") or {}
    try:
        over_amt = float(over.get("amount") or 0)
    except (TypeError, ValueError):
        over_amt = 1.0
    if over_amt > 0:
        raise VoiceUnavailable("the ElevenLabs account already shows overage charges; nothing was voiced")
    left = limit - used
    if need + EL_RESERVE_CHARS > left:
        raise VoiceUnavailable(f"refused to avoid new charges: this line needs {need} characters and the plan has {left} left"
                               f" (CreatorOS keeps {EL_RESERVE_CHARS} in reserve); nothing was voiced")
    info = {"characters_left_before": left, "plan_limit": limit, "resets_at_unix": s.get("next_character_count_reset_unix")}
    _plan[key] = {"read": time.time(), "left": left, "spent": need, "info": info}
    return info


def _voice_id(c: httpx.Client, key: str, voice: str) -> str:
    if re.fullmatch(r"[A-Za-z0-9]{20}", voice or ""):
        return voice
    if not voice or "+" in voice or voice.startswith("en-"):   # an espeak voice name: use the channel voice
        voice = EL_DEFAULT_VOICE
    name = voice.strip().lower()
    r = c.get(EL_API + "/v1/voices", headers={"xi-api-key": key})
    if r.status_code != 200:
        raise VoiceUnavailable(f"could not list ElevenLabs voices (HTTP {r.status_code})")
    for v in r.json().get("voices", []):
        if (v.get("name") or "").strip().lower() == name:
            return v["voice_id"]
    raise VoiceUnavailable(f"the voice {voice!r} is not in the ElevenLabs account's voice list")


def word_times(alignment: dict | None) -> list:
    """Word start and end times from ElevenLabs' character alignment."""
    if not alignment:
        return []
    ch, st, en = alignment.get("characters") or [], alignment.get("character_start_times_seconds") or [], \
        alignment.get("character_end_times_seconds") or []
    out, cur, t0, t1 = [], "", None, None
    for c_, a, b in zip(ch, st, en):
        if c_.isspace():
            if cur:
                out.append([cur, round(t0, 3), round(t1, 3)])
            cur, t0 = "", None
            continue
        if t0 is None:
            t0 = a
        cur, t1 = cur + c_, b
    if cur:
        out.append([cur, round(t0, 3), round(t1, 3)])
    return out


def parse_voice(spec: str) -> tuple[str, str, dict]:
    """A channel's voice as 'ID or name;model=eleven_v4;stability=0.4;style=0.25;speed=1.0' (all but the first optional)."""
    parts = [x.strip() for x in (spec or "").split(";")]
    voice, model, settings = parts[0], os.environ.get("CREATOROS_ELEVENLABS_MODEL", EL_MODEL), dict(EL_SETTINGS)
    for kv in parts[1:]:
        if "=" not in kv:
            continue
        k, v = (x.strip() for x in kv.split("=", 1))
        if k == "model":
            model = v
        elif k in ("stability", "similarity_boost", "style", "speed"):
            settings[k] = float(v)
    return voice, model, settings


def saved_key(text: str, voice: str) -> str:
    name, model, settings = parse_voice(voice)
    return hashlib.sha256(json.dumps([name, model, settings, text], sort_keys=True).encode()).hexdigest()[:32]


def saved_line(text: str, voice: str) -> tuple[str, dict] | None:
    """A line already voiced and paid for (same words, voice, model and settings), kept in CREATOROS_VOICE_SAVED."""
    d = os.environ.get("CREATOROS_VOICE_SAVED")
    if not d:
        return None
    base = os.path.join(d, saved_key(text, voice))
    try:
        with open(base + ".json") as f:
            return (base + ".wav", json.load(f)) if os.path.getsize(base + ".wav") > 0 else None
    except (OSError, ValueError):
        return None


def save_line(folder: str, text: str, voice: str) -> dict:
    """Voice one line into the folder unless it is already there. Used to voice an episode once and reuse it."""
    base = os.path.join(folder, saved_key(text, voice))
    if os.path.exists(base + ".json") and os.path.exists(base + ".wav"):
        with open(base + ".json") as f:
            return {**json.load(f), "reused": True}
    info = _elevenlabs_prepaid(text, voice, base + ".wav")
    with open(base + ".json.part", "w") as f:
        json.dump(info, f)
    os.replace(base + ".json.part", base + ".json")
    return info


def tighten(base: str, longest: float = 0.6, over: float = 0.8) -> float:
    """Shorten the narrator's dead pauses in one saved line. Words are untouched; their times move with them. Returns seconds removed."""
    import wave

    import numpy as np
    with wave.open(base + ".wav") as w:
        par, x = w.getparams(), np.frombuffer(w.readframes(w.getnframes()), np.int16)
    if par.sampwidth != 2 or par.nchannels != 1:
        raise ValueError("tighten expects 16-bit mono")
    r, h = par.framerate, par.framerate // 100
    lv = np.abs(x[: len(x) // h * h].reshape(-1, h).astype(np.float32)).max(1) > 330          # -40 dBFS, in 10 ms steps
    cuts, on = [], np.flatnonzero(lv)
    for a, b in zip(on[:-1], on[1:]):
        gap = (b - a - 1) / 100
        if gap > over:                                       # keep the pause's two ends, drop its middle
            mid = (a + 1) / 100 + longest / 2
            cuts.append((mid, mid + gap - longest))
    if not cuts:
        return 0.0
    f = int(.01 * r)
    y = x.astype(np.float32)
    for a, b in reversed(cuts):
        i, j = int(a * r), int(b * r)
        k = np.linspace(1, 0, f)
        y = np.concatenate([y[:i], y[i:i + f] * k + y[j - f:j] * (1 - k), y[j:]])
    with open(base + ".json") as fh:
        info = json.load(fh)
    moved = lambda t: round(t - sum(max(0.0, min(t, b - .01) - a) for a, b in cuts), 4)      # noqa: E731
    if info.get("word_times"):
        info["word_times"] = [[w_, moved(s_), moved(e_)] for w_, s_, e_ in info["word_times"]]
    with wave.open(base + ".wav", "wb") as w:
        w.setparams(par)
        w.writeframes(np.clip(y, -32768, 32767).astype(np.int16).tobytes())
    info["pauses_shortened"] = round(info.get("pauses_shortened", 0) + (len(x) - len(y)) / r, 3)
    with open(base + ".json", "w") as fh:
        json.dump(info, fh)
    return (len(x) - len(y)) / r


def _elevenlabs_prepaid(text: str, voice: str, out_wav: str) -> dict:
    hit = saved_line(text, voice)
    if hit:
        shutil.copyfile(hit[0], out_wav)
        return {**hit[1], "reused": True, "characters": 0}
    key = os.environ.get("CREATOROS_ELEVENLABS_API_KEY", "")
    if os.environ.get("CREATOROS_ELEVENLABS_PREPAID") != "1" or not key:
        raise VoiceUnavailable("ElevenLabs is not set up on this worker (the owner runs SET-ELEVENLABS-KEY.cmd on the PC)")
    need = len(text)
    with _http() as c:
        before = credit_check(c, key, need)
        name, model, settings = parse_voice(voice)
        vid = _voice_id(c, key, name)
        r = _patient(lambda: c.post(EL_API + f"/v1/text-to-speech/{vid}/with-timestamps", params={"output_format": "mp3_44100_192"},
                                    headers={"xi-api-key": key},
                                    json={"text": text, "model_id": model, "voice_settings": settings, "seed": 1234}))
        if r.status_code != 200:
            raise VoiceUnavailable(f"ElevenLabs refused the line (HTTP {r.status_code}): {r.text[:200]}")
        body = r.json()
    with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as f:
        f.write(base64.b64decode(body["audio_base64"]))
        mp3 = f.name
    try:
        # 48 kHz mono like every other voice; no trimming, so the alignment times stay true
        p = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", mp3, "-ar", "48000", "-ac", "1", out_wav], capture_output=True, text=True)
        if p.returncode:
            raise VoiceUnavailable("ffmpeg failed on the ElevenLabs audio: " + p.stderr[-200:])
    finally:
        os.unlink(mp3)
    return {"provider": "elevenlabs_prepaid", "placeholder": False, "voice_id": vid, "model": model, "characters": need,
            "characters_left_before": before["characters_left_before"], "word_times": word_times(body.get("alignment"))}
