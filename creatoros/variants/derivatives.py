"""Derivatives: Shorts, clips, highlights, alternative edits and extracts cut from an approved long-form render.

Planning is rules, not a model ("derivative-rules@1"). It walks every run of consecutive beats in the parent's
timeline and keeps the ones that fit the format, and for each it records the evidence used: topic boundaries
(title cards and changes of cited sources), whether the opening line leans on something said earlier, whether the
ending finishes the thought, segment-level problems found in the parent's review, rights, first-party retention
when it exists (it never does before publishing), and the format's length and shape. Nothing predicts views.

A derivative is a variant (see common.py): its own child production on the parent's pipeline version, with the
parent beats it uses, their segments, the parent's assets and a rights snapshot. It is validated on its own here
and reviewed and approved on its own through Phase 5; the parent's approval counts for nothing.
"""
from __future__ import annotations

import json
import re
import subprocess
import uuid

from psycopg.types.json import Jsonb

from .. import audit
from ..review import common as RC
from ..review import similarity as SIM
from . import common as C
from .common import VariantError

PLANNER = "derivative-rules@1"
# Format limits. Shorts: square or vertical and up to three minutes (YouTube Help, "Understand three-minute YouTube
# Shorts", read 21 Dec 2026). The other formats are CreatorOS planning defaults, not platform rules.
FORMATS = {
    "short": {"aspect": "vertical", "min_seconds": 15, "max_seconds": 180, "target_seconds": 45,
              "basis": "YouTube Help: Shorts are square or vertical and up to 3 minutes; 15 s minimum is a CreatorOS default"},
    "clip": {"aspect": "landscape", "min_seconds": 10, "max_seconds": 600, "target_seconds": 90, "basis": "CreatorOS default"},
    "highlight": {"aspect": "landscape", "min_seconds": 10, "max_seconds": 120, "target_seconds": 45, "basis": "CreatorOS default"},
    "extract": {"aspect": "landscape", "min_seconds": 30, "max_seconds": 900, "target_seconds": 180, "basis": "CreatorOS default"},
    "alt_edit": {"aspect": "landscape", "min_seconds": 10, "max_seconds": 3600, "target_seconds": 300, "basis": "CreatorOS default"},
}
# Words that make an opening line lean on something said before it.
DEPENDENT = {"it", "its", "it's", "this", "that", "these", "those", "they", "them", "their", "he", "she", "his", "her",
             "yet", "but", "and", "so", "then", "also", "however", "there", "here", "such", "both", "which"}
RELATIVE_TIME = re.compile(r"\b(the next (year|day|month|decade)|the following|that (year|day|time)|later that|the same year|"
                           r"a year later|soon after|afterwards)\b", re.I)
DUPLICATE, OVERLAP = 0.8, 0.5
CAPTION_CHARS = {"vertical": 64, "landscape": 84}     # two lines of 32 / 42 characters: CreatorOS readability rule
CAPTION_CPS = 20                                     # characters a second: CreatorOS readability rule


def _first_word(text):
    w = C.words(text.lower())
    return w[0] if w else ""


def _opening_dependency(text) -> list[str]:
    out = []
    fw = _first_word(text)
    if fw in DEPENDENT:
        out.append(f"opens with '{text.split()[0]}', which refers back to something said earlier")
    m = RELATIVE_TIME.search(text)
    if m:
        out.append(f"'{m.group(0)}' is relative to a date given earlier")
    return out


def _ending_problem(text) -> str | None:
    t = text.rstrip()
    if not t:
        return "the last line is empty"
    if t.endswith("?"):
        return "the last line asks a question that the derivative does not answer"
    if t[-1] in ":;,-—–":
        return f"the last line ends on '{t[-1]}', mid-thought"
    if t[-1] not in ".!\"'”’)":
        return "the last line has no closing punctuation"
    return None


def _size(fmt, params):
    w, h = int(params.get("width", 1280)), int(params.get("height", 720))
    lo, hi = min(w, h), max(w, h)
    return (lo, hi) if FORMATS[fmt]["aspect"] == "vertical" else (hi, lo)


