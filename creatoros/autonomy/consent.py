"""Batch consent for supervised operations (not for publishing: that consent is Phase 6's, per package).

A batch consent is given by the owner, for one channel, for named actions, for named pipeline versions, for named
subjects (each recorded with its fingerprint as it was when the consent was given), up to a number of uses, until a
time. It can be withdrawn and never widened. The policy engine checks it centrally for every consequential step a
supervised run takes ("batch.consent" rule); a subject whose fingerprint has changed since (a new script, title,
voice, parameters, pipeline or parent) is no longer covered. It never unlocks publishing: publishing actions are
judged by the publishing rule, which ignores batch consent.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json

from psycopg.types.json import Jsonb

from .. import audit, policy
from ..variants import common as VC

# Actions a batch consent may cover. Publishing is deliberately not among them.
ACTIONS = ("autonomy.run.start", "production.start")


class ConsentError(ValueError):
    pass


def _hash(d) -> str:
    return hashlib.sha256(json.dumps(d, sort_keys=True, default=str).encode()).hexdigest()


def give(conn, *, person, channel_id, actions, variant_ids, statement, hours=24, max_uses=None) -> str:
    actions = sorted(set(actions))
    bad = [a for a in actions if a not in ACTIONS]
    if bad:
        raise ConsentError(f"a batch consent can cover only {', '.join(ACTIONS)}; not {', '.join(bad)}"
                           + (" (publishing has its own per-video consent)" if any(a.startswith("publish") for a in bad) else ""))
    if not variant_ids:
        raise ConsentError("name the variants this consent covers")
    if not 1 <= hours <= 24 * 14:
        raise ConsentError("a batch consent lasts between 1 hour and 14 days")
    subjects, pipes = {}, set()
    for vid in variant_ids:
        v = VC.get(conn, vid)
        if str(v["channel_id"]) != str(channel_id):
            raise ConsentError(f"variant {vid} belongs to another channel")
        if v["status"] in ("approved", "rejected", "cancelled"):
            raise ConsentError(f"variant {vid} is {v['status']}")
        subjects[str(v["id"])] = VC.fingerprint(v)
        p = conn.execute("select name, version from pipeline_definition where id = %s", (v["pipeline_id"],)).fetchone()
        pipes.add(f"{p['name']}@{p['version']}")
    max_uses = max_uses or len(subjects) * len(actions)
    scope = {"channel": str(channel_id), "actions": actions, "pipelines": sorted(pipes), "subjects": subjects,
             "max_uses": max_uses, "hours": hours}
    d = policy.enforce(conn, action="batch.consent", actor_kind="person", actor_ref=person,
                       context={"channel_id": channel_id, "subject_id": _hash(scope)[:32], "scope": scope})
    cid = conn.execute(
        "insert into batch_consent (workspace_id, channel_id, actions, pipelines, subjects, max_uses, statement, scope_hash,"
        " expires_at, policy_decision_id, author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s,"
        " clock_timestamp() + make_interval(hours => %s), %s, 'person', %s) returning id",
        (channel_id, actions, sorted(pipes), Jsonb(subjects), max_uses, statement, _hash(scope), hours, d.id, person)
    ).fetchone()["id"]
    audit.append(conn, actor_kind="person", actor_ref=person, action="batch_consent.given", subject=str(cid),
                 detail={**scope, "statement": statement[:200]})
    return str(cid)


def revoke(conn, consent_id, *, person, reason):
    if len(reason.strip()) < 3:
        raise ConsentError("give a reason")
    c = conn.execute("select * from batch_consent where id = %s", (consent_id,)).fetchone()
    if c is None:
        raise ConsentError("no such consent")
    policy.enforce(conn, action="batch.consent.revoke", actor_kind="person", actor_ref=person,
                   context={"channel_id": c["channel_id"], "subject_id": str(consent_id)})
    if c["revoked_at"] is not None:
        return
    conn.execute("update batch_consent set revoked_at = clock_timestamp(), revoked_by = %s, revoke_reason = %s where id = %s",
                 (person, reason, consent_id))
    audit.append(conn, actor_kind="person", actor_ref=person, action="batch_consent.withdrawn", subject=str(consent_id),
                 detail={"reason": reason[:300]})


def problems(conn, action, ctx) -> list[str]:
    """Why the batch consent named in `ctx` does not cover this step (empty: it does). Called by the policy engine."""
    cid = ctx.get("consent_id")
    if not cid:
        return ["no batch consent covers this supervised run"]
    try:
        c = conn.execute("select * from batch_consent where id = %s", (str(cid),)).fetchone()
    except Exception:  # noqa: BLE001 - a malformed id is simply not a consent
        c = None
    if c is None:
        return ["the batch consent does not exist in this workspace"]
    out = []
    now = dt.datetime.now(dt.timezone.utc)
    if c["revoked_at"] is not None:
        out.append("the batch consent was withdrawn")
    if c["expires_at"] <= now:
        out.append("the batch consent has expired")
    if str(c["channel_id"]) != str(ctx.get("channel_id")):
        out.append("the batch consent is for another channel")
    if action not in c["actions"]:
        out.append(f"the batch consent does not cover {action}")
    role = conn.execute("select role from membership where user_id = %s and revoked_at is null", (c["author_ref"],)).fetchone()
    if role is None or role["role"] != "owner":
        out.append("the person who gave the consent is no longer the owner")
    subjects = [ctx["variant_id"]] if ctx.get("variant_id") else list(ctx.get("variant_ids") or [])
    if not subjects:
        out.append("the step names no subject the consent could cover")
    for sid in subjects:
        sid = str(sid)
        if sid not in c["subjects"]:
            out.append(f"variant {sid} is not covered by the batch consent")
            continue
        try:
            v = VC.get(conn, sid)
        except VC.VariantError:
            out.append(f"variant {sid} no longer exists")
            continue
        if VC.fingerprint(v) != c["subjects"][sid]:
            out.append(f"variant {sid} changed after consent was given (script, title, voice, parameters, pipeline or parent)")
        p = conn.execute("select name, version from pipeline_definition where id = %s", (v["pipeline_id"],)).fetchone()
        if f"{p['name']}@{p['version']}" not in c["pipelines"]:
            out.append(f"the pipeline {p['name']}@{p['version']} is not covered by the batch consent")
        used = conn.execute("select count(*) as n from batch_consent_use where consent_id = %s and not (action = %s and"
                            " subject_id = %s)", (c["id"], action, sid)).fetchone()["n"]
        if used >= c["max_uses"]:
            out.append(f"the batch consent's {c['max_uses']} uses are spent")
    return out


def record_use(conn, consent_id, action, subject_id, *, run_id, decision_id):
    v = VC.get(conn, subject_id)
    conn.execute("insert into batch_consent_use (workspace_id, consent_id, action, subject_id, subject_fingerprint, run_id,"
                 " policy_decision_id, author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, 'step',"
                 " 'autonomy') on conflict (consent_id, action, subject_id) do nothing",
                 (consent_id, action, subject_id, VC.fingerprint(v), run_id, decision_id))


def state(conn, consent_id) -> dict:
    c = conn.execute("select * from batch_consent where id = %s", (consent_id,)).fetchone()
    if c is None:
        return {}
    uses = conn.execute("select * from batch_consent_use where consent_id = %s order by created_at", (consent_id,)).fetchall()
    now = dt.datetime.now(dt.timezone.utc)
    live = c["revoked_at"] is None and c["expires_at"] > now
    return {"consent": dict(c), "uses": [dict(u) for u in uses], "live": live,
            "state": "withdrawn" if c["revoked_at"] else ("expired" if c["expires_at"] <= now else "live")}
