"""Voice providers behind one interface, so the production voice can be switched later.

No production voice is chosen: the blind voice test (Phase 0 test D) is not approved. The only
provider that runs here is a placeholder (espeak-ng, offline, free). Its output is marked as a
placeholder, and a video that uses it can never be marked production-ready.

- placeholder_espeak: runs locally. Engineering use only.
- elevenlabs: paid. Refused while the monthly cap is zero (the engine checks before dispatch), and
  the handler itself needs CREATOROS_ELEVENLABS_ENABLED=1, which nothing sets.
- openvoice: local, candidate only. Refused until the model is installed and approved.
"""
from __future__ import annotations

import os
import shutil
import subprocess

PROVIDERS = {
    "placeholder_espeak": {"cost": {"kind": "local_compute", "usd_per_run_estimate": "0", "basis": "own hardware"},
                           "placeholder": True, "quality": "placeholder, robotic"},
    "elevenlabs": {"cost": {"kind": "paid_api", "usd_per_run_estimate": "0.02",
                            "basis": "estimate: about 150 characters a line at list price; not metered"},
                   "placeholder": False, "quality": "production candidate (current channel voice)"},
    "openvoice": {"cost": {"kind": "local_compute", "usd_per_run_estimate": "0", "basis": "own hardware"},
                  "placeholder": False, "quality": "candidate, pending blind test"},
}


class VoiceUnavailable(RuntimeError):
    pass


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
    if provider == "elevenlabs":
        if os.environ.get("CREATOROS_ELEVENLABS_ENABLED") != "1":
            raise VoiceUnavailable("ElevenLabs is not enabled for CreatorOS (paid; monthly cap is zero)")
        raise VoiceUnavailable("ElevenLabs gateway is not built in Phase 3")
    if provider == "openvoice":
        raise VoiceUnavailable("OpenVoice is not installed or approved (blind voice test pending)")
    raise VoiceUnavailable(f"unknown voice provider {provider}")
