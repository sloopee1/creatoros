"""Human intervention requests: what happened, why a person is needed, the evidence, the decision, and what happens
if nobody acts. Raised by supervised runs (and anything else that must stop for a person); resolved only by people.
"""
from __future__ import annotations

from psycopg.types.json import Jsonb

from .. import audit, notifications, policy

# Kinds whose resolution needs the owner, because they touch money, consent, channels, configuration or publishing.
OWNER_KINDS = {"unusual_cost", "consent_required", "publishing_decision", "channel_change", "new_configuration",
               "approved_content_change", "permission_denied", "stop_switch"}
DEFAULT_OPTIONS = {
    "retry": "run the step again (after you fixed the cause)",
    "accept": "carry on; the problem stays on record and the video's own review still has to pass",
    "skip": "drop this variant from the run; nothing made so far is deleted",
    "cancel_run": "stop the whole run; finished work is kept",
}


class InterventionError(ValueError):
    pass


def raise_(conn, *, kind, what, why, evidence, decision, if_none, options, dedupe, channel_id=None, run_id=None,
           variant_id=None, production_id=None, actor=("step", "autonomy")) -> str:
    bad = [o for o in options if o not in DEFAULT_OPTIONS]
    if bad:
        raise InterventionError(f"unknown options {bad}")
    row = conn.execute(
        "insert into intervention (workspace_id, run_id, variant_id, production_id, channel_id, kind, what_happened, why,"
        " evidence, decision_needed, if_no_action, options, dedupe_key, author_kind, author_ref) values (app_workspace(),"
        " %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) on conflict (workspace_id, dedupe_key) do nothing returning id",
        (run_id, variant_id, production_id, channel_id, kind, what, why, Jsonb(_j(evidence)), decision, if_none, list(options),
         dedupe, *actor)).fetchone()
    if row is None:
        return str(conn.execute("select id from intervention where dedupe_key = %s", (dedupe,)).fetchone()["id"])
    audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action="intervention.raised", subject=str(row["id"]),
                 detail={"kind": kind, "run": str(run_id) if run_id else None, "variant": str(variant_id) if variant_id else None,
                         "what": what[:200]})
    notifications.emit(conn, kind="autonomy", severity="action", title=f"A person is needed: {kind.replace('_', ' ')}",
                       body=f"{what}\nWhy: {why}\nDecision: {decision}\nIf nobody acts: {if_none}", channel_id=channel_id,
                       dedupe_key=f"intervention:{row['id']}")
    return str(row["id"])


def _j(x):
    import json
    return json.loads(json.dumps(x, default=str))


def resolve(conn, intervention_id, option, *, person, note):
    i = conn.execute("select * from intervention where id = %s", (intervention_id,)).fetchone()
    if i is None:
        raise InterventionError("no such intervention")
    if i["status"] != "open":
        raise InterventionError(f"it is already {i['status']}")
    if option not in i["options"]:
        raise InterventionError(f"choose one of: {', '.join(i['options'])}")
    if len(note.strip()) < 5:
        raise InterventionError("say what you decided and why")
    action = "intervention.resolve.owner" if i["kind"] in OWNER_KINDS else "intervention.resolve"
    policy.enforce(conn, action=action, actor_kind="person", actor_ref=person,
                   context={"channel_id": i["channel_id"], "subject_id": str(intervention_id), "option": option})
    conn.execute("update intervention set status = 'resolved', resolution = %s, resolved_by = %s, resolved_at = clock_timestamp()"
                 " where id = %s", (f"{option}: {note}", person, intervention_id))
    audit.append(conn, actor_kind="person", actor_ref=person, action="intervention.resolved", subject=str(intervention_id),
                 detail={"option": option, "note": note[:300], "kind": i["kind"]})


def open_for(conn, *, run_id=None, variant_id=None) -> list[dict]:
    q, a = "select * from intervention where status = 'open'", []
    if run_id:
        q, a = q + " and run_id = %s", a + [run_id]
    if variant_id:
        q, a = q + " and variant_id = %s", a + [variant_id]
    return conn.execute(q + " order by created_at", a).fetchall()


def inbox(conn, channels=None) -> list[dict]:
    rows = conn.execute("select * from intervention where status = 'open' order by created_at").fetchall()
    return [dict(r) for r in rows if channels is None or r["channel_id"] is None or r["channel_id"] in channels]
