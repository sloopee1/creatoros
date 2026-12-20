"""Desktop-editor interchange through OpenTimelineIO.

Export hands an editor a bundle: the rendered segments and narration as real files, a timeline in the
editor's format, the captions, and a manifest that maps every clip back to its CreatorOS segment and
artefact. Import reads an edited timeline back, applies only the changes CreatorOS can reproduce
(segments removed, reordered or trimmed), lists everything else with where and why, and turns the
supported changes into a conform plan. Applying it starts a new production from the `editor_conform`
pipeline; unchanged segments come from the cache. Nothing in the original production is replaced.

Formats (OpenTimelineIO adapters): otio_json (all metadata kept), fcp_xml (Final Cut Pro 7 XML, read by
Premiere Pro and DaVinci Resolve), cmx_3600 (EDL: one picture track, no metadata; clips map back by name).
Compatibility is proven at the file level inside CreatorOS only. No editor application has been tested.
"""
from __future__ import annotations

import io
import json
import os
import tempfile
import zipfile

import opentimelineio as otio
from psycopg.types.json import Jsonb

from .. import audit, policy, storage
from . import engine
from .registry import digest
from .timeline import segment_key

FORMATS = {
    "otio_json": {"ext": ".otio", "editors": "OpenTimelineIO tools; DaVinci Resolve 18.5+ (File > Import > Timeline)",
                  "keeps_metadata": True, "audio_tracks": True},
    "fcp_xml": {"ext": ".xml", "editors": "Adobe Premiere Pro and DaVinci Resolve (Final Cut Pro 7 XML)",
                "keeps_metadata": False, "audio_tracks": True},
    "cmx_3600": {"ext": ".edl", "editors": "Any editor that reads CMX 3600 EDLs (picture track only)",
                 "keeps_metadata": False, "audio_tracks": False},
}
COMPATIBILITY = {
    "DaVinci Resolve": "otio_json or fcp_xml. File-level round trip tested in CreatorOS; NOT tested in Resolve itself.",
    "Adobe Premiere Pro": "fcp_xml. File-level round trip tested in CreatorOS; NOT tested in Premiere itself.",
    "Final Cut Pro (10/11)": "Not supported: needs FCPXML, whose adapter is not part of this build.",
    "Avid Media Composer": "Not supported yet: the AAF adapter needs pyaaf2 and has not been tested.",
    "Generic EDL editors": "cmx_3600 picture track only; audio, captions and metadata are not carried. Tested at file level.",
}
SUPPORTED_CHANGES = ("removed", "reordered", "trimmed")
SMPTE_RATES = (24, 25, 30, 48, 50, 60)


class InterchangeError(ValueError):
    pass


def _ask(conn, action, actor, **ctx):
    policy.enforce(conn, action=action, actor_kind=actor[0], actor_ref=actor[1], context=ctx)


def _read(store, ws, sha) -> bytes:
    with store.open(ws, sha) as f:
        return f.read()


def _production_parts(conn, store, ws, prod_id):
    p = conn.execute("select * from production where id = %s", (prod_id,)).fetchone()
    if p is None or p["status"] != "done" or p["final_artefact_id"] is None:
        raise InterchangeError("only a finished production with a video can be exported")
    arts = conn.execute("select * from artefact where production_id = %s order by created_at", (prod_id,)).fetchall()
    plan_row = [a for a in arts if a["type"] == "render_plan"][-1]
    tl_rows = [a for a in arts if a["type"] == "timeline"]
    segs = {a["meta"].get("item"): a for a in arts if a["type"] == "segment_render"}
    caps = [a for a in arts if a["type"] == "captions"]
    return p, json.loads(_read(store, ws, plan_row["sha256"])), plan_row, (tl_rows[-1] if tl_rows else plan_row), segs, \
        (caps[-1] if caps else None)


