"""Ideas, the claims they rest on, typed evidence, history and approvals.

Rules that hold everywhere:
- Every change to an idea is an append-only idea_event with before and after.
- A judgement, a hypothesis or an estimate is never a verified fact (also a database check).
- A number needs a source: a numeric claim from a hypothesis or a judgement is refused; an estimate must say its basis.
- Competitor statistics may back an idea for 29 days at most (they carry the expiry of the stat they came from);
  numbers derived from them are refused. Written competitor observations hold no figures (database check).
- An idea is evidence-backed only when every important claim has at least one verified evidence item.
- Only a person approves. The approval table refuses any other author.
"""
from __future__ import annotations

import re
import uuid

from psycopg.types.json import Jsonb

from .. import audit

STATUSES = ("inbox", "researching", "ready", "shortlisted", "approved", "planned", "in_production", "published",
            "rejected", "archived")
FLOW = {
    "inbox": {"researching", "ready", "rejected", "archived"},
    "researching": {"ready", "inbox", "rejected", "archived"},
    "ready": {"shortlisted", "researching", "rejected", "archived"},
    "shortlisted": {"ready", "rejected", "archived"},            # 'approved' only through approve()
    "approved": {"planned", "shortlisted", "archived"},
    "planned": {"in_production", "approved", "archived"},
    "in_production": {"published", "planned"},
    "published": {"archived"},
    "rejected": {"inbox", "archived"},
    "archived": {"inbox"},
}
EDITABLE = ("working_title", "description", "audience", "topic", "format", "viewer_interest", "needs_show_footage",
            "target_minutes", "rights_notes", "channel_id")
VERIFIABLE = {"observed_fact", "first_party_analytics", "public_info", "research_finding", "competitor_observation"}
NOT_VERIFIABLE = {"ai_hypothesis", "human_judgement", "estimate"}
NUMBER = re.compile(r"\d")


class PlanningError(ValueError):
    pass


def _event(conn, idea_id, kind, before, after, actor, note=""):
    conn.execute("insert into idea_event (workspace_id, idea_id, kind, before, after, note, author_kind, author_ref)"
                 " values (app_workspace(), %s, %s, %s, %s, %s, %s, %s)",
                 (idea_id, kind, Jsonb(before) if before is not None else None, Jsonb(after) if after is not None else None,
                  note, *actor))


def create(conn, *, actor, working_title, **fields) -> uuid.UUID:
    bad = set(fields) - set(EDITABLE)
    if bad:
        raise PlanningError(f"unknown idea fields {sorted(bad)}")
    cols = ["working_title"] + list(fields)
    row = conn.execute(f"insert into idea (workspace_id, {', '.join(cols)}, author_kind, author_ref) values (app_workspace(),"
                       f" {', '.join(['%s'] * len(cols))}, %s, %s) returning *",
                       (working_title, *fields.values(), *actor)).fetchone()
    _event(conn, row["id"], "created", None, _public(row), actor)
    return row["id"]


def _public(row) -> dict:
    """The idea's editable fields as plain JSON values, for history records."""
    from decimal import Decimal
    out = {}
    for k in ("working_title", "status") + EDITABLE:
        v = row.get(k)
        out[k] = str(v) if isinstance(v, uuid.UUID) else float(v) if isinstance(v, Decimal) else v
    return out


def get(conn, idea_id):
    row = conn.execute("select * from idea where id = %s", (idea_id,)).fetchone()
    if row is None:
        raise PlanningError("no such idea")
    return row


def edit(conn, idea_id, *, actor, **fields):
    bad = set(fields) - set(EDITABLE)
    if bad:
        raise PlanningError(f"cannot edit {sorted(bad)}")
    old = get(conn, idea_id)
    if old["status"] in ("published", "archived"):
        raise PlanningError(f"a {old['status']} idea is read-only; reopen it first")
    sets = ", ".join(f"{k} = %s" for k in fields)
    new = conn.execute(f"update idea set {sets}, updated_at = now() where id = %s returning *", (*fields.values(), idea_id)).fetchone()
    _event(conn, idea_id, "edited", {k: _public(old).get(k) for k in fields}, {k: _public(new).get(k) for k in fields}, actor)
    return new


