"""Duplicate and near-duplicate checks across the same video, the same channel and the user's other channels.

All deterministic: word 5-gram overlap for scripts, source-range overlap for footage, file hashes for segments
and thumbnails, picture hashes for look-alike thumbnails, the Phase 4 title rules for packaging. Recurring
branding is not a duplicate: title cards and beats marked `template=yes` in the script are left out.
Renders of the same video (repairs) are never compared with each other.
"""
from __future__ import annotations

import re

from psycopg.types.json import Jsonb

from .. import audit
from . import common as C

SHINGLE = 5
REUSED, NEAR = 0.9, 0.5
TEMPLATE_TREATMENTS = ("title_card",)


def _narration(plan, script_text) -> str:
    templ = set()
    for line in script_text.splitlines():
        if "template=yes" in line:
            m = re.search(r"id=(\w+)", line)
            if m:
                templ.add(m.group(1))
    return " ".join(b["text"] for b in plan["beats"] if b["treatment"] not in TEMPLATE_TREATMENTS and b["id"] not in templ)


def shingles(text: str) -> set:
    w = re.findall(r"[a-z0-9']+", text.lower())
    return {" ".join(w[i:i + SHINGLE]) for i in range(max(0, len(w) - SHINGLE + 1))}


def jaccard(a: set, b: set) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def _family(conn, prod_id) -> set:
    """Phase 9: renders a variant may reuse without it being duplication. A derivative or language variant reuses its
    parent's material by design, and a language variant is the same content as its parent and its siblings, so those
    are left out. Sibling derivatives of one video ARE compared: two Shorts saying the same thing are duplicates."""
    out = set()
    v = conn.execute("select * from variant where child_production_id = %s", (prod_id,)).fetchone()
    if v is not None:
        out |= {r["id"] for r in C.lineage(conn, v["parent_production_id"])}
        if v["kind"] == "localisation":
            out |= {r["child_production_id"] for r in conn.execute(
                "select child_production_id from variant where parent_root_id = %s and child_production_id is not null",
                (v["parent_root_id"],))}
    root = C.video_root(conn, prod_id)
    for r in conn.execute("select kind, child_production_id from variant where parent_root_id = %s and child_production_id"
                          " is not null", (root,)):
        out.add(r["child_production_id"])           # the parent is not a duplicate of its own variants
    return out


def _others(conn, prod_id):
    """The newest finished render of every other video."""
    mine = {r["id"] for r in C.lineage(conn, prod_id)} | _family(conn, prod_id)
    rows = conn.execute("select * from production where status = 'done' order by created_at desc").fetchall()
    seen, out = set(), []
    for r in rows:
        if r["id"] in mine:
            continue
        root = C.video_root(conn, r["id"])
        if root in seen:
            continue
        seen.add(root)
        out.append(r)
    return out


def _scope(p, o):
    return "same_channel" if p["channel_id"] == o["channel_id"] else "other_channel"