def build_timeline(plan, title, seg_files, audio_files):
    fps = plan["fps"]
    rt = lambda frames: otio.opentime.RationalTime(frames, fps)  # noqa: E731
    tl = otio.schema.Timeline(name=title)
    tl.metadata["creatoros"] = {"fps": fps, "size": plan["size"], "frames": plan["frames"]}
    v = otio.schema.Track(name="V1", kind=otio.schema.TrackKind.Video)
    for s in plan["segments"]:
        ref = otio.schema.ExternalReference(target_url=seg_files[s["id"]],
                                            available_range=otio.opentime.TimeRange(rt(0), rt(s["frames"])))
        c = otio.schema.Clip(name=s["id"], media_reference=ref, source_range=otio.opentime.TimeRange(rt(0), rt(s["frames"])))
        c.metadata["creatoros"] = {"segment": s["id"], "beat": s["beat"], "treatment": s["treatment"], "key": s["key"]}
        v.append(c)
    for b in plan["beats"]:
        v.markers.append(otio.schema.Marker(name=b["id"], marked_range=otio.opentime.TimeRange(
            rt(round(b["t0"] * fps)), rt(round((b["t1"] - b["t0"]) * fps))), metadata={"creatoros": {"beat": b["id"]}}))
    tl.tracks.append(v)
    for name, kind in (("A1", "vo"), ("A2", "bite")):
        a = otio.schema.Track(name=name, kind=otio.schema.TrackKind.Audio)
        cur = 0
        for e in sorted((x for x in plan["audio"] if x["kind"] == kind), key=lambda x: x["t"]):
            st = round(e["t"] * fps)
            if st > cur:
                a.append(otio.schema.Gap(source_range=otio.opentime.TimeRange(duration=rt(st - cur))))
            n = max(1, round(e["dur"] * fps))
            first = round(e.get("in", 0) * fps)
            c = otio.schema.Clip(name=f"{kind}_{e['beat']}", media_reference=otio.schema.ExternalReference(
                target_url=audio_files[e["sha"]], available_range=otio.opentime.TimeRange(rt(0), rt(first + n))),
                source_range=otio.opentime.TimeRange(rt(first), rt(n)))
            c.metadata["creatoros"] = {"beat": e["beat"], "kind": kind}
            a.append(c)
            cur = st + n
        tl.tracks.append(a)
    return tl


def export(conn, store, ws, prod_id, *, fmt: str, actor) -> dict:
    _ask(conn, "timeline.export", actor)
    if fmt not in FORMATS:
        raise InterchangeError(f"format must be one of {list(FORMATS)}")
    p, plan, plan_row, tl_row, segs, cap = _production_parts(conn, store, ws, prod_id)
    if fmt in ("fcp_xml", "cmx_3600") and plan["fps"] not in SMPTE_RATES:
        raise InterchangeError(f"{fmt} needs a standard timecode rate ({', '.join(map(str, SMPTE_RATES))} fps);"
                               f" this video runs at {plan['fps']} fps. Use otio_json, or render at a standard rate")
    missing = [s["id"] for s in plan["segments"] if s["id"] not in segs]
    if missing:
        raise InterchangeError(f"segments without a render: {missing}")
    seg_files = {s["id"]: f"media/{s['id']}.mp4" for s in plan["segments"]}
    audio_files = {}
    for e in plan["audio"]:
        audio_files.setdefault(e["sha"], f"media/{e['kind']}_{e['beat']}_{e['sha'][:8]}" + (".wav" if e["kind"] == "vo" else ".mp4"))
    tl = build_timeline(plan, p["title"], seg_files, audio_files)
    if fmt == "cmx_3600":
        tl.tracks[:] = [tl.tracks[0]]                       # an EDL carries one picture track
    text = otio.adapters.write_to_string(tl, fmt)
    files = {path: segs[sid]["sha256"] for sid, path in seg_files.items()}
    files.update({path: sha for sha, path in audio_files.items()})
    mapping = {"clips": {s["id"]: {"segment": s["id"], "key": s["key"], "artefact": str(segs[s["id"]]["id"]),
                                   "sha": segs[s["id"]]["sha256"]} for s in plan["segments"]},
               "files": files, "plan_sha": plan_row["sha256"]}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("timeline" + FORMATS[fmt]["ext"], text)
        for path, sha in files.items():
            z.writestr(path, _read(store, ws, sha))
        if cap:
            z.writestr("captions.srt", _read(store, ws, cap["sha256"]))
        z.writestr("creatoros-manifest.json", json.dumps({"production": str(prod_id), "format": fmt, **mapping}, indent=1))
        z.writestr("README.txt", f"CreatorOS export of '{p['title']}' as {fmt} for {FORMATS[fmt]['editors']}.\n"
                                 "Supported changes on re-import: removing, reordering and trimming picture clips.\n"
                                 "Everything else is reported and not applied.\n")
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "bundle.zip")
        with open(path, "wb") as f:
            f.write(buf.getvalue())
        sha, _ = store.put_file(ws, path)
        storage.register(conn, store, ws, sha, "application/zip", actor=actor)
    row = conn.execute("insert into timeline_export (workspace_id, production_id, editor, format, bundle_sha256, timeline_sha256,"
                       " mapping, author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s, %s) returning *",
                       (prod_id, FORMATS[fmt]["editors"], fmt, sha, tl_row["sha256"], Jsonb(mapping), *actor)).fetchone()
    audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action="timeline.exported", subject=str(prod_id),
                 detail={"format": fmt, "bundle": sha, "segments": len(plan["segments"])})
    return {"export_id": row["id"], "bundle_sha256": sha, "timeline_text": text, "files": len(files)}


