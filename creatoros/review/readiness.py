"""The readiness engine: one deterministic function that says where a render stands and why.

States, strongest first: blocked, rejected, changes_required, not_reviewed, in_review, approved,
ready_for_approval. A mandatory check that never ran blocks, the same as one that failed. Model findings can
add work (a person must confirm or reject them) but can never clear a failed measurement.
"""
from __future__ import annotations

from psycopg.types.json import Jsonb

from .. import audit
from . import common as C
from .findings import MANDATORY

MANDATORY_CHECKS = ("output_valid", "duration", "black_frames", "frozen_frames", "audio_silence", "audio_clipping",
                    "loudness", "captions", "repeated_shots", "timeline_references", "rights_records", "asset_provenance")
CAPTIONS_RULE = "CreatorOS rule: every narrated video carries captions"


def _approvals(conn, subject_type, subject_id):
    return conn.execute("select * from approval where subject_type = %s and subject_id = %s order by created_at",
                        (subject_type, subject_id)).fetchall()


def waived(conn, prod_id, check_id) -> bool:
    return any(a["decision"] == "approved" and a["detail"].get("check") == check_id
               for a in _approvals(conn, "check_waiver", prod_id))


def compute(conn, prod_id, store=None, ws=None) -> dict:
    p = C.production(conn, prod_id)
    block, changes, review, notes = [], [], [], []
    inputs = {}
    if p["status"] != "done":
        block.append(f"the render is {p['status']}, not finished")
    if conn.execute("select stop_engaged(%s::uuid) as s", (p["channel_id"],)).fetchone()["s"]:
        block.append("the stop switch is on")

    # 1. measured checks
    checks = {}
    for r in conn.execute("select * from check_result where production_id = %s order by created_at", (prod_id,)):
        checks[r["check_id"]] = r
    inputs["checks"] = {k: f"{v['result']}/{v['severity']}" for k, v in checks.items()}
    for cid in MANDATORY_CHECKS:
        if cid not in checks:
            block.append(f"mandatory check '{cid}' has not run")
    for cid, r in checks.items():
        if cid == "rights_records":
            continue                     # judged below by the rights module, which knows about documented exceptions
        if r["result"] == "fail":
            if r["severity"] == "critical":
                block.append(f"{cid} failed (critical): {r['repair'] or 'see evidence'}")
            elif not waived(conn, prod_id, cid):
                changes.append(f"{cid} failed ({r['severity']}); fix it or record a waiver")
    cap = checks.get("captions")
    if cap is not None:
        ev = cap["evidence"]
        if ev.get("narrated_lines", 0) > 0 and (ev.get("subtitle_streams", 0) == 0 or ev.get("cues", 0) < ev["narrated_lines"]):
            block.append(f"captions missing or short ({ev.get('cues', 0)} cues for {ev['narrated_lines']} narrated lines);"
                         f" {CAPTIONS_RULE}")

    # 2. analysis: every mandatory category must have run
    run = conn.execute("select * from review_run where production_id = %s and kind = 'analysis' order by created_at desc limit 1",
                       (prod_id,)).fetchone()
    if run is None:
        block.append("the targeted review has not run")
    else:
        inputs["analysis_run"] = str(run["id"])
        for c in MANDATORY:
            st = run["categories"].get(c, "not_run: missing")
            if st.startswith("not_run"):
                block.append(f"review category {c} did not run ({st[8:].strip()})")

    # 3. findings and their decisions
    rows = conn.execute("select f.*, (select decision from finding_decision d where d.finding_id = f.id order by created_at desc"
                        " limit 1) as decision from review_finding f where production_id = %s and (run_id is null or run_id in"
                        " (select id from review_run where production_id = %s and kind = 'analysis' order by created_at desc"
                        " limit 1) or source <> 'deterministic')", (prod_id, prod_id)).fetchall()
    for f in rows:
        if f["decision"] == "rejected":
            continue
        where = f["beat_id"] or f["segment_id"] or (f"{float(f['at_seconds']):.1f} s" if f["at_seconds"] is not None else "")
        label = f"{f['category']} at {where}: {f['finding']}" if where else f"{f['category']}: {f['finding']}"
        if f["source"] == "deterministic":
            if "check_result" in f["evidence"]:
                continue                   # a finding made from a check follows that check (section 1), waiver included
            if f["severity"] == "critical":
                block.append(label)
            elif f["severity"] == "major" and f["decision"] != "confirmed_accepted":
                changes.append(label)
        elif f["decision"] == "confirmed":
            (block if f["severity"] == "critical" else changes if f["severity"] == "major" else notes).append(label)
        elif f["decision"] in (None, "unresolved") and f["severity"] in ("critical", "major"):
            review.append(f"unconfirmed model finding — {label}")

    # 4. similarity
    sim = conn.execute("select id from review_run where production_id = %s and kind = 'similarity' order by created_at desc"
                       " limit 1", (prod_id,)).fetchone()
    if sim is None:
        block.append("the similarity check has not run")
    else:
        for s in conn.execute("select * from similarity_finding where run_id = %s", (sim["id"],)):
            accepted = any(a["decision"] == "approved" for a in _approvals(conn, "similarity_warning", s["id"]))
            msg = f"{s['kind'].replace('_', ' ')} ({s['scope'].replace('_', ' ')}): {s['evidence']}"
            if s["severity"] == "critical":
                block.append(msg)
            elif not accepted and s["severity"] == "major":
                changes.append(msg + "; review it or accept it with a reason")

    # 5. rights (database records only, so the policy engine sees exactly the same answer)
    from . import rights
    comp = rights.compliance(conn, store, ws, prod_id)
    for pr in comp["blocking"]:
        block.append(f"rights: {pr['title']}: {pr['why']}")
    for pr in comp["problems"]:
        if pr["severity"] == "major" and not pr.get("exception"):
            changes.append(f"rights: {pr['title']}: {pr['why']}")

    # 6. disclosure
    from . import disclosure
    dis = disclosure.latest(conn, prod_id)
    if not dis:
        block.append("disclosure has not been assessed")
    for d in dis:
        if d["decision"] is None and d["assessment"] in ("required", "uncertain"):
            review.append(f"disclosure decision needed: {d['category'].replace('_', ' ')} ({d['assessment']})")

    # 7. packaging (Phase 4); a derivative or language variant has its own title, approved on its own (Phase 9)
    variant = conn.execute("select * from variant where child_production_id = %s", (prod_id,)).fetchone()
    idea = C.idea_for(conn, prod_id) if variant is None else None
    if variant is not None:
        _variant_section(conn, variant, block, changes, review, inputs)
    elif idea is None:
        block.append("not linked to an idea, so there is no approved title and thumbnail")
    else:
        t = conn.execute("select id from title_variant where idea_id = %s and status = 'approved' limit 1", (idea["id"],)).fetchone()
        th = conn.execute("select id from thumbnail_variant where idea_id = %s and status = 'approved' limit 1",
                          (idea["id"],)).fetchone()
        if t is None or th is None:
            block.append("no approved " + ("title" if t is None else "thumbnail"))

    # 7b. the independent checker's verdict on this exact file (episodes made for a channel's posting plan)
    from .. import postplan
    sb, sc = postplan.readiness_reasons(conn, prod_id)
    block += sb
    changes += sc

    # 8. repairs
    root = C.video_root(conn, prod_id)
    for r in conn.execute("select * from repair_request where video_id = %s and status not in ('resolved', 'rejected')", (root,)):
        if r["fixed_in"] is not None and str(r["fixed_in"]) != str(prod_id) and r["production_id"] == prod_id:
            changes.append(f"superseded: a repair render ({r['fixed_in']}) exists for '{r['problem']}'")
        elif str(r["fixed_in"] or "") == str(prod_id) and r["status"] == "awaiting_review":
            review.append(f"repair awaiting review: {r['problem']}")
        else:
            changes.append(f"open repair ({r['status']}): {r['problem']}")

    # 9. risk limits
    for e in conn.execute("select distinct on (coalesce(channel_id::text, '')) * from risk_event where channel_id is null or"
                          " channel_id = %s::uuid order by coalesce(channel_id::text, ''), created_at desc", (p["channel_id"],)):
        if e["kind"] == "threshold_reached" and "video.approve" in e["restricted_actions"]:
            block.append(f"risk limit reached: {e['trigger'].get('summary', '')}")

    # 10. people
    st = conn.execute("select * from review_status where production_id = %s order by created_at desc limit 1", (prod_id,)).fetchone()
    decision = (_approvals(conn, "video", prod_id) or [None])[-1]
    inputs.update({"review_status": st["status"] if st else None, "video_decision": decision["decision"] if decision else None})
    if block:
        state = "blocked"
    elif decision is not None and decision["decision"] == "rejected":
        state = "rejected"
    elif changes or (decision is not None and decision["decision"] == "changes_requested"):
        state = "changes_required"
    elif st is None:
        state, review = "not_reviewed", review + ["no person has reviewed this render"]
    elif st["status"] != "complete" or review:
        state = "in_review"
        if st["status"] != "complete":
            review.append("the human review is not complete")
    elif decision is not None and decision["decision"] == "approved":
        state = "approved"
    else:
        state = "ready_for_approval"
    reasons = block + changes + review
    if decision is not None and decision["decision"] == "deferred":
        notes.append("the owner deferred the decision")
    return {"production": str(prod_id), "state": state, "reasons": reasons, "blocked_by": block, "changes": changes,
            "pending": review, "notes": notes, "inputs": inputs}