# -- planning -------------------------------------------------------------------------------------------------------

def _beat_signals(conn, par):
    """Per-beat facts from the parent's own records: unresolved findings, failed checks and rights by segment."""
    pid = par["production"]["id"]
    bad = {}
    for f in conn.execute("select f.*, (select decision from finding_decision d where d.finding_id = f.id order by"
                          " created_at desc limit 1) as decision from review_finding f where production_id = %s", (pid,)):
        if f["decision"] == "rejected" or f["severity"] == "minor":
            continue
        if f["beat_id"]:
            bad.setdefault(f["beat_id"], []).append(f"{f['category']}: {f['finding']}")
    seg_beat = {s["id"]: s["beat"] for s in par["plan"]["segments"]}
    for f in conn.execute("select * from review_finding where production_id = %s and segment_id is not null and"
                          " severity <> 'minor'", (pid,)):
        b = seg_beat.get(f["segment_id"])
        if b:
            bad.setdefault(b, []).append(f"{f['category']}: {f['finding']}")
    asset_rights = {}
    for aid, r in C.rights_snapshot(conn, pid)[1].items():
        asset_rights[r["title"]] = r
    return bad, asset_rights


def _retention(conn, par):
    ids = [str(r["id"]) for r in RC.lineage(conn, par["production"]["id"])]
    pub = conn.execute("select yt_video_id from upload_job where production_id::text = any(%s) and yt_video_id is not null"
                       " union all select yt_video_id from publication where production->>'production_id' = any(%s) and"
                       " yt_video_id is not null limit 1", (ids, ids)).fetchone()   # published by CreatorOS, or recorded
    if pub is None:
        return {"available": False, "basis": "the parent has no publication record, so there is no first-party retention"}
    n = conn.execute("select count(*) as n from metric_value where yt_video_id = %s and (metric ilike '%%retention%%' or"
                     " metric ilike '%%watchratio%%')", (pub["yt_video_id"],)).fetchone()["n"]
    return {"available": bool(n), "yt_video_id": pub["yt_video_id"],
            "basis": f"{n} first-party retention figures for the parent" if n else
            "published, but no retention figures have been ingested"}