def run(conn, store, ws, prod_id, *, actor=("step", "review.similarity")) -> dict:
    p = C.production(conn, prod_id)
    C.ask(conn, "similarity.run", actor, channel_id=p["channel_id"], subject_id=str(prod_id))
    plan = C.plan(conn, store, ws, prod_id)
    if plan is None:
        raise C.ReviewError("the render has no plan to compare")
    text = _narration(plan, C.script(conn, store, ws, prod_id))
    mine = shingles(text)
    found = []

    def add(kind, scope, sev, evidence, other=None, score=None):
        found.append((kind, scope, other, score, sev, evidence))

    # within the video: the same source range twice, the same rendered segment twice
    used = {}
    for s in plan["segments"]:
        src = s["media"].get("src")
        if src and "in" in s["params"]:
            a = float(s["params"]["in"])
            b = a + s["frames"] / s["fps"]
            for (src2, x, y, sid) in used.get(src, []):
                if a < y - 0.05 and b > x + 0.05:
                    add("repeated_shot", "same_video", "critical", {"segment": s["id"], "repeats": sid,
                                                                     "range": [round(a, 2), round(b, 2)]})
            used.setdefault(src, []).append((src, a, b, s["id"]))
    segs = conn.execute("select item, sha256 from artefact where production_id = %s and node_id = 'render'",
                        (prod_id,)).fetchall()
    tmpl_segs = {s["id"] for s in plan["segments"] if s["treatment"] in TEMPLATE_TREATMENTS}
    by_sha = {}
    for r in segs:
        if r["item"] in tmpl_segs:
            continue
        if r["sha256"] in by_sha:
            add("duplicate_segment", "same_video", "major", {"segment": r["item"], "same_file_as": by_sha[r["sha256"]]})
        by_sha.setdefault(r["sha256"], r["item"])

    for o in _others(conn, prod_id):
        oplan = C.plan(conn, store, ws, o["id"])
        if oplan is None:
            continue
        theirs = shingles(_narration(oplan, C.script(conn, store, ws, o["id"])))
        j = jaccard(mine, theirs)
        if j >= REUSED:
            add("reused_script", _scope(p, o), "critical", {"overlap": round(j, 3), "shared_5grams": len(mine & theirs),
                                                            "other_title": o["title"]}, o["id"], j)
        elif j >= NEAR:
            ex = sorted(mine & theirs)[:5]
            add("near_duplicate_script", _scope(p, o), "major", {"overlap": round(j, 3), "examples": ex,
                                                                  "other_title": o["title"]}, o["id"], j)
        for s in plan["segments"]:
            src = s["media"].get("src")
            if not src or "in" not in s["params"]:
                continue
            a = float(s["params"]["in"])
            b = a + s["frames"] / s["fps"]
            for t in oplan["segments"]:
                if t["media"].get("src") == src and "in" in t["params"]:
                    x = float(t["params"]["in"])
                    y = x + t["frames"] / t["fps"]
                    ov = min(b, y) - max(a, x)
                    if ov >= 1.0:
                        add("repeated_sequence", _scope(p, o), "major", {"segment": s["id"], "other_segment": t["id"],
                            "source_range": [round(max(a, x), 2), round(min(b, y), 2)], "seconds": round(ov, 2),
                            "other_title": o["title"]}, o["id"], ov)
        theirs_segs = {r["sha256"]: r["item"] for r in conn.execute(
            "select item, sha256 from artefact where production_id = %s and node_id = 'render'", (o["id"],))}
        for sha, item in by_sha.items():
            if sha in theirs_segs:
                add("duplicate_segment", _scope(p, o), "major", {"segment": item, "other_segment": theirs_segs[sha],
                                                                  "other_title": o["title"]}, o["id"])
    _packaging(conn, prod_id, add)
    rid = conn.execute("insert into review_run (workspace_id, production_id, kind, reviewer, inputs, categories, author_kind,"
                       " author_ref) values (app_workspace(), %s, 'similarity', 'similarity v1', %s, %s, %s, %s) returning id",
                       (prod_id, Jsonb({"shingles": len(mine), "compared_videos": len(_others(conn, prod_id))}),
                        Jsonb({"repetition": "run"}), *actor)).fetchone()["id"]
    ids = []
    for kind, scope, other, score, sev, ev in found:
        ids.append(str(conn.execute(
            "insert into similarity_finding (workspace_id, production_id, run_id, kind, scope, other_production_id, score,"
            " severity, evidence, author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
            " returning id", (prod_id, rid, kind, scope, other, score, sev, Jsonb(ev), *actor)).fetchone()["id"]))
    audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action="review.similarity", subject=str(prod_id),
                 detail={"run": str(rid), "findings": len(ids)})
    return {"run": str(rid), "findings": ids}


def _packaging(conn, prod_id, add):
    from ..planning import packaging as P
    idea = C.idea_for(conn, prod_id)
    if idea is None:
        return
    t = conn.execute("select * from title_variant where idea_id = %s and status = 'approved' order by created_at desc limit 1",
                     (idea["id"],)).fetchone()
    th = conn.execute("select * from thumbnail_variant where idea_id = %s and status = 'approved' order by created_at desc"
                      " limit 1", (idea["id"],)).fetchone()
    ch = conn.execute("select channel_id from idea where id = %s", (idea["id"],)).fetchone()["channel_id"]
    if t is not None:
        for o in conn.execute("select t.*, i.channel_id, i.production_id from title_variant t join idea i on i.id = t.idea_id"
                              " where t.idea_id <> %s and t.status = 'approved'", (idea["id"],)):
            for f in P.title_distinctness(t["text"], o["text"]):
                add("near_identical_packaging", "same_channel" if o["channel_id"] == ch else "other_channel",
                    "critical" if f["severity"] == "critical" else "major",
                    {"title": t["text"], "other_title": o["text"], "check": f["check"], "detail": f["detail"]},
                    o["production_id"])
    if th is not None:
        for o in conn.execute("select t.*, i.channel_id, i.production_id from thumbnail_variant t join idea i on i.id = t.idea_id"
                              " where t.idea_id <> %s and t.status in ('draft', 'approved')", (idea["id"],)):
            dist = bin(th["checks"]["dhash"] ^ o["checks"]["dhash"]).count("1")
            if th["sha256"] == o["sha256"] or dist <= 4:
                add("reused_thumbnail", "same_channel" if o["channel_id"] == ch else "other_channel",
                    "critical" if th["sha256"] == o["sha256"] else "major",
                    {"thumbnail": th["sha256"][:16], "other": o["sha256"][:16], "structure_distance": dist},
                    o["production_id"], dist)


def for_render(conn, prod_id):
    return conn.execute("select * from similarity_finding where production_id = %s and run_id = (select id from review_run"
                        " where production_id = %s and kind = 'similarity' order by created_at desc limit 1)",
                        (prod_id, prod_id)).fetchall()
