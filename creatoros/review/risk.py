"""Compliance incidents, the strike budget, operating modes and the stop switch.

Platform facts (YouTube help pages, read 19 Dec 2026), recorded so nobody invents strike rules:
- Community Guidelines: usually a warning first; a strike expires 90 days after it is issued; three strikes in
  the same 90 days may terminate the channel. support.google.com/youtube/answer/2802032
- Copyright strikes are a separate system; three active copyright strikes terminate the channel; Content ID
  claims are not strikes. support.google.com/youtube/answer/2814000
Strikes and claims are not in the public API, so platform incidents are entered by a person.
CreatorOS's own limits are internal and configurable; they are labelled as ours, never as YouTube's.
"""
from __future__ import annotations

import datetime as dt

from psycopg.types.json import Jsonb

from .. import audit, notifications, policy
from . import common as C

PLATFORM_KINDS = {"community_guidelines_warning": 0, "community_guidelines_strike": 90, "copyright_strike": 90,
                  "content_id_claim": 0, "age_restriction": 0, "monetisation_limited": 0, "video_removed": 0}
INTERNAL_KINDS = ("rights_failure", "policy_denial", "similarity", "disclosure_missed", "post_publish_defect")
DEFAULT_LIMIT = {"window_days": 90, "max_platform": 1, "max_internal": 3,
                 "restricted_actions": ["production.start", "repair.apply", "video.approve", "publish.execute", "publish.job.queue"],
                 "basis": "internal CreatorOS default: any live platform strike, or three internal incidents in 90 days,"
                          " pauses new work and approvals on that channel until the owner reviews it"}


def record_incident(conn, *, origin, kind, severity, evidence: dict, actor, channel_id=None, production_id=None,
                    occurred_at=None) -> str:
    if origin == "platform" and kind not in PLATFORM_KINDS:
        raise C.ReviewError(f"unknown platform action {kind!r}; known: {', '.join(PLATFORM_KINDS)}")
    if origin == "internal" and kind not in INTERNAL_KINDS:
        raise C.ReviewError(f"unknown internal incident {kind!r}")
    C.ask(conn, "incident.record" if origin == "platform" else "incident.internal", actor, channel_id=channel_id)
    occurred = occurred_at or dt.datetime.now(dt.timezone.utc)
    days = PLATFORM_KINDS.get(kind, 0) if origin == "platform" else 0
    expires = occurred + dt.timedelta(days=days) if days else None
    iid = conn.execute("insert into compliance_incident (workspace_id, origin, kind, severity, channel_id, production_id,"
                       " occurred_at, expires_at, evidence, author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s,"
                       " %s, %s, %s, %s, %s, %s) returning id",
                       (origin, kind, severity, channel_id, production_id, occurred, expires, Jsonb(evidence),
                        *actor)).fetchone()["id"]
    audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action=f"incident.{origin}", subject=str(iid),
                 detail={"kind": kind, "severity": severity, "channel": str(channel_id or "")})
    evaluate(conn, channel_id)
    return str(iid)


def update_incident(conn, incident_id, status, *, person, resolution="", preventive_action=""):
    i = conn.execute("select * from compliance_incident where id = %s", (incident_id,)).fetchone()
    C.ask(conn, "incident.update", ("person", person), channel_id=i["channel_id"], subject_id=str(incident_id))
    if status == "resolved" and len(resolution.strip()) < 5:
        raise C.ReviewError("say how it was resolved")
    conn.execute("insert into incident_update (workspace_id, incident_id, status, resolution, preventive_action, author_kind,"
                 " author_ref) values (app_workspace(), %s, %s, %s, %s, 'person', %s)",
                 (incident_id, status, resolution, preventive_action, person))
    audit.append(conn, actor_kind="person", actor_ref=person, action=f"incident.{status}", subject=str(incident_id),
                 detail={"resolution": resolution[:300], "preventive_action": preventive_action[:300]})
    evaluate(conn, i["channel_id"])


def set_limit(conn, *, person, channel_id=None, window_days, max_platform, max_internal, restricted_actions):
    C.ask(conn, "risk.limit.set", ("person", person), channel_id=channel_id)
    conn.execute("insert into risk_limit (workspace_id, channel_id, window_days, max_platform, max_internal, restricted_actions,"
                 " author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, 'person', %s)",
                 (channel_id, window_days, max_platform, max_internal, list(restricted_actions), person))
    audit.append(conn, actor_kind="person", actor_ref=person, action="risk.limit_set", subject=str(channel_id or "workspace"),
                 detail={"window_days": window_days, "max_platform": max_platform, "max_internal": max_internal,
                         "restricted": list(restricted_actions)})
    evaluate(conn, channel_id)


def limit_for(conn, channel_id) -> dict:
    r = conn.execute("select * from risk_limit where channel_id is not distinct from %s order by created_at desc limit 1",
                     (channel_id,)).fetchone()
    if r is None and channel_id is not None:
        r = conn.execute("select * from risk_limit where channel_id is null order by created_at desc limit 1").fetchone()
    return dict(r) | {"basis": "set by the owner"} if r else dict(DEFAULT_LIMIT)


def live_incidents(conn, channel_id, window_days) -> list[dict]:
    """Incidents counted against the limit: not resolved or expired, not past their platform expiry, inside the window."""
    return conn.execute(
        "select i.* from compliance_incident i left join lateral (select status from incident_update u where u.incident_id"
        " = i.id order by created_at desc limit 1) u on true where i.channel_id is not distinct from %s"
        " and coalesce(u.status, 'open') in ('open', 'appealed') and (i.expires_at is null or i.expires_at > now())"
        " and i.occurred_at > now() - make_interval(days => %s) order by occurred_at", (channel_id, window_days)).fetchall()