def _clip_segment(clip, mapping):
    md = (clip.metadata or {}).get("creatoros") or {}
    if md.get("segment") in mapping["clips"]:
        return md["segment"]
    if clip.name in mapping["clips"]:
        return clip.name
    ref = clip.media_reference
    url = getattr(ref, "target_url", "") or ""
    base = os.path.basename(url)
    for sid in mapping["clips"]:
        if base == f"{sid}.mp4":
            return sid
    return None


def import_timeline(conn, store, ws, export_id, data: bytes, *, fmt: str, actor) -> dict:
    """Read an edited timeline. Returns the supported changes, everything not applied, missing media, and the
    conform plan. Nothing is rendered until `apply` is called."""
    _ask(conn, "timeline.import", actor)
    ex = conn.execute("select * from timeline_export where id = %s", (export_id,)).fetchone()
    if ex is None:
        raise InterchangeError("no such export")
    if fmt not in FORMATS:
        raise InterchangeError(f"format must be one of {list(FORMATS)}")
    try:
        tl = otio.adapters.read_from_string(data.decode("utf-8"), fmt)
    except Exception as e:  # noqa: BLE001 - an unreadable file is the finding
        raise InterchangeError(f"the edited timeline could not be read as {fmt}: {e}") from None
    mapping = ex["mapping"]
    plan = json.loads(_read(store, ws, mapping["plan_sha"]))
    fps = plan["fps"]
    orig = {s["id"]: s for s in plan["segments"]}
    changes, unsupported, missing = [], [], []
    vids = [t for t in tl.tracks if t.kind == otio.schema.TrackKind.Video]
    auds = [t for t in tl.tracks if t.kind == otio.schema.TrackKind.Audio]
    if not vids:
        raise InterchangeError("the edited timeline has no picture track")
    for k, t in enumerate(vids[1:], 2):
        unsupported.append({"what": "extra picture track", "where": f"V{k} ({t.name})", "why": "only one picture track is"
                            " conformed; extra tracks (overlays, titles) are kept in the imported file but not applied"})
    kept = []
    for item in vids[0]:
        if isinstance(item, otio.schema.Transition):
            unsupported.append({"what": "transition", "where": item.name or "V1", "why": "CreatorOS cuts between segments;"
                                " transitions are not rendered"})
            continue
        if isinstance(item, otio.schema.Gap):
            unsupported.append({"what": "gap", "where": f"V1 at {item.range_in_parent().start_time.value / fps:.2f}s",
                                "why": "an empty gap would be black picture; it is closed up instead"})
            continue
        if not isinstance(item, otio.schema.Clip):
            unsupported.append({"what": type(item).__name__, "where": "V1", "why": "not a clip"})
            continue
        for eff in item.effects:
            unsupported.append({"what": f"effect {eff.effect_name or type(eff).__name__}", "where": item.name,
                                "why": "speed changes, colour and other effects are not applied"})
        sid = _clip_segment(item, mapping)
        url = getattr(item.media_reference, "target_url", "") or ""
        if sid is None:
            (missing if url else unsupported).append({"what": "clip not from this export", "where": item.name,
                                                      "media": url, "why": "its media is not part of the exported bundle"})
            continue
        sr = item.source_range or item.available_range()
        start = int(round(sr.start_time.rescaled_to(fps).value))
        dur = int(round(sr.duration.rescaled_to(fps).value))
        o = orig[sid]
        if start < 0 or start + dur > o["frames"]:
            unsupported.append({"what": "clip extended", "where": sid, "why": f"uses frames {start}-{start + dur} of a"
                                f" {o['frames']}-frame segment; only trims inside the rendered segment are possible"})
            start, dur = max(0, start), min(dur, o["frames"] - max(0, start))
        if dur <= 0:
            continue
        kept.append((sid, start, dur))
    orig_markers = {b["id"] for b in plan["beats"]}
    for m in vids[0].markers:
        if m.name not in orig_markers:
            unsupported.append({"what": "marker", "where": m.name, "why": "markers are kept as notes in the import record only"})
    # audio edits are not applied: narration follows its beat
    exported_audio = sorted((e["kind"], e["beat"], round(e["t"] * fps)) for e in plan["audio"])
    now_audio = []
    for t in auds:
        for c in t:
            if isinstance(c, otio.schema.Clip):
                md = (c.metadata or {}).get("creatoros") or {}
                now_audio.append((md.get("kind", t.name), md.get("beat", c.name), int(round(c.range_in_parent().start_time.value))))
    if auds and FORMATS[fmt]["audio_tracks"] and sorted(now_audio) != exported_audio:
        unsupported.append({"what": "audio edits", "where": "A1/A2", "why": "audio is not conformed from the editor;"
                            " narration and source sound follow their beat's picture"})
    # describe the supported changes
    order = [s for s, _, _ in kept]
    gone = [s for s in orig if s not in order]
    if gone:
        changes.append({"change": "removed", "segments": gone})
    if [s for s in orig if s in order] != order:
        changes.append({"change": "reordered", "order": order})
    for s, a, n in kept:
        if a != 0 or n != orig[s]["frames"]:
            changes.append({"change": "trimmed", "segment": s, "in_frames": a, "frames": n, "was": orig[s]["frames"]})
    new_plan = conform_plan(plan, kept, mapping, unsupported)
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "edited" + FORMATS[fmt]["ext"])
        with open(p, "wb") as f:
            f.write(data)
        fsha, _ = store.put_file(ws, p)
        storage.register(conn, store, ws, fsha, "text/plain", actor=actor)
        q = os.path.join(d, "plan.json")
        with open(q, "w") as f:
            json.dump(new_plan, f, sort_keys=True, separators=(",", ":"))
        psha, _ = store.put_file(ws, q)
        storage.register(conn, store, ws, psha, "application/json", actor=actor)
    row = conn.execute("insert into timeline_import (workspace_id, export_id, format, file_sha256, changes, unsupported,"
                       " missing_media, plan_sha256, author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s,"
                       " %s, %s, %s) returning *", (export_id, fmt, fsha, Jsonb(changes), Jsonb(unsupported), Jsonb(missing),
                                                    psha, *actor)).fetchone()
    audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action="timeline.imported", subject=str(export_id),
                 detail={"changes": [c["change"] for c in changes], "unsupported": len(unsupported), "missing": len(missing)})
    return {"import_id": row["id"], "changes": changes, "unsupported": unsupported, "missing_media": missing,
            "plan": new_plan}


