"""The universal timeline: beats -> OpenTimelineIO timeline + a render plan of independent segments.

This module is the only place that turns treatments into time. It knows nothing about any one
pipeline: it reads each beat's treatment from the registry and asks it how long it lasts, what it
shows and what sound it brings.

The OpenTimelineIO file is the interchange copy a person can open in an editor. The render plan is
the same cut as a flat list the engine can schedule: one entry per segment, each renderable on its
own, each with a content key that ignores where in the video it sits. Moving a segment in time
therefore never makes it render again; changing what it shows does.
"""
from __future__ import annotations

import opentimelineio as otio

from .registry import TREATMENTS, digest
from .render import RENDERER_VERSION, ceil_frames, frames_between

CAS = "cas:sha256:"


class TimelineError(ValueError):
    pass


def segment_key(seg: dict) -> str:
    """Content key of a segment: renderer version, what it shows, how many frames. Not its position."""
    return digest("segment", RENDERER_VERSION, seg["renderer"], seg["frames"], seg["fps"], seg["size"],
                  seg["media"], seg["params"])


def build(beats: list[dict], timing: dict, picks: dict, visuals: dict, manifest: dict, cfg: dict,
          media: dict | None = None) -> tuple[str, dict]:
    """`media`: beat id -> {"sha", "meta"} for treatments whose beats need their own media file (Phase 7:
    generated video, capture cuts, 2D and 3D scenes). One generic rule covers all of them."""
    media = media or {}
    fps, size = cfg["fps"], cfg["size"]
    gap = cfg.get("gap_after_narration", 0.2)
    keys = {a["key"]: a for a in manifest.get("assets", [])}
    t = 0.0
    segs, audio, beat_rows, static, silent, hits = [], [], [], [], [], []

    def add_seg(beat, tr, t0, t1, media, params):
        n = frames_between(t0, t1, fps)
        if n <= 0:
            raise TimelineError(f"beat {beat['id']}: a piece of {t1 - t0:.3f} s rounds to no frames")
        seg = {"id": f"s{len(segs) + 1:03d}", "beat": beat["id"], "treatment": tr.id, "renderer": tr.renderer,
               "frames": n, "fps": fps, "size": size, "t0": round(t0, 4), "t1": round(t1, 4),
               "media": media, "params": params}
        seg["key"] = segment_key(seg)
        seg["files"] = sorted(set(media.values()))
        segs.append(seg)
        if "static_ok" in tr.validation:
            static.append([round(t0, 3), round(t1, 3)])
        return seg

    for b in beats:
        tr = TREATMENTS.get(b["treatment"])
        if tr is None:
            raise TimelineError(f"beat {b['id']}: unknown treatment {b['treatment']}")
        p = dict(tr.defaults, **b.get("params", {}))
        motion = p.get("motion", tr.motion[0])
        if motion not in tr.motion:
            raise TimelineError(f"beat {b['id']}: treatment {tr.id} cannot use motion '{motion}'")
        t0 = t
        ids = []
        if tr.timing == "narration":
            line = timing.get(b["id"])
            if line is None:
                raise TimelineError(f"beat {b['id']}: no narration timing")
            dur = line["dur"] + gap
            audio.append({"kind": "vo", "beat": b["id"], "sha": line["sha"], "t": round(t, 4), "dur": line["dur"]})
        elif tr.timing == "media":
            m = media.get(b["id"])
            if m is None:
                raise TimelineError(f"beat {b['id']}: no media made for treatment {tr.id}")
            dur = float(m["meta"].get("duration") or 0)
            if dur <= 0:
                raise TimelineError(f"beat {b['id']}: its media has no duration")
        elif tr.timing == "source":
            pk = picks.get(b["id"])
            if not pk:
                raise TimelineError(f"beat {b['id']}: no source range picked")
            dur = sum(x["dur"] for x in pk)
        else:
            dur = float(p.get("seconds", 1.5))
            silent.append([round(t, 3), round(t + dur, 3)])
            if p.get("sound") == "hit":
                hits.append({"beat": b["id"], "t": round(t, 4)})
        # Whole frames per beat: every beat starts on the frame grid, so a change to one beat's length
        # moves later beats by whole frames and never changes their frame counts (or their cache keys).
        t1 = t + ceil_frames(dur, fps) / fps

        if "beat_media" in tr.required_assets:
            m = media.get(b["id"])
            if m is None:
                raise TimelineError(f"beat {b['id']}: no media made for treatment {tr.id}")
            ids.append(add_seg(b, tr, t, t1, {"src": m["sha"]}, {"in": 0.0, "motion": motion,
                                                               "asset": "beat_media:" + m["sha"][:12]})["id"])
            md = float(m["meta"].get("duration") or 0)
            if 0 < md < (t1 - t) - 1 / fps:        # shorter than its beat: the last frame holds, by plan
                static.append([round(t + md, 3), round(t1, 3)])
            if tr.audio == "source_audio" and m["meta"].get("has_audio"):
                audio.append({"kind": "bite", "beat": b["id"], "sha": m["sha"], "in": 0.0, "dur": round(t1 - t, 4),
                              "t": round(t, 4), "asset": "beat_media:" + m["sha"][:12]})
        elif tr.renderer == "footage":
            pk = picks.get(b["id"])
            if not pk:
                raise TimelineError(f"beat {b['id']}: no footage picked")
            c = t
            for k, x in enumerate(pk):
                e = t1 if k == len(pk) - 1 else c + max(1, round(x["dur"] * fps)) / fps
                s = add_seg(b, tr, c, e, {"src": x["sha"]}, {"in": round(x["in"], 3), "motion": motion,
                                                             "asset": x["key"], "hold_from": x.get("hold_from"),
                                                             **({"hold_frames": x["hold_frames"]} if x.get("hold_frames") else {}),
                                                             **({"freeze": True, "ring": x.get("ring")} if x.get("freeze") else {})})
                if x.get("freeze"):
                    static.append([round(c, 3), round(e, 3)])
                still = max(x["hold_frames"] / fps if x.get("hold_frames") else 0, (x["in"] + (e - c)) - x["hold_from"] if x.get("hold_from") else 0)
                if x.get("hold_frames") and x["hold_frames"] >= s["frames"]:
                    raise TimelineError(f"beat {b['id']}: cannot freeze the last {x['hold_frames']} of a piece of {s['frames']} frames")
                if still > 0:                      # the frozen end is planned, so it is not a stalled render
                    static.append([round(e - still, 3), round(e, 3)])
                ids.append(s["id"])
                if tr.timing == "source":
                    audio.append({"kind": "bite", "beat": b["id"], "sha": x["sha"], "in": round(x["in"], 3),
                                  "dur": round(e - c, 4), "t": round(c, 4), "asset": x["key"], **({"mute": x["mute"]} if x.get("mute") else {})})
                c = e
        elif tr.renderer == "still":
            if tr.id == "generated_image":
                v = visuals.get(b["id"])
                if v is None:
                    raise TimelineError(f"beat {b['id']}: no generated image")
                media, asset = {"image": v["sha"]}, v.get("asset", "generated:" + v["sha"][:12])
            else:
                a = keys.get(p.get("image", ""))
                if a is None:
                    raise TimelineError(f"beat {b['id']}: image '{p.get('image')}' is not in the asset manifest")
                media, asset = {"image": a["sha"]}, a["key"]
            ids.append(add_seg(b, tr, t, t1, media, {"motion": motion, "asset": asset})["id"])
        elif tr.renderer == "title_card":
            ids.append(add_seg(b, tr, t, t1, {}, {"motion": motion, "text": p.get("text") or b.get("text", ""),
                                                  "label": p.get("label", "")})["id"])
        elif tr.renderer == "chart_bars":
            ids.append(add_seg(b, tr, t, t1, {}, {"motion": "none", "data": p["data"], "title": p.get("title", ""),
                                                  "unit": p.get("unit", ""), "source_note": p.get("source_note", "")})["id"])
        else:
            ids.append(add_seg(b, tr, t, t1, {}, {"motion": motion, **{k: v for k, v in p.items() if k not in ("motion", "sound")}})["id"])
        beat_rows.append({"id": b["id"], "kind": b["kind"], "treatment": tr.id, "t0": round(t0, 4), "t1": round(t1, 4),
                          "text": b.get("text", ""), "segments": ids, "sources": b.get("sources", [])})
        t = t1

    total_frames = round(t * fps)
    files = sorted({f for s in segs for f in s["files"]} | {a["sha"] for a in audio})
    plan = {"fps": fps, "size": size, "frames": total_frames, "duration": round(total_frames / fps, 4),
            "segments": segs, "audio": audio, "beats": beat_rows, "files": files,
            **({"hits": hits} if hits else {}), "static_ranges": static, "planned_silence": silent, "captions_required": bool(cfg.get("captions", True))}
    return to_otio(plan, cfg.get("title", "CreatorOS production")), plan


