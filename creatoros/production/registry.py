"""The universal production registries (Phase 3, blueprint v2 section 7).

Three registries, all plain data plus functions, with no database access, so workers can import them:

- ARTEFACT_TYPES: every kind of thing a production step reads or writes.
- STEPS: every production operation. A worker runs only what is registered here; the compiler
  refuses a pipeline that names anything else.
- TREATMENTS: how a script beat is shown on screen. A treatment names a renderer, also registered.

Adding a step, an artefact type or a treatment means adding an entry here (or in a module that
registers itself), never changing the engine, the compiler or the timeline code.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
from typing import Any, Callable

# -- artefact types ---------------------------------------------------------------------------

@dataclasses.dataclass(frozen=True)
class ArtefactType:
    name: str
    media: str            # 'json', 'audio', 'video', 'image', 'text', 'timeline'
    description: str
    required_keys: tuple[str, ...] = ()   # for JSON artefacts: keys that must be present
    rights_relevant: bool = False         # carries or points at material someone else may own


ARTEFACT_TYPES: dict[str, ArtefactType] = {}


def artefact_type(name, media, description, required_keys=(), rights_relevant=False):
    ARTEFACT_TYPES[name] = ArtefactType(name, media, description, tuple(required_keys), rights_relevant)


for _a in [
    ("research", "json", "Research notes with claims and the sources behind them", ("sources", "claims")),
    ("source", "json", "One source record: where a fact came from", ("id", "title")),
    ("script", "text", "A script in CreatorOS beat syntax"),
    ("beats", "json", "The script split into typed beats, each with a treatment", ("beats",)),
    ("narration", "audio", "Narration audio for one line", (), True),
    ("narration_timing", "json", "Line lengths and word timings for every narrated beat", ("lines",)),
    ("audio_segment", "audio", "A piece of audio cut from a source", (), True),
    ("video_asset", "video", "A video file from the asset registry", (), True),
    ("image", "image", "An image file from the asset registry", (), True),
    ("generated_visual", "image", "An image made by a CreatorOS step", (), True),
    ("footage_index", "json", "Shot list for one source video, found by code", ("shots", "duration")),
    ("finish_plan", "json", "The finishing edit decided once, split into stretches that are painted one by one", ("parts", "layout")),
    ("footage_ref", "json", "Chosen source ranges per beat", ("picks",)),
    ("asset_manifest", "json", "The registered assets a production may use", ("assets",)),
    ("treatment", "json", "A treatment definition", ("id", "method")),
    ("timeline", "timeline", "OpenTimelineIO timeline of the whole video", ()),
    ("render_plan", "json", "Independently renderable segments derived from the timeline", ("segments", "fps", "size")),
    ("segment_render", "video", "One rendered segment, picture only"),
    ("audio_mix", "audio", "The mixed sound track"),
    ("video_render", "video", "A complete rendered video with sound"),
    ("captions", "text", "Captions in SubRip format"),
    ("quality_report", "json", "Results of the signal checks on a render", ("checks",)),
    ("rights_record", "json", "Rights evidence for an asset", ("asset_id", "basis")),
    ("review", "json", "Review notes and repair requests", ("notes",)),
    # Phase 7
    ("beat_media", "video", "One media file made for one script beat, with provenance and rights parents", (), True),
    ("generation_request", "json", "What was asked of a generation provider, and what it answered", ("provider", "prompt")),
    ("scene_set", "json", "Rigs, characters, 2D scenes and 3D scenes a production may use"),
]:
    artefact_type(*_a)


# -- steps ------------------------------------------------------------------------------------

@dataclasses.dataclass(frozen=True)
class ConfigField:
    type: type
    default: Any = None
    required: bool = False
    choices: tuple | None = None
    description: str = ""


@dataclasses.dataclass(frozen=True)
class StepSpec:
    id: str
    name: str
    description: str
    inputs: dict[str, str]              # slot -> artefact type ("type[]" for a list)
    outputs: dict[str, str]             # slot -> artefact type
    config: dict[str, ConfigField]
    handler: Callable
    resources: dict                     # {"tags": [...], "cpu": n, "gpu": bool}
    expected_runtime_s: float           # rough, per run (or per item for fan-out steps)
    cost: dict                          # {"kind": "local_compute" | "paid_api", "usd_per_run_estimate": "0.00", "basis": "..."}
    validation: tuple[str, ...]         # what the engine checks on the outputs
    retry: dict                         # {"max_attempts": n}
    on_failure: str                     # 'stop' (production fails) or 'block' (needs a person)
    version: int
    compatible_with: tuple[str, ...] = ()   # other step ids whose output shape it was built against
    fan_out: str | None = None          # name of the list in an input that this step runs once per item of
    item_fields: tuple[str, ...] = ()   # the item fields that change the output (the cache key uses only these)
    code_files: tuple[str, ...] = ()    # extra production modules the handler calls (part of the code hash)

    def key(self) -> str:
        return f"{self.id}@{self.version}"

    @property
    def code_hash(self) -> str:
        """Fingerprint of the code that runs this step: its module plus the shared production libraries.
        Part of every cache key, so editing the code can never reuse an output the old code made."""
        import inspect
        import pathlib
        mod = inspect.getmodule(self.handler)
        here = pathlib.Path(__file__).parent
        parts = [pathlib.Path(mod.__file__).read_bytes()] + [(here / f).read_bytes() for f in SHARED_CODE + self.code_files]
        return hashlib.sha256(b"".join(parts)).hexdigest()[:16]

    def check_config(self, config: dict) -> dict:
        """Fill defaults and refuse unknown or wrongly typed settings."""
        unknown = set(config) - set(self.config)
        if unknown:
            raise ValueError(f"{self.id}: unknown setting(s) {sorted(unknown)}")
        out = {}
        for k, f in self.config.items():
            if k not in config:
                if f.required:
                    raise ValueError(f"{self.id}: setting '{k}' is required")
                out[k] = f.default
                continue
            v = config[k]
            ok = isinstance(v, f.type) or (f.type is float and isinstance(v, int) and not isinstance(v, bool))
            if not ok or (f.type is int and isinstance(v, bool)):
                raise ValueError(f"{self.id}: setting '{k}' must be {f.type.__name__}")
            if f.choices and v not in f.choices:
                raise ValueError(f"{self.id}: setting '{k}' must be one of {list(f.choices)}")
            out[k] = v
        return out


STEPS: dict[str, StepSpec] = {}
SHARED_CODE = ("ctx.py", "render.py", "checks.py", "timeline.py", "voice.py", "execute.py", "framescan.py")


def step(id, *, name, description, inputs, outputs, config=None, resources=None, expected_runtime_s=5.0,
         cost=None, validation=(), retry=None, on_failure="stop", version=1, compatible_with=(), fan_out=None,
         item_fields=(), code_files=()):
    """Register a production step. The decorated function is its handler: handler(ctx) -> {slot: Output}."""
    def register(fn):
        for t in list(inputs.values()) + list(outputs.values()):
            if base_type(t) not in ARTEFACT_TYPES:
                raise ValueError(f"{id}: unknown artefact type {t}")
        if fan_out and not item_fields:
            raise ValueError(f"{id}: a step that runs once per item must say which item fields matter")
        if id in STEPS and STEPS[id].version >= version:
            raise ValueError(f"step {id} is already registered at version {STEPS[id].version}")
        STEPS[id] = StepSpec(id, name, description, dict(inputs), dict(outputs), dict(config or {}), fn,
                             dict(resources or {"tags": ["cpu"]}), expected_runtime_s,
                             dict(cost or {"kind": "local_compute", "usd_per_run_estimate": "0", "basis": "own hardware"}),
                             tuple(validation), dict(retry or {"max_attempts": 3}), on_failure, version,
                             tuple(compatible_with), fan_out, tuple(item_fields), tuple(code_files))
        return fn
    return register


# -- treatments -------------------------------------------------------------------------------

@dataclasses.dataclass(frozen=True)
class Treatment:
    id: str
    method: str                 # what the viewer sees
    required_assets: tuple[str, ...]   # artefact types the beat must point at ('' = none)
    timing: str                 # 'narration' (lasts as long as the line), 'source' (as long as the clip), 'fixed'
    motion: tuple[str, ...]     # motions it supports; the first is the default
    transitions: tuple[str, ...]
    audio: str                  # 'narration_over', 'source_audio', 'silent'
    renderer: str               # key in RENDERERS
    rights: str                 # 'asset_rights' (each asset checked) or 'own_work'
    validation: tuple[str, ...]  # signal checks that apply, e.g. 'static_ok' lets a still image hold still
    defaults: dict = dataclasses.field(default_factory=dict)


TREATMENTS: dict[str, Treatment] = {}
RENDERERS: dict[str, Callable] = {}


def treatment(t: Treatment) -> Treatment:
    if t.renderer not in RENDERERS:
        raise ValueError(f"treatment {t.id}: renderer {t.renderer} is not registered")
    TREATMENTS[t.id] = t
    return t


def renderer(name: str):
    def register(fn):
        RENDERERS[name] = fn
        return fn
    return register


def base_type(t: str) -> str:
    return t.replace("?", "").replace("[]", "")


def is_list(t: str) -> bool:
    return t.replace("?", "").endswith("[]")


def is_optional(t: str) -> bool:
    return t.endswith("?")


# -- hashing -------------------------------------------------------------------------------------

def canon(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


def digest(*parts) -> str:
    return hashlib.sha256("|".join(canon(p) for p in parts).encode()).hexdigest()


def load_all() -> None:
    """Import every module that registers steps, renderers and treatments."""
    from . import render, steps_common, steps_clip, steps_doc, steps_methods, steps_motion, steps_case, steps_finish  # noqa: F401
