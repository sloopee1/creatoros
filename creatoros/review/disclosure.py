"""Disclosure assessment and decisions, per video.

Rules relied on (read 19 Dec 2026):
- YouTube requires creators to disclose content that is meaningfully altered or synthetically generated when it
  seems realistic; clearly unrealistic content (such as animation) and minor edits do not need it. Setting:
  "Altered content" in YouTube Studio. https://support.google.com/youtube/answer/14328491
- YouTube's examples include synthetically generating a person's voice to narrate a video, so a realistic
  synthetic narration voice is not decided by code: it is flagged for a person.
- Paid promotion: YouTube Studio's "Includes paid promotion" box. CreatorOS keeps no sponsorship record yet, so
  it never assumes there was none: a person confirms each video.
- Third-party material: credits the licence or Hamdan's fair-dealing rule requires (description and on screen).
Nothing here sets anything on YouTube or publishes.
"""
from __future__ import annotations

from psycopg.types.json import Jsonb

from .. import audit
from . import common as C

AI_RULE = ("YouTube: disclose meaningfully altered or synthetic content that seems realistic; not needed for clearly"
           " unrealistic content or minor edits. support.google.com/youtube/answer/14328491, read 19 Dec 2026")
PAID_RULE = "YouTube Studio 'Includes paid promotion'; CreatorOS has no sponsorship record, so a person confirms"
CREDIT_RULE = "Licence attribution terms, and Hamdan's fair-dealing rule (credit show and creator) of 19 Dec 2026"
# How realistic each provider's output is. Unknown providers are treated as uncertain, never as unrealistic.
VOICE_REALISM = {"placeholder_espeak": "not_realistic", "elevenlabs": "realistic", "elevenlabs_prepaid": "realistic",
                 "openvoice": "realistic"}
VISUAL_REALISM = {"procedural": "not_realistic", "paid_image_api": "realistic"}


def assess(conn, store, ws, prod_id, *, actor=("step", "review.disclosure")) -> dict:
    p = C.production(conn, prod_id)
    C.ask(conn, "disclosure.assess", actor, channel_id=p["channel_id"], subject_id=str(prod_id))
    params = p["params"]
    out = []
    ev, realistic, uncertain = [], [], []
    vp = params.get("voice_provider")
    if vp:
        r = VOICE_REALISM.get(vp, "unknown")
        ev.append({"part": "narration voice", "provider": vp, "realism": r})
        (realistic if r == "realistic" else uncertain if r == "unknown" else []).append("narration voice")
    vis = params.get("visual_provider")
    if vis:
        r = VISUAL_REALISM.get(vis, "unknown")
        ev.append({"part": "generated pictures", "provider": vis, "realism": r})
        (realistic if r == "realistic" else uncertain if r == "unknown" else []).append("generated pictures")
    plan = C.plan(conn, store, ws, prod_id) or {"segments": []}
    footage = [s["id"] for s in plan["segments"] if s["renderer"] == "footage"]
    if footage:
        ev.append({"part": "source footage", "segments": len(footage), "edits": "crops, zooms, cuts (minor edits)"})
    if realistic:
        a, why = "uncertain", (f"realistic synthetic parts ({', '.join(realistic)}): YouTube lists a synthetic voice"
                               " narrating a video as an example; a person decides whether viewers could take it as real")
    elif uncertain:
        a, why = "uncertain", f"the realism of {', '.join(uncertain)} is not known"
    else:
        a, why = "not_required", "every synthetic part is clearly unrealistic (coded pictures, robotic placeholder voice)"
    out.append(("altered_or_synthetic", a, {"parts": ev, "reason": why}, AI_RULE, "YouTube Studio > Altered content"))
    assets = conn.execute("select * from asset where id = any(%s)", (p["asset_ids"],)).fetchall()
    third = [x for x in assets if x["source"] in ("show_footage", "stock_library", "open_licence")
             or x["rights_basis"] in ("cc_by", "commentary_claim")]
    if third:
        out.append(("third_party_content", "required", {"assets": [{"title": x["title"], "basis": x["rights_basis"],
                                                                   "attribution": x["attribution"]} for x in third]},
                    CREDIT_RULE, "Credit in the description and on screen"))
    else:
        out.append(("third_party_content", "not_required", {"assets": [], "reason": "every asset is own work or generated"},
                    CREDIT_RULE, "none"))
    out.append(("paid_promotion", "uncertain", {"reason": "no sponsorship record exists in CreatorOS"}, PAID_RULE,
                "YouTube Studio > Includes paid promotion"))
    rid = conn.execute("insert into review_run (workspace_id, production_id, kind, reviewer, inputs, categories, author_kind,"
                       " author_ref) values (app_workspace(), %s, 'disclosure', 'disclosure v1', %s, %s, %s, %s) returning id",
                       (prod_id, Jsonb({"voice_provider": vp, "visual_provider": vis, "assets": len(assets)}),
                        Jsonb({"rights_disclosure": "run"}), *actor)).fetchone()["id"]
    ids = []
    for cat, a, evidence, basis, setting in out:
        ids.append(str(conn.execute(
            "insert into disclosure_assessment (workspace_id, production_id, run_id, category, assessment, evidence, basis,"
            " platform_setting, author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s, %s, %s)"
            " returning id", (prod_id, rid, cat, a, Jsonb(evidence), basis, setting, *actor)).fetchone()["id"]))
    audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action="disclosure.assessed", subject=str(prod_id),
                 detail={"run": str(rid), "assessments": {c: a for c, a, *_ in out}})
    return {"run": str(rid), "assessments": ids}


def latest(conn, prod_id) -> list[dict]:
    run = conn.execute("select id from review_run where production_id = %s and kind = 'disclosure' order by created_at desc"
                       " limit 1", (prod_id,)).fetchone()
    if run is None:
        return []
    return conn.execute("select a.*, d.decision, d.platform_setting as decided_setting, d.note as decision_note,"
                        " d.author_ref as decided_by, d.created_at as decided_at from disclosure_assessment a left join lateral"
                        " (select * from disclosure_decision x where x.assessment_id = a.id order by created_at desc limit 1) d"
                        " on true where a.run_id = %s order by a.category", (run["id"],)).fetchall()


def decide(conn, assessment_id, decision, *, person, note, platform_setting=None) -> str:
    a = conn.execute("select * from disclosure_assessment where id = %s", (assessment_id,)).fetchone()
    if a is None:
        raise C.ReviewError("no such assessment")
    p = C.production(conn, a["production_id"])
    d = C.ask(conn, "disclosure.decide", ("person", person), channel_id=p["channel_id"], subject_id=str(assessment_id),
              decision=decision, assessment=a["assessment"])
    did = conn.execute("insert into disclosure_decision (workspace_id, assessment_id, decision, platform_setting, note,"
                       " author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, 'person', %s) returning id",
                       (assessment_id, decision, platform_setting or a["platform_setting"], note, person)).fetchone()["id"]
    conn.execute("insert into approval (workspace_id, subject_type, subject_id, decision, note, detail, policy_decision_id,"
                 " author_kind, author_ref) values (app_workspace(), 'disclosure', %s, 'approved', %s, %s, %s, 'person', %s)",
                 (assessment_id, note, Jsonb({"decision": decision, "category": a["category"]}), d.id, person))
    audit.append(conn, actor_kind="person", actor_ref=person, action="disclosure.decided", subject=str(assessment_id),
                 detail={"category": a["category"], "assessment": a["assessment"], "decision": decision})
    return str(did)