def _variant_section(conn, v, block, changes, review, inputs):
    """Phase 9: a variant passes its own checks and its own review; its parent's approval counts for nothing."""
    t = conn.execute("select * from approval where subject_type = 'variant_title' and subject_id = %s order by created_at desc"
                     " limit 1", (v["id"],)).fetchone()
    if t is None or t["decision"] != "approved" or t["detail"].get("title") != v["title"]:
        block.append("the variant's own title is not approved")
    run = conn.execute("select run from variant_check where variant_id = %s and production_id = %s order by created_at desc"
                       " limit 1", (v["id"], v["child_production_id"])).fetchone()
    inputs["variant"] = {"id": str(v["id"]), "kind": v["kind"], "parent": str(v["parent_production_id"]),
                         "checks": str(run["run"]) if run else None}
    if run is None:
        block.append(f"the {v['kind']}'s own checks have not run")
    else:
        for c in conn.execute("select * from variant_check where run = %s", (run["run"],)):
            label = f"{v['kind']} check {c['check_id']}" + (f" at {c['beat_id']}" if c["beat_id"] else "") + \
                    (f": {c['finding']}" if c["finding"] else "")
            accepted = conn.execute("select 1 from approval where subject_type = 'variant_check_accept' and subject_id = %s"
                                    " and decision = 'approved' and detail->>'check' = %s and detail->>'run' = %s",
                                    (v["id"], c["check_id"], str(run["run"]))).fetchone()
            if c["result"] == "fail" and c["severity"] == "critical":
                block.append(label)
            elif c["result"] in ("fail", "warn") and c["severity"] == "major" and not accepted:
                changes.append(label + "; fix it or accept it with a reason")
            elif c["result"] == "not_run" and c["check_id"] != "meaning_review" and c["severity"] != "minor" and not accepted:
                changes.append(label)
    if v["kind"] == "localisation":
        from ..variants import localise
        if not localise.language_reviewed(conn, v):
            review.append(f"a fluent person has not reviewed the {v['language']} wording of this exact translation")


def record(conn, store, ws, prod_id, *, actor=("step", "review.readiness")) -> dict:
    r = compute(conn, prod_id, store, ws)
    last = conn.execute("select state, reasons from readiness_record where production_id = %s order by created_at desc limit 1",
                        (prod_id,)).fetchone()
    if last is None or last["state"] != r["state"] or last["reasons"] != r["reasons"]:
        conn.execute("insert into readiness_record (workspace_id, production_id, state, reasons, inputs, author_kind, author_ref)"
                     " values (app_workspace(), %s, %s, %s, %s, %s, %s)",
                     (prod_id, r["state"], Jsonb(r["reasons"]), Jsonb(r["inputs"]), *actor))
        audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action="readiness.changed", subject=str(prod_id),
                     detail={"from": last["state"] if last else "", "to": r["state"], "reasons": len(r["reasons"])})
    return r
