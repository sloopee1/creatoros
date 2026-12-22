"""Per-beat treatment planning on top of the Phase 3 treatment registry.

A plan is the script, beat by beat: what the viewer should feel, how the beat is shown (a registered treatment),
what assets it needs and whether their rights allow it, how long it runs, how hard and how costly it is, and an
alternative. Each change makes a new plan version; nothing is overwritten. A plan with a rights or availability
problem cannot be approved, and only an approved plan for an approved idea can become a production.
"""
from __future__ import annotations

import re
import uuid

from psycopg.types.json import Jsonb

from ..production import engine, pipeline as pl
from ..production.registry import TREATMENTS, load_all
from ..production.steps_common import parse_script
from ..production.voice import PROVIDERS as VOICE
from . import ideas as I

# What a person might ask for, and what CreatorOS can make today.
CATALOGUE = {
    "existing footage": ("footage", "source footage under narration"),
    "show dialogue clip": ("bite", "a clip played with its own sound"),
    "licensed stock footage": ("footage", "same treatment; the asset must be registered as licensed"),
    "screen recording": ("footage", "same treatment; the recording is registered as own work"),
    "generated images": ("generated_image", "coded illustration now; paid generation needs a budget"),
    "charts": ("chart", "coded chart from cited figures"),
    "text": ("text_on_screen", "typography under narration"),
    "title card": ("title_card", "typography card"),
    "still-image sequence": ("still_image", "registered stills with slow camera moves"),
    "licensed stock image": ("stock_image", "registered licensed stills"),
    "generated video": (None, "not available: needs a paid video-generation provider and a renderer for it"),
    "motion graphics": ("kinetic_text", "the line's own words in motion; dates on an axis with timeline_graphic"),
    "coded animation": (None, "not available beyond charts and coded illustrations"),
    "character animation": (None, "not available: no character rig or animation renderer yet"),
    "hybrid composition": (None, "not available: no compositor that layers treatments yet"),
}
ALTERNATIVE = {"footage": "still_image", "bite": "text_on_screen", "still_image": "generated_image", "stock_image": "still_image",
               "generated_image": "text_on_screen", "chart": "text_on_screen", "text_on_screen": "title_card",
               "title_card": "text_on_screen"}
COMPLEXITY = {"title_card": "low", "text_on_screen": "low", "footage": "low", "bite": "low", "still_image": "low",
              "stock_image": "low", "chart": "medium", "generated_image": "medium",
              "kinetic_text": "low", "timeline_graphic": "low"}
NEEDS_ASSET = {"footage": "from", "bite": "from", "still_image": "image", "stock_image": "image"}


def _pipeline(conn, name):
    r = conn.execute("select body from pipeline_definition where name = %s order by version desc limit 1", (name,)).fetchone()
    if r is None:
        raise I.PlanningError(f"no saved pipeline {name}")
    return r["body"]


def _default_narration(body):
    return next(n.get("config", {}).get("default_narration", "footage") for n in body["nodes"] if n["step"] == "script.parse")