def conform_plan(plan, kept, mapping, unsupported) -> dict:
    """A render plan for the edited cut. Untouched segments keep their exact spec (so the cache reuses them);
    trimmed ones become 'segment_trim' segments cut from the original render and keep its rights sources."""
    fps = plan["fps"]
    orig = {s["id"]: s for s in plan["segments"]}
    segs, t, beat_first = [], 0, {}
    for k, (sid, a, n) in enumerate(kept):
        o = orig[sid]
        if a == 0 and n == o["frames"]:
            s = dict(o)
        else:
            s = {**{x: o[x] for x in ("beat", "treatment", "fps", "size")}, "renderer": "segment_trim", "frames": n,
                 "media": {"src": mapping["clips"][sid]["sha"]},
                 "params": {"in_frames": a, "in": round(a / fps, 4), "from_segment": sid},
                 "rights_from": sorted(o.get("rights_from") or set(o["media"].values()))}
            s["key"] = segment_key(s)
            s["files"] = [s["media"]["src"]]
        s["id"] = f"s{k + 1:03d}"
        s["t0"], s["t1"] = round(t / fps, 4), round((t + n) / fps, 4)
        s["was"] = sid
        beat_first.setdefault(o["beat"], (s["t0"], o["t0"]))
        segs.append(s)
        t += n
    audio = []
    for e in plan["audio"]:
        if e["beat"] not in beat_first:
            continue                       # its beat was cut out
        new0, old0 = beat_first[e["beat"]]
        audio.append({**e, "t": round(e["t"] - old0 + new0, 4)})
    beats = []
    for b in plan["beats"]:
        mine = [s for s in segs if s["beat"] == b["id"]]
        if mine:
            beats.append({**b, "t0": mine[0]["t0"], "t1": mine[-1]["t1"], "segments": [s["id"] for s in mine]})
    dur = round(t / fps, 4)
    for e in audio:
        if e["kind"] == "vo":
            end_pic = next(b["t1"] for b in beats if b["id"] == e["beat"])
            if e["t"] + e["dur"] > end_pic + 0.25:
                unsupported.append({"what": "narration longer than its edited picture", "where": e["beat"],
                                    "why": f"the line runs {e['t'] + e['dur'] - end_pic:.2f}s past its beat and overlaps the next"})
    files = sorted({f for s in segs for f in s.get("files", list(s["media"].values()))} | {e["sha"] for e in audio})
    return {"fps": fps, "size": plan["size"], "frames": t, "duration": dur, "segments": segs, "audio": audio, "beats": beats,
            "files": files, "static_ranges": _shift_ranges(plan["static_ranges"], segs, orig),
            "planned_silence": _shift_ranges(plan.get("planned_silence", []), segs, orig), "captions_required": False,
            "conformed_from": digest("plan", plan)}