def evaluate(conn, channel_id) -> dict:
    lim = limit_for(conn, channel_id)
    live = live_incidents(conn, channel_id, lim["window_days"])
    plat = [i for i in live if i["origin"] == "platform" and i["kind"] in ("community_guidelines_strike", "copyright_strike")]
    internal = [i for i in live if i["origin"] == "internal"]
    reached = len(plat) >= lim["max_platform"] > 0 or len(internal) >= lim["max_internal"] > 0
    cur = conn.execute("select kind from risk_event where channel_id is not distinct from %s order by created_at desc, id desc"
                       " limit 1", (channel_id,)).fetchone()
    now_reached = cur is not None and cur["kind"] == "threshold_reached"
    summary = (f"{len(plat)} live platform strike(s) against a limit of {lim['max_platform']}, {len(internal)} internal"
               f" incident(s) against {lim['max_internal']}, over {lim['window_days']} days ({lim['basis']})")
    if reached and not now_reached:
        conn.execute("insert into risk_event (workspace_id, channel_id, kind, trigger, restricted_actions, author_kind,"
                     " author_ref) values (app_workspace(), %s, 'threshold_reached', %s, %s, 'step', 'review.risk')",
                     (channel_id, Jsonb({"summary": summary, "incidents": [str(i["id"]) for i in plat + internal]}),
                      list(lim["restricted_actions"])))
        audit.append(conn, actor_kind="step", actor_ref="review.risk", action="risk.threshold_reached",
                     subject=str(channel_id or "workspace"), detail={"summary": summary,
                                                                     "restricted": list(lim["restricted_actions"])})
        notifications.emit(conn, kind="risk.threshold", severity="problem", title="A risk limit was reached",
                           body=summary + ". Restricted: " + ", ".join(lim["restricted_actions"]), channel_id=channel_id)
    elif not reached and now_reached:
        conn.execute("insert into risk_event (workspace_id, channel_id, kind, trigger, author_kind, author_ref) values"
                     " (app_workspace(), %s, 'threshold_cleared', %s, 'step', 'review.risk')",
                     (channel_id, Jsonb({"summary": summary})))
        audit.append(conn, actor_kind="step", actor_ref="review.risk", action="risk.threshold_cleared",
                     subject=str(channel_id or "workspace"), detail={"summary": summary})
    return {"reached": reached, "summary": summary, "limit": {k: v for k, v in lim.items() if k != "id"},
            "live": [str(i["id"]) for i in live]}


# -- stop switch -------------------------------------------------------------------------------------------------

def engage_stop(conn, *, person, reason, channel_id=None):
    if len(reason.strip()) < 3:
        raise C.ReviewError("give a reason")
    C.ask(conn, "stop_switch.engage", ("person", person), channel_id=channel_id)
    conn.execute("insert into stop_switch (workspace_id, channel_id, state, reason, author_kind, author_ref) values"
                 " (app_workspace(), %s, 'engaged', %s, 'person', %s)", (channel_id, reason, person))
    audit.append(conn, actor_kind="person", actor_ref=person, action="stop_switch.engaged", subject=str(channel_id or "workspace"),
                 detail={"reason": reason[:300]})
    notifications.emit(conn, kind="stop_switch", severity="problem", title="Stop switch engaged", body=reason,
                       channel_id=channel_id)


def release_stop(conn, *, person, reason, channel_id=None):
    if len(reason.strip()) < 3:
        raise C.ReviewError("give a reason")
    C.ask(conn, "stop_switch.release", ("person", person), channel_id=channel_id)
    conn.execute("insert into stop_switch (workspace_id, channel_id, state, reason, author_kind, author_ref) values"
                 " (app_workspace(), %s, 'released', %s, 'person', %s)", (channel_id, reason, person))
    audit.append(conn, actor_kind="person", actor_ref=person, action="stop_switch.released",
                 subject=str(channel_id or "workspace"), detail={"reason": reason[:300]})


# -- operating modes -----------------------------------------------------------------------------------------------

def set_mode(conn, channel_id, mode, *, person, action_type="*"):
    if mode not in policy.MODES:
        raise C.ReviewError(f"mode must be one of {', '.join(policy.MODES)}")
    old = policy._mode(conn, channel_id, action_type if action_type != "*" else "production.start")
    C.ask(conn, "mode.change", ("person", person), channel_id=channel_id, mode=mode)
    conn.execute("insert into channel_mode (workspace_id, channel_id, action_type, mode, author_kind, author_ref) values"
                 " (app_workspace(), %s, %s, %s, 'person', %s)", (channel_id, action_type, mode, person))
    audit.append(conn, actor_kind="person", actor_ref=person, action="mode.changed", subject=str(channel_id),
                 detail={"from": old, "to": mode, "action_type": action_type})


def authorise(conn, channel_id, action, *, person, max_per_day, max_severity="minor"):
    if action not in policy.CONSEQUENTIAL:
        raise C.ReviewError(f"only {', '.join(sorted(policy.CONSEQUENTIAL))} can be authorised for supervised mode;"
                            " approvals stay with a person")
    C.ask(conn, "mode.authorise", ("person", person), channel_id=channel_id, action_authorised=action)
    conn.execute("insert into mode_authorisation (workspace_id, channel_id, action, max_per_day, max_severity, author_kind,"
                 " author_ref) values (app_workspace(), %s, %s, %s, %s, 'person', %s)",
                 (channel_id, action, max_per_day, max_severity, person))
    audit.append(conn, actor_kind="person", actor_ref=person, action="mode.authorised", subject=str(channel_id),
                 detail={"action": action, "max_per_day": max_per_day, "max_severity": max_severity})