def build(conn, idea_id, script: str, pipeline: str, *, assets: dict | None = None, actor, wpm: int = 165) -> uuid.UUID:
    """Make the next plan version for an idea from a script in CreatorOS beat syntax."""
    load_all()
    I.get(conn, idea_id)
    body = _pipeline(conn, pipeline)
    allowed = set(body.get("treatments", TREATMENTS))
    paid = {p["node"]: p for p in __import__("creatoros.production.recommend", fromlist=["x"]).paid_dependencies(body)}
    try:
        beats = parse_script(script, _default_narration(body))["beats"]
    except ValueError as e:
        raise I.PlanningError(f"script: {e}") from None
    assets = {k: str(v) for k, v in (assets or {}).items()}
    reg = {str(a["id"]): a for a in conn.execute("select * from asset where id = any(%s::uuid[])", (list(assets.values()),))}
    ver = conn.execute("select coalesce(max(version), 0) + 1 as v from treatment_plan where idea_id = %s", (idea_id,)).fetchone()["v"]
    conn.execute("update treatment_plan set status = 'superseded' where idea_id = %s and status <> 'superseded'", (idea_id,))
    pid = conn.execute("insert into treatment_plan (workspace_id, idea_id, version, pipeline, script, assets, author_kind,"
                       " author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s) returning id",
                       (idea_id, ver, pipeline, script, Jsonb(assets), *actor)).fetchone()["id"]
    for pos, b in enumerate(beats):
        t = b["treatment"]
        tr = TREATMENTS[t]
        problems, need = [], []
        if t not in allowed:
            problems.append(f"the {pipeline} pipeline does not offer '{t}'")
        rights = {"rule": tr.rights}
        key_name = NEEDS_ASSET.get(t)
        if key_name:
            key = b["params"].get(key_name) or (next(iter(assets)) if key_name == "from" and assets else None)
            need.append({"kind": tr.required_assets[0], "key": key})
            aid = assets.get(key) if key else None
            if aid is None:
                problems.append(f"needs a registered asset for '{key or key_name}'")
                rights["status"] = "missing"
            else:
                bad = [w for _, w in engine.rights_problems(reg[aid])]
                rights.update({"asset": reg[aid]["title"], "basis": reg[aid]["rights_basis"],
                               "verification": reg[aid]["verification"], "status": "blocked" if bad else "ok"})
                if bad:
                    problems.append("rights: " + "; ".join(bad))
        elif t == "generated_image":
            need.append({"kind": "generated_visual", "scene": b["params"].get("scene")})
            rights["status"] = "own work (made by a registered step)"
        else:
            rights["status"] = "own work"
        if tr.timing == "narration":
            secs = len(b["text"].split()) / (wpm / 60) + 0.2
        elif tr.timing == "source":
            m = re.fullmatch(r"([\d.]+)-([\d.]+)", b["params"].get("at", ""))
            secs = float(m.group(2)) - float(m.group(1)) if m else 0.0
            if not m:
                problems.append("a dialogue clip needs at=START-END")
        else:
            secs = float(b["params"].get("seconds", tr.defaults.get("seconds", 1.5)))
        cost = {"usd": "0", "basis": "local steps; no provider charge"}
        if t == "generated_image" and "visuals" in paid:
            cost = {"usd_estimate": paid["visuals"]["usd_per_unit_estimate"], "basis": paid["visuals"]["basis"],
                    "blocked": "paid provider refused at the current budget"}
            problems.append("needs paid image generation, refused at the current budget")
        voice = paid.get("voice")
        if voice and tr.timing == "narration":
            cost["voice_usd_estimate"] = voice["usd_per_unit_estimate"]
        conn.execute(
            "insert into treatment_plan_beat (workspace_id, plan_id, beat_id, position, script_text, viewer_effect, treatment,"
            " alternative, required_assets, rights, timing_s, complexity, cost, problems, author_kind, author_ref) values"
            " (app_workspace(), %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (pid, b["id"], pos, b["text"], b["params"].get("effect", ""), t, ALTERNATIVE.get(t), Jsonb(need), Jsonb(rights),
             round(secs, 2), COMPLEXITY.get(t, "medium"), Jsonb(cost), Jsonb(problems), *actor))
    I._event(conn, idea_id, "plan", None, {"plan": str(pid), "version": ver, "pipeline": pipeline, "beats": len(beats)}, actor)
    return pid


def plan(conn, plan_id) -> dict:
    p = conn.execute("select * from treatment_plan where id = %s", (plan_id,)).fetchone()
    if p is None:
        raise I.PlanningError("no such plan")
    beats = conn.execute("select * from treatment_plan_beat where plan_id = %s order by position", (plan_id,)).fetchall()
    return {"id": str(p["id"]), "idea": str(p["idea_id"]), "version": p["version"], "pipeline": p["pipeline"], "status": p["status"],
            "beats": [{k: (str(v) if isinstance(v, uuid.UUID) else v) for k, v in dict(b).items()
                       if k not in ("workspace_id", "plan_id", "author_kind", "author_ref", "is_sample")} for b in beats],
            "total_seconds": round(sum(float(b["timing_s"]) for b in beats), 1),
            "problems": [f"{b['beat_id']}: {x}" for b in beats for x in b["problems"]]}