def set_status(conn, idea_id, status, *, actor, note=""):
    old = get(conn, idea_id)
    if status not in STATUSES:
        raise PlanningError(f"unknown status {status}")
    if status == "approved":
        raise PlanningError("ideas are approved only by a person, through approve()")
    if status not in FLOW[old["status"]]:
        raise PlanningError(f"cannot go from {old['status']} to {status}")
    conn.execute("update idea set status = %s, updated_at = now() where id = %s", (status, idea_id))
    _event(conn, idea_id, "status", {"status": old["status"]}, {"status": status}, actor, note)


def add_claim(conn, idea_id, statement, *, actor, important=True) -> uuid.UUID:
    get(conn, idea_id)
    cid = conn.execute("insert into idea_claim (workspace_id, idea_id, statement, important, author_kind, author_ref) values"
                       " (app_workspace(), %s, %s, %s, %s, %s) returning id", (idea_id, statement, important, *actor)).fetchone()["id"]
    _event(conn, idea_id, "claim", None, {"claim": str(cid), "statement": statement, "important": important}, actor)
    return cid


def add_evidence(conn, idea_id, *, actor, type, statement, source="", source_ref="", claim_id=None,
                 verification=None, confidence=None, provenance=None) -> uuid.UUID:
    """Store one evidence item after the rules above. Returns its id or raises PlanningError with the reason."""
    get(conn, idea_id)
    provenance = dict(provenance or {})
    if type in NOT_VERIFIABLE:
        if verification not in (None, "not_verifiable"):
            raise PlanningError(f"{type.replace('_', ' ')} cannot be recorded as {verification}; it is not a verified fact")
        verification = "not_verifiable"
        if NUMBER.search(statement) and type != "estimate":
            raise PlanningError("unsupported numerical claim: a number from a judgement or hypothesis needs a source;"
                                " record it as an estimate with its basis, or as evidence with a source")
        if type == "estimate" and not source:
            raise PlanningError("an estimate must state its basis in 'source'")
        if type in ("human_judgement", "ai_hypothesis") and confidence is None:
            raise PlanningError("a judgement or hypothesis must say how confident it is (low, medium or high)")
    else:
        verification = verification or "unverified"
        if verification == "verified" and not source_ref:
            raise PlanningError("verified evidence needs a source reference (a link, a file or a record id)")
        if NUMBER.search(statement) and not (source or source_ref):
            raise PlanningError("unsupported numerical claim: give the source of the number")
    if claim_id is not None:
        c = conn.execute("select idea_id from idea_claim where id = %s", (claim_id,)).fetchone()
        if c is None or c["idea_id"] != uuid.UUID(str(idea_id)):
            raise PlanningError("that claim belongs to another idea")
    retention, expires = "keep", None
    if type == "first_party_analytics":
        ids = provenance.get("metric_value_ids") or []
        if verification == "verified":
            n = conn.execute("select count(*) as n from metric_value where id = any(%s::uuid[])", (ids,)).fetchone()["n"] if ids else 0
            if not ids or n != len(ids):
                raise PlanningError("first-party analytics evidence must point at the stored YouTube figures it quotes")
    if provenance.get("competitor_stat_id"):
        if provenance.get("derived"):
            raise PlanningError("numbers derived from other channels' YouTube statistics are not stored (YouTube policy;"
                                " the derived-metrics question is still open)")
        s = conn.execute("select expires_at from competitor_stat where id = %s", (provenance["competitor_stat_id"],)).fetchone()
        if s is None:
            raise PlanningError("that competitor figure is no longer held (expired or never fetched)")
        retention, expires = "competitor_stat_29d", s["expires_at"]
    eid = conn.execute(
        "insert into evidence (workspace_id, idea_id, claim_id, type, statement, source, source_ref, verification, confidence,"
        " retention, expires_at, provenance, author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s, %s,"
        " %s, %s, %s, %s, %s) returning id",
        (idea_id, claim_id, type, statement, source, source_ref, verification, confidence, retention, expires,
         Jsonb(provenance), *actor)).fetchone()["id"]
    _event(conn, idea_id, "evidence", None, {"evidence": str(eid), "type": type, "verification": verification,
                                              "claim": str(claim_id) if claim_id else None}, actor)
    return eid