def _shift_ranges(ranges, segs, orig):
    out = []
    for s in segs:
        o = orig[s["was"]]
        off = (s["params"].get("in_frames", 0) / s["fps"]) if s["renderer"] == "segment_trim" else 0
        for a, b in ranges:
            lo, hi = max(a, o["t0"] + off), min(b, o["t0"] + off + (s["t1"] - s["t0"]))
            if hi > lo:
                out.append([round(lo - o["t0"] - off + s["t0"], 3), round(hi - o["t0"] - off + s["t0"], 3)])
    return out


def apply(conn, store, ws, import_id, *, actor) -> object:
    """Render the edited cut as a new production of the original (its parent). The original is untouched."""
    _ask(conn, "timeline.import", actor)
    imp = conn.execute("select i.*, e.production_id as source from timeline_import i join timeline_export e on e.id = i.export_id"
                       " where i.id = %s", (import_id,)).fetchone()
    if imp is None:
        raise InterchangeError("no such import")
    if imp["production_id"]:
        return imp["production_id"]
    src = conn.execute("select * from production where id = %s", (imp["source"],)).fetchone()
    plan = json.loads(_read(store, ws, imp["plan_sha256"]))
    if not plan["segments"]:
        raise InterchangeError("the edited timeline has no picture left")
    pid = engine.start(conn, store, ws, pipeline="editor_conform", title=f"{src['title']} (editor cut)", script="",
                       params={}, channel_id=src["channel_id"], parent_id=src["id"], actor=actor, extra_inputs={"plan": plan})
    conn.execute("update timeline_import set production_id = %s where id = %s", (pid, import_id))
    return pid
