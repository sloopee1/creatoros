"""The approval inbox: everything waiting on a person, each with what, why, evidence, the video, status and actions.

The inbox is computed from the records, never stored separately, so it cannot drift from them.
"""
from __future__ import annotations

from . import common as C
from . import disclosure, readiness, repairs, rights

ACTIONS = ["approve", "reject", "request_changes", "defer"]


def items(conn, store, ws, *, channels=None, one=False) -> list[dict]:
    """channels: only these. one: a single channel's page, so nothing that belongs to the whole workspace is added."""
    repairs.sync(conn)
    out = []
    latest = conn.execute("select distinct on (coalesce(parent_root, id)) * from (select p.*, (with recursive up as (select id,"
                          " parent_id from production where id = p.id union all select q.id, q.parent_id from production q join"
                          " up on q.id = up.parent_id) select id from up where parent_id is null) as parent_root from production p"
                          " where status = 'done') x order by coalesce(parent_root, id), created_at desc").fetchall()
    for p in latest:
        if channels is not None and p["channel_id"] not in channels:
            continue
        r = readiness.compute(conn, p["id"], store, ws)
        vid = {"production": str(p["id"]), "title": p["title"], "channel": str(p["channel_id"] or "")}
        if r["state"] == "ready_for_approval":
            out.append({"type": "video", "subject": str(p["id"]), "what": f"Approve '{p['title']}'",
                        "why": "every mandatory check passed and the review is complete; only a person approves",
                        "evidence": {"readiness": r}, "video": vid, "status": r["state"], "actions": ACTIONS})
        for d in disclosure.latest(conn, p["id"]):
            if d["decision"] is None and d["assessment"] in ("required", "uncertain"):
                out.append({"type": "disclosure", "subject": str(d["id"]),
                            "what": f"Disclosure: {d['category'].replace('_', ' ')}",
                            "why": f"assessed as {d['assessment']}; {d['basis']}", "evidence": d["evidence"], "video": vid,
                            "status": "decision needed", "actions": ["disclose"] + (["do_not_disclose"]
                                                                                     if d["assessment"] != "required" else [])})
        for pr in rights.compliance(conn, store, ws, p["id"])["problems"]:
            if pr["exceptionable"] and not pr.get("exception"):
                out.append({"type": "rights_exception", "subject": pr["asset"], "what": f"Rights: {pr['title']}",
                            "why": pr["why"], "evidence": pr, "video": vid, "status": "blocked until decided",
                            "actions": ["grant_exception", "replace_asset"]})
        for f in conn.execute("select f.* from review_finding f where production_id = %s and source = 'model' and not exists"
                              " (select 1 from finding_decision d where d.finding_id = f.id and d.decision <> 'unresolved')",
                              (p["id"],)):
            out.append({"type": "finding", "subject": str(f["id"]), "what": f"Confirm a model finding ({f['category']})",
                        "why": "model findings are uncertain until a person checks the frames", "evidence":
                        {"finding": f["finding"], "frames": [str(x) for x in f["frame_ids"]], "at": f["at_seconds"]},
                        "video": vid, "status": "unconfirmed", "actions": ["confirmed", "rejected", "unresolved"]})
        sim = conn.execute("select s.* from similarity_finding s where production_id = %s and severity = 'major' and run_id ="
                           " (select id from review_run where production_id = %s and kind = 'similarity' order by created_at"
                           " desc limit 1) and not exists (select 1 from approval a where a.subject_type = 'similarity_warning'"
                           " and a.subject_id = s.id)", (p["id"], p["id"])).fetchall()
        for s in sim:
            out.append({"type": "similarity_warning", "subject": str(s["id"]), "what": f"Similarity: {s['kind'].replace('_', ' ')}",
                        "why": f"{s['scope'].replace('_', ' ')}; a person decides whether it is intended", "evidence": s["evidence"],
                        "video": vid, "status": "warning", "actions": ["accept", "request_changes"]})
        for c in conn.execute("select * from check_result c where production_id = %s and result = 'fail' and severity <> 'critical'"
                              " and check_id <> 'rights_records'", (p["id"],)):
            if not readiness.waived(conn, p["id"], c["check_id"]):
                out.append({"type": "production_warning", "subject": str(p["id"]), "what": f"Check failed: {c['check_id']}",
                            "why": f"{c['severity']} failure; fix it or waive it with a reason", "evidence": c["evidence"],
                            "video": vid, "status": "warning", "actions": ["waive", "request_changes"],
                            "check": c["check_id"]})
    for r in conn.execute("select r.*, p.channel_id, p.title from repair_request r left join production p on p.id = r.fixed_in where r.status = 'awaiting_review' order by r.created_at").fetchall():
        if channels is not None and r["channel_id"] not in channels:
            continue
        out.append({"type": "repair", "subject": str(r["id"]), "what": f"Repair: {r['problem']}",
                    "why": "the repair render finished; a person checks it before it counts as resolved",
                    "evidence": {"history": [dict(e) for e in repairs.history(conn, r["id"])][-1:], "fixed_in": str(r["fixed_in"])},
                    "video": {"production": str(r["fixed_in"]), "title": r["title"], "channel": str(r["channel_id"] or "")}, "status": r["status"], "actions": ["resolved", "reopened"]})
    for pv in conn.execute("select p.* from prompt_version p where status = 'draft' and exists (select 1 from eval_run r where"
                           " r.prompt_version_id = p.id and r.passed)").fetchall() if not one else []:
        out.append({"type": "prompt_promotion", "subject": str(pv["id"]), "what": f"Promote {pv['role']} v{pv['version']}",
                    "why": "it passed its evaluation set; promotion needs a person", "evidence": {"model": pv["model"]},
                    "video": None, "status": "passed evaluation", "actions": ["promote"]})
    for e in conn.execute("select distinct on (coalesce(channel_id::text, '')) * from risk_event order by"
                          " coalesce(channel_id::text, ''), created_at desc"):
        if e["kind"] == "threshold_reached" and (channels is None or e["channel_id"] in channels):
            out.append({"type": "risk", "subject": str(e["id"]), "what": "Risk limit reached", "why": e["trigger"].get("summary"),
                        "evidence": e["trigger"], "video": None, "status": "restricted: " + ", ".join(e["restricted_actions"]),
                        "actions": ["update incidents", "change limit"]})
    return out


def decide(conn, store, ws, item_type, subject, action, *, person, note="", detail=None) -> dict:
    """One entry point for inbox actions; each goes to the module that owns the decision."""
    from . import decisions, evals, findings
    detail = detail or {}
    if item_type == "video":
        return decisions.decide_video(conn, store, ws, subject, action, person=person, note=note)
    if item_type == "disclosure":
        return {"decision": disclosure.decide(conn, subject, action, person=person, note=note)}
    if item_type == "rights_exception":
        return {"exception": rights.grant_exception(conn, store, ws, detail["production"], subject, detail["code"],
                                                    person=person, detail=detail, note=note)}
    if item_type == "finding":
        findings.decide(conn, subject, action, person=person, note=note)
        return {"ok": True}
    if item_type == "similarity_warning":
        decisions.accept_warning(conn, subject, person=person, reason=note)
        return {"ok": True}
    if item_type == "production_warning":
        decisions.waive_check(conn, subject, detail["check"], person=person, reason=note)
        return {"ok": True}
    if item_type == "repair":
        repairs.update(conn, subject, action, person=person, note=note)
        return {"ok": True}
    if item_type == "prompt_promotion":
        evals.promote(conn, subject, person=person, note=note)
        return {"ok": True}
    raise C.ReviewError(f"unknown inbox item type {item_type!r}")