def evidence_status(conn, idea_id) -> dict:
    """Which important claims are supported by verified evidence, and which are not."""
    claims = conn.execute("select id, statement, important from idea_claim where idea_id = %s order by created_at", (idea_id,)).fetchall()
    ev = conn.execute("select id, claim_id, type, verification, statement, source, expires_at from evidence where idea_id = %s",
                      (idea_id,)).fetchall()
    rows, gaps = [], []
    for c in claims:
        mine = [e for e in ev if e["claim_id"] == c["id"]]
        ok = any(e["verification"] == "verified" for e in mine)
        rows.append({"claim": str(c["id"]), "statement": c["statement"], "important": c["important"], "supported": ok,
                     "evidence": [{"id": str(e["id"]), "type": e["type"], "verification": e["verification"]} for e in mine]})
        if c["important"] and not ok:
            gaps.append(c["statement"])
    backed = bool(claims) and not gaps
    return {"evidence_backed": backed, "claims": rows, "unsupported_important_claims": gaps,
            "evidence_items": len(ev), "why": ("every important claim has verified evidence" if backed else
                                               "no claims stated yet" if not claims else
                                               f"{len(gaps)} important claim(s) lack verified evidence")}


def approve(conn, subject_type, subject_id, *, person: str, decision="approved", note="", detail=None, ai_recommended=False):
    """Record a person's decision. The database refuses any author that is not a person."""
    conn.execute("insert into approval (workspace_id, subject_type, subject_id, decision, note, detail, author_kind, author_ref)"
                 " values (app_workspace(), %s, %s, %s, %s, %s, 'person', %s)",
                 (subject_type, subject_id, decision, note, Jsonb({**(detail or {}), "ai_recommended": ai_recommended}), person))
    audit.append(conn, actor_kind="person", actor_ref=person, action=f"planning.{subject_type}.{decision}",
                 subject=str(subject_id), detail={"note": note[:300]})
    if subject_type == "idea":
        old = get(conn, subject_id)
        if decision == "approved":
            if old["status"] not in ("ready", "shortlisted"):
                raise PlanningError(f"only a ready or shortlisted idea can be approved (this one is {old['status']})")
            ev = evidence_status(conn, subject_id)
            conn.execute("update idea set status = 'approved', updated_at = now() where id = %s", (subject_id,))
            _event(conn, subject_id, "approval", {"status": old["status"]}, {"status": "approved",
                                                                              "evidence_backed": ev["evidence_backed"]},
                   ("person", person), note)
        elif decision == "rejected":
            conn.execute("update idea set status = 'rejected', updated_at = now() where id = %s", (subject_id,))
            _event(conn, subject_id, "approval", {"status": old["status"]}, {"status": "rejected"}, ("person", person), note)


def latest_approval(conn, subject_type, subject_id):
    return conn.execute("select * from approval where subject_type = %s and subject_id = %s order by created_at desc limit 1",
                        (subject_type, subject_id)).fetchone()


def history(conn, idea_id) -> list[dict]:
    return [dict(r) for r in conn.execute("select kind, before, after, note, author_kind, author_ref, created_at from idea_event"
                                          " where idea_id = %s order by created_at", (idea_id,))]