def windows(conn, par, fmt, *, limits=None) -> tuple[list[dict], dict]:
    """Every run of consecutive beats, with its evidence; and a tally of why the others were left out."""
    spec = {**FORMATS[fmt], **(limits or {})}
    beats = par["plan"]["beats"]
    parsed = {b["id"]: b for b in par["parsed"]["beats"]}
    bad, asset_rights = _beat_signals(conn, par)
    retention = _retention(conn, par)
    seg_by_id = {s["id"]: s for s in par["plan"]["segments"]}
    starts = set()                      # topic boundaries: after a title card, or where the cited sources change
    prev_sources = None
    for k, b in enumerate(beats):
        if b["kind"] == "C":
            starts.add(k + 1)
        elif b["kind"] == "N" and prev_sources is not None and set(b.get("sources") or []) - set(prev_sources):
            starts.add(k)
        if b["kind"] == "N":
            prev_sources = b.get("sources") or []
    first_n = next((k for k, b in enumerate(beats) if b["kind"] != "C"), 0)
    starts.add(first_n)
    ends = {k - 1 for k in starts if k > 0} | {len(beats) - 1}
    out, skipped = [], {}

    def skip(why):
        skipped[why] = skipped.get(why, 0) + 1

    for i in range(len(beats)):
        for j in range(i, len(beats)):
            win = beats[i:j + 1]
            if win[0]["kind"] == "C" or win[-1]["kind"] == "C":
                skip("starts or ends on a title card")
                continue
            secs = round(sum(b["t1"] - b["t0"] for b in win), 3)
            if secs < spec["min_seconds"]:
                skip(f"shorter than {spec['min_seconds']} s")
                continue
            if secs > spec["max_seconds"]:
                skip(f"longer than {spec['max_seconds']} s")
                continue
            problems = [f"{b['id']}: {p}" for b in win for p in bad.get(b["id"], [])]
            if problems:
                skip("contains a beat with an unresolved review finding")
                continue
            narr = [b for b in win if b["kind"] == "N"]
            if not narr and fmt != "highlight":
                skip("has no narration")
                continue
            segs = [seg_by_id[s] for b in win for s in b["segments"]]
            assets = sorted({s["params"].get("asset", "") for s in segs if s["params"].get("asset")})
            rights_notes = []
            for a in assets:
                r = asset_rights.get(a)
                if r and r["rights_basis"] == "commentary_claim":
                    rights_notes.append(f"{a}: commentary claim; the derivative needs its own documented exception")
            opening = _opening_dependency(win[0]["text"]) if win[0]["kind"] == "N" else []
            ending = _ending_problem(win[-1]["text"]) if win[-1]["kind"] in ("N", "B") else None
            unsourced = [b["id"] for b in narr if par["research"] is not None and not b.get("sources")]
            ev = {
                "topic_boundary": {"starts_at_boundary": i in starts, "ends_at_boundary": j in ends,
                                   "basis": "title cards and changes in the cited sources in the parent's script"},
                "opening": {"depends_on_earlier": bool(opening), "notes": opening},
                "ending": {"complete": ending is None, "note": ending},
                "facts": {"every_line_sourced": not unsourced, "unsourced": unsourced,
                          "basis": "the parent's research record (Phase 3 research check)"},
                "segment_quality": {"problems": problems, "basis": "the parent's review findings by beat and segment"},
                "rights": {"assets": assets, "notes": rights_notes},
                "retention": retention,
                "format": {"format": fmt, "seconds": secs, "limits": {k: spec[k] for k in ("min_seconds", "max_seconds")},
                           "aspect": spec["aspect"], "reframe": "footage is centre-cropped" if
                           spec["aspect"] == "vertical" and any(s["renderer"] == "footage" for s in segs) else "none",
                           "basis": spec["basis"]},
                "performance": "no performance is predicted; nothing here is evidence of audience success",
            }
            hook_text = win[0]["text"]
            hook = {"text": hook_text, "beat": win[0]["id"],
                    "features": {"has_number": bool(C.numbers(hook_text)), "is_question": hook_text.rstrip().endswith("?"),
                                 "words": len(C.words(hook_text))},
                    "why": "the first line of the run; its features are descriptive, not a prediction"}
            structure = {"opening": win[0]["id"], "body": [b["id"] for b in win[1:-1]], "ending": win[-1]["id"]}
            out.append({"i": i, "j": j, "beat_ids": [b["id"] for b in win], "seconds": secs,
                        "source_segments": [{"segment": s["id"], "beat": s["beat"], "t0": s["t0"], "t1": s["t1"],
                                             "treatment": s["treatment"]} for s in segs],
                        "evidence": ev, "context_needed": bool(opening) or bool(ending),
                        "context_notes": opening + ([ending] if ending else []), "hook": hook, "structure": structure,
                        "parsed": [parsed[b] for b in [x["id"] for x in win] if b in parsed]})
    return out, skipped


def _order(c, target):
    ev = c["evidence"]
    return (c["context_needed"], -(ev["topic_boundary"]["starts_at_boundary"] + ev["topic_boundary"]["ends_at_boundary"]),
            abs(c["seconds"] - target), c["i"])


def _overlap(a, b) -> float:
    a, b = set(a), set(b)
    return len(a & b) / len(a | b) if a and b else 0.0