def change_treatment(conn, plan_id, beat_id, treatment, *, actor, params: dict | None = None) -> uuid.UUID:
    """Rewrite one beat's treatment in the script and rebuild as the next plan version."""
    p = conn.execute("select * from treatment_plan where id = %s", (plan_id,)).fetchone()
    if treatment not in TREATMENTS:
        raise I.PlanningError(f"'{treatment}' is not a registered treatment")
    beats = parse_script(p["script"], _default_narration(_pipeline(conn, p["pipeline"])))["beats"]
    b = next((x for x in beats if x["id"] == beat_id), None)
    if b is None:
        raise I.PlanningError(f"no beat {beat_id}")
    lines = p["script"].splitlines()
    old = lines[b["line"] - 1]
    kind = old.strip()[0]
    keep = {k: v for k, v in (params if params is not None else b["params"]).items() if k not in ("data",)}
    if b["sources"]:
        keep["src"] = ",".join(b["sources"])
    opts = " ".join([treatment] + [f'{k}="{v}"' if " " in str(v) else f"{k}={v}" for k, v in keep.items()])
    lines[b["line"] - 1] = f"{kind}[{opts}]: {b['text']}"
    return build(conn, p["idea_id"], "\n".join(lines) + "\n", p["pipeline"], assets=p["assets"], actor=actor)


def approve(conn, plan_id, *, person, note=""):
    p = plan(conn, plan_id)
    if p["status"] != "draft":
        raise I.PlanningError(f"only the current draft can be approved (this plan is {p['status']})")
    if p["problems"]:
        raise I.PlanningError("cannot approve a plan with problems: " + "; ".join(p["problems"][:5]))
    conn.execute("update treatment_plan set status = 'approved' where id = %s", (plan_id,))
    conn.execute("update treatment_plan_beat set approval = 'approved' where plan_id = %s", (plan_id,))
    I.approve(conn, "treatment_plan", plan_id, person=person, note=note, detail={"version": p["version"], "pipeline": p["pipeline"]})


def produce(conn, store, ws, plan_id, *, person) -> uuid.UUID:
    """Hand an approved plan to the Phase 3 engine. Needs an approved idea and its approved pipeline choice."""
    from . import capacity
    p = conn.execute("select * from treatment_plan where id = %s", (plan_id,)).fetchone()
    idea = I.get(conn, p["idea_id"])
    if p["status"] != "approved":
        raise I.PlanningError("the treatment plan is not approved")
    if idea["status"] not in ("approved", "planned"):
        raise I.PlanningError("the idea is not approved")
    choice = capacity.chosen_pipeline(conn, idea["id"])
    if choice is None or choice.split(" v")[0] != p["pipeline"]:
        raise I.PlanningError("the approved pipeline choice does not match this plan's pipeline")
    kw = {}
    body = _pipeline(conn, p["pipeline"])
    if "research" in body["inputs"]:
        ev = conn.execute("select id, statement, source, source_ref from evidence where idea_id = %s and verification = 'verified'",
                          (idea["id"],)).fetchall()
        kw["research"] = {"topic": idea["working_title"],
                          "sources": [{"id": f"e{k + 1}", "title": e["source"] or e["statement"][:80], "url": e["source_ref"]}
                                      for k, e in enumerate(ev)], "claims": []}
    prod = engine.start(conn, store, ws, pipeline=p["pipeline"], title=idea["working_title"], script=p["script"],
                        assets={k: uuid.UUID(v) for k, v in p["assets"].items()}, channel_id=idea["channel_id"],
                        actor=("person", person), **kw)
    conn.execute("update idea set production_id = %s where id = %s", (prod, idea["id"]))
    if idea["status"] == "approved":
        I.set_status(conn, idea["id"], "planned", actor=("person", person), note="plan handed to production")
    I.set_status(conn, idea["id"], "in_production", actor=("person", person), note=f"production {prod}")
    return prod


__all__ = ["CATALOGUE", "pl"]