def to_otio(plan: dict, title: str) -> str:
    fps = plan["fps"]
    rt = lambda sec: otio.opentime.RationalTime(round(sec * fps), fps)  # noqa: E731
    tl = otio.schema.Timeline(name=title)
    tl.metadata["creatoros"] = {"fps": fps, "size": plan["size"], "frames": plan["frames"]}
    v = otio.schema.Track(name="V1 picture", kind=otio.schema.TrackKind.Video)
    for s in plan["segments"]:
        src = s["media"].get("src") or s["media"].get("image")
        if src:
            ref = otio.schema.ExternalReference(target_url=CAS + src)
            start = otio.opentime.RationalTime(round(float(s["params"].get("in", 0)) * fps), fps)
        else:
            ref = otio.schema.GeneratorReference(generator_kind=s["renderer"], parameters=dict(s["params"]))
            start = otio.opentime.RationalTime(0, fps)
        clip = otio.schema.Clip(name=s["id"], media_reference=ref,
                                source_range=otio.opentime.TimeRange(start, otio.opentime.RationalTime(s["frames"], fps)))
        clip.metadata["creatoros"] = {"segment": s["id"], "beat": s["beat"], "treatment": s["treatment"], "key": s["key"]}
        v.append(clip)
    for b in plan["beats"]:
        v.markers.append(otio.schema.Marker(name=b["id"], marked_range=otio.opentime.TimeRange(rt(b["t0"]), rt(b["t1"]) - rt(b["t0"])),
                                            metadata={"creatoros": {"treatment": b["treatment"], "text": b["text"][:200]}}))
    tl.tracks.append(v)
    for name, kind in (("A1 narration", "vo"), ("A2 source sound", "bite")):
        a = otio.schema.Track(name=name, kind=otio.schema.TrackKind.Audio)
        cur = 0
        for e in sorted((x for x in plan["audio"] if x["kind"] == kind), key=lambda x: x["t"]):
            st = round(e["t"] * fps)
            if st > cur:
                a.append(otio.schema.Gap(source_range=otio.opentime.TimeRange(duration=otio.opentime.RationalTime(st - cur, fps))))
            n = max(1, round(e["dur"] * fps))
            c = otio.schema.Clip(name=e["beat"], media_reference=otio.schema.ExternalReference(target_url=CAS + e["sha"]),
                                 source_range=otio.opentime.TimeRange(otio.opentime.RationalTime(round(e.get("in", 0) * fps), fps),
                                                                      otio.opentime.RationalTime(n, fps)))
            c.metadata["creatoros"] = {"beat": e["beat"], "kind": kind}
            a.append(c)
            cur = st + n
        tl.tracks.append(a)
    return otio.adapters.write_to_string(tl, "otio_json")