def _against_existing(conn, root, beat_ids, text, exclude=None) -> list[dict]:
    """Overlap with every live candidate and derivative of the same video (beats, then wording)."""
    out = []
    mine = SIM.shingles(text)
    for r in conn.execute("select c.id, c.beat_ids, c.status, c.parent_production_id, c.format from derivative_candidate c"
                          " where c.status in ('proposed', 'accepted', 'produced')"):
        if exclude and r["id"] == exclude:
            continue
        if RC.video_root(conn, r["parent_production_id"]) != root:
            continue
        ov = _overlap(beat_ids, r["beat_ids"])
        if ov >= OVERLAP:
            out.append({"other": str(r["id"]), "other_status": r["status"], "beat_overlap": round(ov, 3),
                        "other_beats": r["beat_ids"], "format": r["format"]})
    for v in conn.execute("select id, source_beats, status from variant where kind = 'derivative' and parent_root_id = %s"
                          " and status not in ('rejected', 'cancelled', 'failed')", (root,)):
        theirs = " ".join(b["text"] for b in v["source_beats"])
        j = SIM.jaccard(mine, SIM.shingles(theirs))
        ov = _overlap(beat_ids, [b["parent_beat"] for b in v["source_beats"]])
        if ov >= OVERLAP or j >= OVERLAP:
            out.append({"other_variant": str(v["id"]), "beat_overlap": round(ov, 3), "wording_overlap": round(j, 3)})
    return out


def propose(conn, store, ws, parent_id, beat_ids, *, fmt="short", actor, limits=None, evidence=None) -> str:
    """Record one candidate (by a person or by the planner), with its similarity to the others. A near-identical
    candidate is recorded as rejected, with the reason, so the attempt and the decision both stay on record."""
    if fmt not in FORMATS:
        raise VariantError(f"format must be one of {', '.join(FORMATS)}")
    par = C.parent(conn, store, ws, parent_id)
    C.ask(conn, "derivative.plan", actor, channel_id=par["production"]["channel_id"], subject_id=str(parent_id))
    wins, _ = windows(conn, par, fmt, limits={"min_seconds": 0, "max_seconds": 10 ** 6})
    match = next((w for w in wins if w["beat_ids"] == list(beat_ids)), None)
    if match is None:
        raise VariantError("the beats must be a run of consecutive beats of the parent, starting and ending on a line")
    spec = {**FORMATS[fmt], **(limits or {})}
    text = " ".join(b["text"] for b in match["parsed"])
    sim = _against_existing(conn, par["root"], list(beat_ids), text)
    status, reason = "proposed", ""
    dup = [s for s in sim if s.get("beat_overlap", 0) >= DUPLICATE or s.get("wording_overlap", 0) >= DUPLICATE]
    if dup:
        status = "rejected"
        reason = (f"near-identical to {dup[0].get('other') or dup[0].get('other_variant')}"
                  f" (beat overlap {dup[0].get('beat_overlap', 0):.0%}); it would say effectively the same thing")
    elif not spec["min_seconds"] <= match["seconds"] <= spec["max_seconds"]:
        status, reason = "rejected", (f"{match['seconds']} s is outside the {fmt} limits "
                                      f"({spec['min_seconds']}-{spec['max_seconds']} s)")
    ev = dict(match["evidence"])
    ev["format"]["limits"] = {k: spec[k] for k in ("min_seconds", "max_seconds")}
    if limits:
        ev["format"]["limits_override"] = {"values": limits, "why": "set by the caller for this candidate"}
    if evidence:
        ev["proposer"] = evidence
    cid = conn.execute(
        "insert into derivative_candidate (workspace_id, parent_production_id, channel_id, format, beat_ids, source_segments,"
        " seconds, evidence, context_needed, context_notes, hook, structure, similarity, status, status_reason, planner,"
        " author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
        " returning id",
        (parent_id, par["production"]["channel_id"], fmt, list(beat_ids), Jsonb(match["source_segments"]), match["seconds"],
         Jsonb(ev), match["context_needed"], Jsonb(match["context_notes"]), Jsonb(match["hook"]), Jsonb(match["structure"]),
         Jsonb(sim), status, reason, PLANNER if actor[0] == "step" else f"person:{actor[1]}", *actor)).fetchone()["id"]
    audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action="derivative.candidate", subject=str(cid),
                 detail={"parent": str(parent_id), "beats": list(beat_ids), "status": status, "reason": reason,
                         "similar": len(sim)})
    return str(cid)


