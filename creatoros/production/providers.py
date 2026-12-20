"""Provider adapters for generated video hero shots.

The engine never talks to a generation service directly. A step asks an adapter, by name, to turn a
generation request into a video file plus provenance. Adding a provider means adding an adapter here;
the engine, compiler and timeline do not change.

Adapters available today:
- simulated_fixture: draws a clearly labelled stand-in clip locally with ffmpeg. It is NOT generated
  footage: every frame says SIMULATED, the output is marked simulated and placeholder, and it can never
  make a video production-ready.
- paid_video_api: the interface for a paid service. It has no recorded price, so the engine refuses it
  before any call (and the US$0 cap would refuse it anyway). Its generate() refuses too.
- local_model: the interface for a free model on a local GPU (for example a ComfyUI server on the home
  PC). Not reachable from this workspace; generate() refuses with the reason.
"""
from __future__ import annotations

import dataclasses
import hashlib
import subprocess


class ProviderUnavailable(RuntimeError):
    pass


@dataclasses.dataclass(frozen=True)
class VideoProvider:
    id: str
    kind: str                 # 'simulated', 'local_compute', 'paid_api'
    cost: dict                # what the engine meters and checks against the budget
    simulated: bool
    available: bool
    note: str

    def generate(self, req: dict, out: str) -> dict:
        raise NotImplementedError


def _ff(args):
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", *args], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("ffmpeg failed: " + r.stderr.strip()[-300:])


class SimulatedFixture(VideoProvider):
    def generate(self, req, out):
        w, h, fps, dur = req["width"], req["height"], req["fps"], req["seconds"]
        seed = int(hashlib.sha256(req["prompt"].encode()).hexdigest()[:6], 16)
        hue = seed % 360
        label = "SIMULATED HERO SHOT - NOT GENERATED FOOTAGE"
        prompt = req["prompt"][:60].replace("'", "").replace(":", " ").replace("%", " ").replace("\\", " ")
        fs = max(10, h // 22)
        # a bright bar sweeps across so the stand-in always moves like footage (a still clip would trip the checks)
        vf = (f"hue=h={hue}+t*40,drawbox=x='mod(t*iw/2,iw)':y=0:w=iw/12:h=ih*0.78:color=white@0.35:t=fill,"
              f"drawbox=x=0:y=ih*0.78:w=iw:h=ih*0.22:color=black@0.6:t=fill,"
              f"drawtext=text='{label}':x=(w-tw)/2:y=h*0.81:fontsize={fs}:fontcolor=white,"
              f"drawtext=text='{prompt}':x=(w-tw)/2:y=h*0.81+{fs * 1.6:.0f}:fontsize={max(8, fs * 3 // 4)}:fontcolor=0xdddddd,"
              f"format=yuv420p")
        _ff(["-f", "lavfi", "-i", f"mandelbrot=s={w}x{h}:rate={fps}:start_scale={1.5 + (seed % 7) / 10}",
             "-t", f"{dur:.3f}", "-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-r", str(fps),
             "-an", out])
        return {"provider": self.id, "simulated": True, "model": "none (ffmpeg test pattern)",
                "note": "stand-in for pipeline testing; contains no generated footage"}


class Refusing(VideoProvider):
    def generate(self, req, out):
        raise ProviderUnavailable(f"{self.id}: {self.note}")


VIDEO_PROVIDERS: dict[str, VideoProvider] = {
    "simulated_fixture": SimulatedFixture(
        "simulated_fixture", "simulated",
        {"kind": "local_compute", "usd_per_run_estimate": "0", "basis": "own hardware; simulated output, not a provider"},
        True, True, "labelled stand-in clip drawn locally"),
    "paid_video_api": Refusing(
        "paid_video_api", "paid_api",
        {"kind": "paid_api", "usd_per_run_estimate": None,
         "basis": "no price recorded; a price must be entered from the provider's price list before use"},
        False, False, "paid generation is not approved (US$0 cap, no recorded price)"),
    "local_model": Refusing(
        "local_model", "local_compute",
        {"kind": "local_compute", "usd_per_run_estimate": "0", "basis": "own GPU (home PC), electricity not metered"},
        False, False, "no local video model is reachable from this worker; needs a GPU worker with a model installed"),
}


def provider_costs() -> dict:
    return {k: p.cost for k, p in VIDEO_PROVIDERS.items()}