def validate(otio_text: str, plan: dict, known: set[str], durations: dict[str, float]) -> list[dict]:
    """Structural checks on a timeline before anything renders. Returns problems; empty means sound."""
    problems = []
    try:
        tl = otio.adapters.read_from_string(otio_text, "otio_json")
    except Exception as e:  # noqa: BLE001 - an unreadable file is the finding
        return [{"check": "timeline_readable", "detail": str(e)}]
    fps = plan["fps"]
    vids = [t for t in tl.tracks if t.kind == otio.schema.TrackKind.Video]
    if not vids:
        return [{"check": "timeline_tracks", "detail": "no picture track"}]
    clips = [c for c in vids[0] if isinstance(c, otio.schema.Clip)]
    if [c.name for c in clips] != [s["id"] for s in plan["segments"]]:
        problems.append({"check": "segment_order", "detail": "picture track order differs from the render plan"})
    total = 0
    for c, s in zip(clips, plan["segments"]):
        n = c.source_range.duration.value
        total += n
        if n != s["frames"]:
            problems.append({"check": "segment_duration", "segment": s["id"], "detail": f"{n} frames on the timeline, {s['frames']} in the plan"})
        ref = c.media_reference
        if isinstance(ref, otio.schema.ExternalReference):
            sha = ref.target_url.removeprefix(CAS)
            if not ref.target_url.startswith(CAS) or sha not in known:
                problems.append({"check": "media_reference", "segment": s["id"], "detail": f"points at {ref.target_url[:40]}, which is not a stored file"})
            elif sha in durations:
                end = (c.source_range.start_time.value + n) / fps
                holds = s["renderer"] == "beat_clip"        # a beat's own clip may hold its last frame by plan
                if c.source_range.start_time.value < 0 or (end > durations[sha] + 1e-3 and not holds) or \
                        c.source_range.start_time.value / fps >= durations[sha]:
                    problems.append({"check": "media_range", "segment": s["id"],
                                     "detail": f"uses {c.source_range.start_time.value / fps:.2f}-{end:.2f} s of a {durations[sha]:.2f} s file"})
        elif not isinstance(ref, otio.schema.GeneratorReference):
            problems.append({"check": "media_reference", "segment": s["id"], "detail": "missing media reference"})
    if total != plan["frames"]:
        problems.append({"check": "timeline_duration", "detail": f"{total} frames on the picture track, {plan['frames']} planned"})
    for e in plan["audio"]:
        if e["sha"] not in known:
            problems.append({"check": "media_reference", "detail": f"sound for beat {e['beat']} points at a missing file"})
    prev = 0.0
    for b in plan["beats"]:
        if abs(b["t0"] - prev) > 1e-3:
            problems.append({"check": "beat_contiguity", "beat": b["id"], "detail": f"starts at {b['t0']} s, previous ended at {prev} s"})
        prev = b["t1"]
    return problems