def plan(conn, store, ws, parent_id, *, fmt="short", actor=("step", "derivatives.plan"), limit=3, limits=None) -> dict:
    """Propose up to `limit` candidates by the rules above. Returns them with the tally of what was left out."""
    par = C.parent(conn, store, ws, parent_id)
    C.ask(conn, "derivative.plan", actor, channel_id=par["production"]["channel_id"], subject_id=str(parent_id))
    spec = {**FORMATS[fmt], **(limits or {})}
    wins, skipped = windows(conn, par, fmt, limits=limits)
    wins.sort(key=lambda c: _order(c, spec["target_seconds"]))
    from ..opportunity import lessons as LS
    notes = [{"lesson": str(x["id"]), "statement": x["statement"], "kind": x["kind"], "scope": x["scope"]}
             for x in LS.adopted_for(conn, par["production"]["channel_id"]) if x["factor"] in ("format", "length")]
    chosen, ids = [], []
    for w in wins:
        if len(chosen) >= limit:
            break
        if any(_overlap(w["beat_ids"], c["beat_ids"]) >= OVERLAP for c in chosen):
            skipped["overlaps a better candidate in this plan"] = skipped.get("overlaps a better candidate in this plan", 0) + 1
            continue
        chosen.append(w)
        ids.append(propose(conn, store, ws, parent_id, w["beat_ids"], fmt=fmt, actor=actor, limits=limits,
                           evidence={"rule": PLANNER, "order": "no context needed first, then topic boundaries, then closest"
                                     f" to {spec['target_seconds']} s, then earliest",
                                     "adopted_lessons": notes or "none about format or length",
                                     "lessons_note": "shown to the person deciding; the rules change only by a new"
                                                     " planner version, never from a lesson by itself"}))
    audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action="derivative.planned", subject=str(parent_id),
                 detail={"format": fmt, "considered": len(wins) + sum(skipped.values()), "proposed": len(ids),
                         "left_out": skipped})
    return {"candidates": ids, "considered": len(wins) + sum(skipped.values()), "left_out": skipped, "planner": PLANNER}


def reject(conn, candidate_id, *, actor, reason):
    c = conn.execute("select * from derivative_candidate where id = %s", (candidate_id,)).fetchone()
    if c is None:
        raise VariantError("no such candidate")
    if len(reason.strip()) < 5:
        raise VariantError("give a reason")
    C.ask(conn, "derivative.decide", actor, channel_id=c["channel_id"], subject_id=str(candidate_id))
    conn.execute("update derivative_candidate set status = 'rejected', status_reason = %s where id = %s and status = 'proposed'",
                 (reason, candidate_id))
    audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action="derivative.candidate_rejected",
                 subject=str(candidate_id), detail={"reason": reason[:300]})


