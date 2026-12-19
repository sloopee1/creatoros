"""What a person records during review: comments, review status, video decisions, waivers and accepted warnings.

Every decision passes the central policy engine and is stored as an approval row that points at the allowed
policy decision (the database refuses one that does not), then written to the hash-chained audit log.
"""
from __future__ import annotations

from psycopg.types.json import Jsonb

from .. import audit
from . import common as C
from . import readiness

VIDEO_DECISIONS = {"approve": "approved", "reject": "rejected", "request_changes": "changes_requested", "defer": "deferred"}


def comment(conn, prod_id, body, *, person, severity="note", at_seconds=None, beat_id=None, segment_id=None, store=None,
            ws=None) -> str:
    p = C.production(conn, prod_id)
    C.ask(conn, "review.comment", ("person", person), channel_id=p["channel_id"], subject_id=str(prod_id))
    if store is not None:
        plan = C.plan(conn, store, ws, prod_id) or {}
        if beat_id and beat_id not in {b["id"] for b in plan.get("beats", [])}:
            raise C.ReviewError(f"no beat {beat_id} in this render")
        if segment_id and segment_id not in {s["id"] for s in plan.get("segments", [])}:
            raise C.ReviewError(f"no segment {segment_id} in this render")
        if at_seconds is not None and not 0 <= float(at_seconds) <= float(plan.get("duration", 1e9)):
            raise C.ReviewError("that time is outside the video")
    cid = conn.execute("insert into review_comment (workspace_id, production_id, at_seconds, beat_id, segment_id, severity,"
                       " body, author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, 'person', %s)"
                       " returning id", (prod_id, at_seconds, beat_id, segment_id, severity, body, person)).fetchone()["id"]
    audit.append(conn, actor_kind="person", actor_ref=person, action="review.comment", subject=str(prod_id),
                 detail={"comment": str(cid), "severity": severity, "beat": beat_id or "", "segment": segment_id or ""})
    return str(cid)


def set_status(conn, prod_id, status, *, person, summary=""):
    p = C.production(conn, prod_id)
    C.ask(conn, "review.status", ("person", person), channel_id=p["channel_id"], subject_id=str(prod_id))
    conn.execute("insert into review_status (workspace_id, production_id, status, summary, author_kind, author_ref) values"
                 " (app_workspace(), %s, %s, %s, 'person', %s)", (prod_id, status, summary, person))
    audit.append(conn, actor_kind="person", actor_ref=person, action=f"review.{status}", subject=str(prod_id),
                 detail={"summary": summary[:300]})


def decide_video(conn, store, ws, prod_id, decision, *, person, note="") -> dict:
    """Approve, reject, request changes or defer. Approval works only when readiness says ready_for_approval;
    the policy engine checks that, not this function."""
    if decision not in VIDEO_DECISIONS:
        raise C.ReviewError(f"decision must be one of {', '.join(VIDEO_DECISIONS)}")
    if decision != "approve" and len(note.strip()) < 5:
        raise C.ReviewError("say why")
    p = C.production(conn, prod_id)
    d = C.ask(conn, f"video.{decision}", ("person", person), channel_id=p["channel_id"], subject_id=str(prod_id))
    conn.execute("insert into approval (workspace_id, subject_type, subject_id, decision, note, detail, policy_decision_id,"
                 " author_kind, author_ref) values (app_workspace(), 'video', %s, %s, %s, %s, %s, 'person', %s)",
                 (prod_id, VIDEO_DECISIONS[decision], note, Jsonb({"policy_decision": d.id}), d.id, person))
    audit.append(conn, actor_kind="person", actor_ref=person, action=f"video.{VIDEO_DECISIONS[decision]}",
                 subject=str(prod_id), detail={"note": note[:300]})
    return readiness.record(conn, store, ws, prod_id, actor=("person", person))


def waive_check(conn, prod_id, check_id, *, person, reason):
    """Accept a non-critical failed check for this render, with a reason. Critical failures have no waiver."""
    r = conn.execute("select * from check_result where production_id = %s and check_id = %s order by created_at desc limit 1",
                     (prod_id, check_id)).fetchone()
    if r is None or r["result"] != "fail":
        raise C.ReviewError("that check did not fail on this render")
    if len(reason.strip()) < 10:
        raise C.ReviewError("a waiver needs a reason of at least 10 characters")
    p = C.production(conn, prod_id)
    d = C.ask(conn, "check.waive", ("person", person), channel_id=p["channel_id"], subject_id=str(prod_id),
              severity=r["severity"], check=check_id)
    conn.execute("insert into approval (workspace_id, subject_type, subject_id, decision, note, detail, policy_decision_id,"
                 " author_kind, author_ref) values (app_workspace(), 'check_waiver', %s, 'approved', %s, %s, %s, 'person', %s)",
                 (prod_id, reason, Jsonb({"check": check_id, "check_result": str(r["id"])}), d.id, person))
    audit.append(conn, actor_kind="person", actor_ref=person, action="check.waived", subject=str(prod_id),
                 detail={"check": check_id, "reason": reason[:300]})


def accept_warning(conn, similarity_id, *, person, reason):
    s = conn.execute("select * from similarity_finding where id = %s", (similarity_id,)).fetchone()
    if s is None:
        raise C.ReviewError("no such similarity finding")
    if len(reason.strip()) < 10:
        raise C.ReviewError("say why this is intended (at least 10 characters)")
    p = C.production(conn, s["production_id"])
    d = C.ask(conn, "warning.accept", ("person", person), channel_id=p["channel_id"], subject_id=str(similarity_id),
              severity=s["severity"])
    conn.execute("insert into approval (workspace_id, subject_type, subject_id, decision, note, detail, policy_decision_id,"
                 " author_kind, author_ref) values (app_workspace(), 'similarity_warning', %s, 'approved', %s, %s, %s,"
                 " 'person', %s)", (similarity_id, reason, Jsonb({"kind": s["kind"]}), d.id, person))
    audit.append(conn, actor_kind="person", actor_ref=person, action="similarity.accepted", subject=str(similarity_id),
                 detail={"kind": s["kind"], "reason": reason[:300]})