def accept(conn, store, ws, candidate_id, *, actor, title, keep_context_problem=False) -> str:
    """A person turns a candidate into a planned derivative variant (nothing renders yet)."""
    c = conn.execute("select * from derivative_candidate where id = %s", (candidate_id,)).fetchone()
    if c is None:
        raise VariantError("no such candidate")
    if c["status"] != "proposed":
        raise VariantError(f"the candidate is {c['status']}" + (f": {c['status_reason']}" if c["status_reason"] else ""))
    C.ask(conn, "derivative.decide", actor, channel_id=c["channel_id"], subject_id=str(candidate_id))
    if c["context_needed"] and not keep_context_problem:
        raise VariantError("this candidate needs context it does not contain (" + "; ".join(c["context_notes"]) +
                           "); choose another run of beats, or accept it knowing validation will block it")
    par = C.parent(conn, store, ws, c["parent_production_id"])
    sim = _against_existing(conn, par["root"], c["beat_ids"], " ".join(
        b["text"] for b in par["parsed"]["beats"] if b["id"] in c["beat_ids"]), exclude=c["id"])
    if any(s.get("beat_overlap", 0) >= DUPLICATE or s.get("wording_overlap", 0) >= DUPLICATE for s in sim):
        conn.execute("update derivative_candidate set status = 'rejected', status_reason = %s, similarity = %s where id = %s",
                     ("a near-identical derivative was planned meanwhile", Jsonb(sim), candidate_id))
        raise VariantError("a near-identical derivative was planned meanwhile; this candidate is now rejected")
    parsed = {b["id"]: b for b in par["parsed"]["beats"]}
    beats = [parsed[b] for b in c["beat_ids"]]
    script = C.script_from(title, beats)
    fmt = c["format"]
    w, h = _size(fmt, par["production"]["params"])
    params = {**par["production"]["params"], "width": w, "height": h}
    asset_ids, snap = C.rights_snapshot(conn, par["production"]["id"])
    plan_beats = {b["id"]: b for b in par["plan"]["beats"]}
    source_beats = [{"beat": b["id"], "parent_beat": b["id"], "text": b["text"], "source_text": b["text"],
                     "sources": b.get("sources", []), "treatment": b["treatment"],
                     "parent_t0": plan_beats[b["id"]]["t0"], "parent_t1": plan_beats[b["id"]]["t1"]} for b in beats]
    dropped = [b["id"] for b in par["plan"]["beats"] if b["id"] not in c["beat_ids"]]
    vid = conn.execute(
        "insert into variant (workspace_id, kind, parent_production_id, parent_root_id, candidate_id, format, source_language,"
        " language, channel_id, parent_pipeline_id, pipeline_id, title, source_beats, source_segments, source_asset_ids,"
        " rights, modifications, script, script_sha256, params, author_kind, author_ref) values (app_workspace(),"
        " 'derivative', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) returning id",
        (par["production"]["id"], par["root"], c["id"], fmt, _lang(par), _lang(par), par["production"]["channel_id"],
         par["pipeline"]["id"], par["pipeline"]["id"], title, Jsonb(source_beats), Jsonb(c["source_segments"]), asset_ids, Jsonb(snap),
         Jsonb({"size": [w, h], "aspect": FORMATS[fmt]["aspect"], "dropped_beats": dropped, "title": title,
                "text_changed": False, "context_problem_accepted": bool(c["context_needed"])}),
         script, C.sha(script), Jsonb(params), *actor)).fetchone()["id"]
    conn.execute("update derivative_candidate set status = 'accepted' where id = %s", (c["id"],))
    C.log(conn, vid, "planned", actor, candidate=str(c["id"]), parent=str(par["production"]["id"]), beats=c["beat_ids"],
          pipeline=f"{par['pipeline']['name']}@{par['pipeline']['version']}", format=fmt)
    return str(vid)


def _lang(par) -> str:
    return (par["production"]["params"].get("language") or "en")


# -- validation (the derivative's own; Phase 5 review runs on its render as well) ----------------------------------

def _probe(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height:format=duration",
                        "-of", "json", path], capture_output=True, text=True)
    j = json.loads(r.stdout or "{}")
    st = (j.get("streams") or [{}])[0]
    return {"width": st.get("width"), "height": st.get("height"), "duration": float(j.get("format", {}).get("duration") or 0)}


def validate(conn, store, ws, variant_id, *, actor=("step", "derivatives.validate")) -> dict:
    """Check the derivative itself: opening, context, facts against the parent, ending, shape, captions, rights and
    duplicates. Every result is stored; failures feed the readiness engine. Does not pass because the parent passed."""
    v = C.get(conn, variant_id)
    if v["kind"] != "derivative":
        raise VariantError("not a derivative")
    C.ask(conn, "variant.validate", actor, channel_id=v["channel_id"], subject_id=str(variant_id))
    run = uuid.uuid4()
    res = []

    def add(check, result, severity, finding="", evidence=None, beat=None):
        res.append((check, result, severity, finding, evidence or {}, beat))

    fmt = FORMATS[v["format"]]
    child = RC.production(conn, v["child_production_id"]) if v["child_production_id"] else None
    plan = RC.plan(conn, store, ws, child["id"]) if child and child["status"] == "done" else None
    beats = plan["beats"] if plan else []
    narr = [b for b in beats if b["kind"] in ("N", "B")]
    src = {b["beat"]: b for b in v["source_beats"]}
    if not plan:
        add("render", "fail", "critical", "the derivative has no finished render to check")
    else:
        first = narr[0] if narr else None
        dep = _opening_dependency(first["text"]) if first else ["there is no narrated opening"]
        add("coherent_opening", "fail" if dep else "pass", "critical" if dep else "minor", "; ".join(dep),
            {"opening": first["text"] if first else None}, first["id"] if first else None)
        rel = [(b["id"], m.group(0)) for b in narr[1:] for m in [RELATIVE_TIME.search(b["text"])] if m]
        given = " ".join(b["text"] for b in narr)
        missing_ref = [(bid, ph) for bid, ph in rel if not C.numbers(given.split(ph)[0])]
        add("independent_context", "fail" if missing_ref else "pass", "critical" if missing_ref else "minor",
            "; ".join(f"{bid}: '{ph}' has no date before it in the derivative" for bid, ph in missing_ref),
            {"relative_phrases": rel})
        changed = [b["id"] for b in narr if b["id"] in src and b["text"] != src[b["id"]]["source_text"]]
        orphan = [b["id"] for b in narr if b["id"] not in src]
        nums = [b["id"] for b in narr if b["id"] in src and C.numbers(b["text"]) != C.numbers(src[b["id"]]["source_text"])]
        uns = [b["id"] for b in narr if b["kind"] == "N" and b["id"] in src and not src[b["id"]]["sources"]
               and RC.research(conn, store, ws, child["id"]) is not None]
        bad = changed or orphan or nums or uns
        add("accurate_facts", "fail" if bad else "pass", "critical" if (orphan or nums) else ("major" if bad else "minor"),
            "; ".join(filter(None, [f"wording changed from the parent in {changed}" if changed else "",
                                    f"lines with no parent beat {orphan}" if orphan else "",
                                    f"numbers differ from the parent in {nums}" if nums else "",
                                    f"lines without a cited source {uns}" if uns else ""])),
            {"compared_with": "the approved parent's beats and research", "beats": len(narr)})
        end = _ending_problem(narr[-1]["text"]) if narr else "no narration"
        add("complete_narrative", "fail" if end else "pass", "critical" if end else "minor", end or "",
            {"last_line": narr[-1]["text"] if narr else None}, narr[-1]["id"] if narr else None)
        tail = round(beats[-1]["t1"] - beats[-1]["t0"], 3) if beats else 0
        add("suitable_ending", "fail" if tail < 0.8 else "pass", "major" if tail < 0.8 else "minor",
            "the last beat is under 0.8 s, so the ending is clipped" if tail < 0.8 else "", {"last_beat_seconds": tail})
        final = conn.execute("select * from artefact where id = %s", (child["final_artefact_id"],)).fetchone() \
            if child["final_artefact_id"] else None
        info = _probe(RC.to_temp(store, ws, final["sha256"], ".mp4")) if final else {}
        w, h = info.get("width"), info.get("height")
        want_vertical = fmt["aspect"] == "vertical"
        shape_ok = bool(w and h) and ((h >= w) if want_vertical else (w > h))
        add("aspect_ratio", "pass" if shape_ok else "fail", "minor" if shape_ok else "critical",
            "" if shape_ok else f"{w}x{h} is not {'square or vertical' if want_vertical else 'landscape'} as a {v['format']} needs",
            {"width": w, "height": h, "rule": fmt["basis"]})
        dur = info.get("duration", 0)
        lim = (conn.execute("select evidence from derivative_candidate where id = %s", (v["candidate_id"],)).fetchone()
               ["evidence"]["format"].get("limits"))
        ok = lim["min_seconds"] - 0.5 <= dur <= lim["max_seconds"] + 0.5
        add("duration", "pass" if ok else "fail", "minor" if ok else "critical",
            "" if ok else f"{dur:.1f} s is outside {lim['min_seconds']}-{lim['max_seconds']} s", {"seconds": round(dur, 2),
                                                                                                    "limits": lim})
        srt = RC.captions(conn, store, ws, child["id"])
        cues = []
        if srt:
            from ..publishing import packages as PK
            cues = PK.parse_srt(srt)
        limit = CAPTION_CHARS[fmt["aspect"]]
        long = [c["text"][:40] for c in cues if len(c["text"]) > limit]
        fast = [c["text"][:40] for c in cues if (c["end"] - c["start"]) > 0 and len(c["text"]) / (c["end"] - c["start"]) > CAPTION_CPS]
        if not cues:
            add("captions_readable", "fail", "critical", "no captions", {})
        else:
            add("captions_readable", "fail" if (long or fast) else "pass", "major" if (long or fast) else "minor",
                "; ".join(filter(None, [f"{len(long)} cue(s) longer than {limit} characters" if long else "",
                                        f"{len(fast)} cue(s) faster than {CAPTION_CPS} characters a second" if fast else ""])),
                {"cues": len(cues), "too_long": long, "too_fast": fast, "rule": "CreatorOS readability rule"})
    drift = C.rights_drift(conn, v)
    add("rights_unchanged", "fail" if drift else "pass", "critical" if drift else "minor", "; ".join(drift),
        {"snapshot_assets": len(v["rights"])})
    sim = _against_existing(conn, v["parent_root_id"], [b["parent_beat"] for b in v["source_beats"]],
                            " ".join(b["text"] for b in v["source_beats"]), exclude=v["candidate_id"])
    sim = [s for s in sim if s.get("other_variant") != str(v["id"])]
    dup = [s for s in sim if s.get("beat_overlap", 0) >= DUPLICATE or s.get("wording_overlap", 0) >= DUPLICATE]
    add("not_duplicate", "fail" if dup else ("warn" if sim else "pass"), "critical" if dup else ("major" if sim else "minor"),
        "near-identical to another derivative of the same video" if dup else ("overlaps another derivative" if sim else ""),
        {"similar": sim})
    parent_ok = True
    try:
        C.parent(conn, store, ws, v["parent_production_id"])
    except VariantError as e:
        parent_ok = False
        add("parent_link", "fail", "critical", str(e), {"parent": str(v["parent_production_id"])})
    if parent_ok:
        add("parent_link", "pass", "minor", "", {"parent": str(v["parent_production_id"]), "root": str(v["parent_root_id"])})
    return _store(conn, v, run, res, actor)


def _store(conn, v, run, res, actor) -> dict:
    for check, result, severity, finding, evidence, beat in res:
        conn.execute("insert into variant_check (workspace_id, variant_id, production_id, run, check_id, result, severity,"
                     " finding, evidence, beat_id, author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s,"
                     " %s, %s, %s, %s)", (v["id"], v["child_production_id"], run, check, result, severity, finding,
                                          Jsonb(C._j(evidence)), beat, *actor))
    fails = [r for r in res if r[1] == "fail"]
    C.log(conn, v["id"], "validated", actor, run=str(run), checks=len(res), failed=[r[0] for r in fails])
    return {"run": str(run), "checks": {r[0]: r[1] for r in res}, "failed": [{"check": r[0], "severity": r[2],
                                                                              "finding": r[3]} for r in fails]}


def latest_checks(conn, variant_id) -> list[dict]:
    r = conn.execute("select run from variant_check where variant_id = %s order by created_at desc limit 1",
                     (variant_id,)).fetchone()
    if r is None:
        return []
    return conn.execute("select * from variant_check where run = %s order by created_at", (r["run"],)).fetchall()
