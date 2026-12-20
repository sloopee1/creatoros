"""Supervised runs: CreatorOS makes approved derivatives and language variants with fewer manual steps, inside the
limits people set, and stops for a person whenever it should.

A run is a reconciler, like the production engine: `advance()` looks at what is recorded and does the next step
for each variant, and can be called again at any time, by any process, after any crash. Every step has a key that
is unique within the run, so a step that finished is never done again (the database refuses to rewrite it). A step
that reaches outside CreatorOS records that it started before it acts, and on the next pass its outcome is
reconciled from the record its action leaves (here, the notification with its dedupe key) before anything is retried.

Per variant: permissions -> resources -> preflight -> start (production.start, under the batch consent) -> render
(the universal engine, through the task broker and a worker) -> review (Phase 5 analysis, similarity, disclosure)
-> validate (the variant's own checks) -> decide (interventions for anything uncertain or failed) -> approval_request
(an inbox item and a notification). Nothing here approves, publishes, schedules or spends. The central policy
engine decides every consequential step, so the stop switch, operating modes, authorisations, risk limits and batch
consent apply exactly as they do everywhere else.
"""
from __future__ import annotations

import datetime as dt
import os
import time

import psycopg
from psycopg.types.json import Jsonb

from .. import audit, broker, db, notifications, policy
from ..production import engine, local
from ..production import recommend
from ..review import common as RC
from ..review import disclosure, findings, readiness, similarity
from ..variants import common as VC
from ..variants import derivatives as D
from ..variants import localise as L
from . import consent as BC
from . import interventions as I

ACTOR = ("step", "autonomy")
MAX_ATTEMPTS = 3
STEPS_FULL = ("permissions", "resources", "preflight", "start", "render", "review", "validate", "decide", "approval_request")
STEPS_SUBTITLES = ("permissions", "resources", "preflight", "validate", "decide", "approval_request")
DEFAULT_LIMITS = {"max_active_runs": 1, "max_jobs_per_day": 6, "failure_budget_per_day": 3,
                  "max_render_minutes_per_job": 30, "reason": "CreatorOS defaults until the owner sets limits"}
# Review time a person spends per variant. Estimates, labelled so, until measured (Hamdan's split, 19 Dec 2026).
REVIEW_HOURS = {"derivative": 0.1, "localisation": 0.5}
RETRYABLE = (psycopg.OperationalError, TimeoutError, ConnectionError)


class RunError(ValueError):
    pass


# -- limits ----------------------------------------------------------------------------------------------------------

def limits(conn, channel_id) -> dict:
    r = conn.execute("select * from resource_limit where channel_id = %s order by created_at desc limit 1",
                     (channel_id,)).fetchone()
    return dict(r) if r else {**DEFAULT_LIMITS, "id": None}


def set_limits(conn, channel_id, *, person, max_active_runs, max_jobs_per_day, failure_budget_per_day,
               max_render_minutes_per_job, reason) -> str:
    policy.enforce(conn, action="resource.limit.set", actor_kind="person", actor_ref=person,
                   context={"channel_id": channel_id, "subject_id": str(channel_id)})
    rid = conn.execute("insert into resource_limit (workspace_id, channel_id, max_active_runs, max_jobs_per_day,"
                       " failure_budget_per_day, max_render_minutes_per_job, reason, author_kind, author_ref) values"
                       " (app_workspace(), %s, %s, %s, %s, %s, %s, 'person', %s) returning id",
                       (channel_id, max_active_runs, max_jobs_per_day, failure_budget_per_day, max_render_minutes_per_job,
                        reason, person)).fetchone()["id"]
    audit.append(conn, actor_kind="person", actor_ref=person, action="resource_limit.set", subject=str(channel_id),
                 detail={"max_active_runs": max_active_runs, "max_jobs_per_day": max_jobs_per_day,
                         "failure_budget_per_day": failure_budget_per_day,
                         "max_render_minutes_per_job": float(max_render_minutes_per_job), "reason": reason})
    return str(rid)


def workload(conn, v) -> dict:
    """Estimated work for one variant: render from measured runs of its pipeline (or step estimates), review time."""
    pdef = conn.execute("select name from pipeline_definition where id = %s", (v["pipeline_id"],)).fetchone()
    minutes = sum(float(b["parent_t1"]) - float(b["parent_t0"]) for b in v["source_beats"]) / 60
    m = recommend._measured(conn, pdef["name"])
    if v["format"] == "subtitles":
        render_min, basis = 0.0, "no render: a caption file"
    elif m:
        render_min = m["work_seconds_per_video_minute"] * max(minutes, 1 / 60) / 60
        basis = f"measured: {m['work_seconds_per_video_minute']} s of work per video minute over {m['productions']} production(s)"
    else:
        render_min, basis = 5.0 * max(minutes, 0.1), "estimate: 5 minutes of work per video minute; not measured yet"
    return {"render_minutes": round(render_min, 2), "render_basis": basis, "video_minutes": round(minutes, 3),
            "review_hours": REVIEW_HOURS[v["kind"]], "review_basis": "estimate, not measured",
            "cost_micros": 0, "cost_basis": "local workers only; paid steps are refused (cap US$0)"}


def portfolio(conn, channel_id=None) -> dict:
    """Workload of planned and in-progress variants this week, against people's and machines' capacity."""
    from ..planning import capacity
    week = capacity.week_of(dt.date.today())
    s = capacity.settings(conn)
    q = "select * from variant where status in ('planned', 'queued', 'producing', 'validating', 'in_review')"
    rows = conn.execute(q + (" and channel_id = %s" if channel_id else ""), ([channel_id] if channel_id else [])).fetchall()
    loads = [workload(conn, v) for v in rows]
    base = capacity.week_load(conn, week)
    review_need = base["need"]["review_h"] + sum(x["review_hours"] for x in loads)
    uploads = {}
    for v in conn.execute("select channel_id, count(*) as n from variant where format <> 'subtitles' and status in"
                          " ('producing', 'validating', 'in_review', 'approved') and created_at >= %s group by channel_id",
                          (week,)):
        uploads[str(v["channel_id"])] = v["n"]
    for k, n in base["per_channel"].items():
        uploads[k] = uploads.get(k, 0) + n
    return {"week": week.isoformat(), "variants": len(rows), "render_minutes": round(sum(x["render_minutes"] for x in loads), 2),
            "review_hours_needed": round(review_need, 2), "review_hours_available": float(s["review_hours_per_week"]),
            "workers": capacity.workers(conn), "planned_uploads": uploads,
            "upload_target_note": "the target (3 a week per channel unless the owner set another) is for planning; it is"
                                  " not permission to publish"}


# -- runs -----------------------------------------------------------------------------------------------------------

def start(conn, *, channel_id, variant_ids, actor, consent_id=None) -> str:
    """Start a supervised run over planned variants of one channel. A person may start one; the system may start
    one only in supervised or restricted mode, with the action authorised and covered by a batch consent."""
    vs = [VC.get(conn, x) for x in variant_ids]
    if not vs:
        raise RunError("name the variants to work on")
    kinds = {v["kind"] for v in vs}
    if len(kinds) != 1:
        raise RunError("a run works on one kind of variant")
    for v in vs:
        if str(v["channel_id"]) != str(channel_id):
            raise RunError(f"variant {v['id']} belongs to another channel")
        if v["status"] in ("approved", "rejected", "cancelled"):
            raise RunError(f"variant {v['id']} is {v['status']}")
    mode = policy._mode(conn, channel_id, "production.start")
    ctx = {"channel_id": channel_id, "variant_ids": [str(v["id"]) for v in vs], "consent_id": consent_id,
           "autonomy_run_id": "new" if actor[0] == "step" else None, "subject_id": ",".join(sorted(str(v["id"]) for v in vs))}
    policy.enforce(conn, action="autonomy.run.start", actor_kind=actor[0], actor_ref=actor[1], context=ctx)
    rid = conn.execute("insert into autonomy_run (workspace_id, channel_id, kind, mode, consent_id, variant_ids, started_by,"
                       " author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s, %s) returning id",
                       (channel_id, kinds.pop(), mode, consent_id, [v["id"] for v in vs], f"{actor[0]}:{actor[1]}",
                        *actor)).fetchone()["id"]
    if consent_id and actor[0] == "step":
        d = conn.execute("select id from policy_decision where action = 'autonomy.run.start' and outcome = 'allow' order by"
                         " created_at desc limit 1").fetchone()
        for v in vs:
            BC.record_use(conn, consent_id, "autonomy.run.start", v["id"], run_id=rid, decision_id=d["id"])
    audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action="autonomy.run_started", subject=str(rid),
                 detail={"channel": str(channel_id), "variants": [str(v["id"]) for v in vs], "mode": mode,
                         "consent": str(consent_id) if consent_id else None})
    return str(rid)


def get(conn, run_id):
    r = conn.execute("select * from autonomy_run where id = %s", (run_id,)).fetchone()
    if r is None:
        raise RunError("no such run")
    return r


def _set_run(conn, run_id, status, reason=""):
    r = get(conn, run_id)
    if r["status"] == status and r["status_reason"] == reason:
        return
    fin = status in ("completed", "partially_completed", "failed", "cancelled")
    conn.execute("update autonomy_run set status = %s, status_reason = %s, updated_at = clock_timestamp(), finished_at = %s"
                 " where id = %s", (status, reason[:1000], dt.datetime.now(dt.timezone.utc) if fin else None, run_id))
    audit.append(conn, actor_kind=ACTOR[0], actor_ref=ACTOR[1], action="autonomy.run_status", subject=str(run_id),
                 detail={"from": r["status"], "to": status, "reason": reason[:300]})


def steps(conn, run_id) -> list[dict]:
    return conn.execute("select * from autonomy_step where run_id = %s order by seq", (run_id,)).fetchall()


def _step(conn, run_id, key):
    return conn.execute("select * from autonomy_step where run_id = %s and step_key = %s", (run_id, key)).fetchone()


def _begin(conn, run_id, key, action, subject, *, external=False, idem=None, inputs=None) -> dict:
    seq = conn.execute("select coalesce(max(seq), 0) + 1 as n from autonomy_step where run_id = %s", (run_id,)).fetchone()["n"]
    return conn.execute("insert into autonomy_step (workspace_id, run_id, step_key, seq, action, subject_id, status, external,"
                        " idempotency_key, inputs, author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s,"
                        " 'started', %s, %s, %s, %s, %s) on conflict (run_id, step_key) do update set attempts ="
                        " autonomy_step.attempts + 1, status = 'started', error = '' returning *",
                        (run_id, key, seq, action, subject, external, idem, Jsonb(VC._j(inputs or {})), *ACTOR)).fetchone()


def _finish(conn, step_id, status, **fields):
    sets = ", ".join(f"{k} = %s" for k in fields)
    vals = [Jsonb(VC._j(v)) if isinstance(v, (dict, list)) else v for v in fields.values()]
    conn.execute(f"update autonomy_step set status = %s, finished_at = clock_timestamp(){', ' + sets if sets else ''}"
                 " where id = %s", [status, *vals, step_id])


def cancel(conn, run_id, *, person, reason):
    r = get(conn, run_id)
    policy.enforce(conn, action="autonomy.run.cancel", actor_kind="person", actor_ref=person,
                   context={"channel_id": r["channel_id"], "subject_id": str(run_id)})
    if r["status"] in ("completed", "partially_completed", "failed", "cancelled"):
        return
    for vid in r["variant_ids"]:
        v = VC.get(conn, vid)
        if v["status"] not in ("approved", "rejected", "cancelled"):
            if v["child_production_id"]:
                conn.execute("update production set status = 'held', status_reason = 'its supervised run was cancelled'"
                             " where id = %s and status = 'running'", (v["child_production_id"],))
    _set_run(conn, run_id, "cancelled", f"cancelled by a person: {reason}")
    audit.append(conn, actor_kind="person", actor_ref=person, action="autonomy.run_cancelled", subject=str(run_id),
                 detail={"reason": reason[:300]})


def resume(conn, run_id, *, person, note):
    """After the stop switch is released (or limits change), a person lets a stopped or waiting run go on."""
    r = get(conn, run_id)
    policy.enforce(conn, action="autonomy.run.resume", actor_kind="person", actor_ref=person,
                   context={"channel_id": r["channel_id"], "subject_id": str(run_id)})
    if policy._stop_switch_engaged(conn, r["channel_id"]):
        raise RunError("the stop switch is still engaged; the owner releases it first")
    if r["status"] not in ("stopped", "waiting_human"):
        raise RunError(f"the run is {r['status']}")
    for s in steps(conn, run_id):
        if s["status"] == "held":
            _finish(conn, s["id"], "failed_retryable", error="held by the stop switch; to be retried after release")
    _set_run(conn, run_id, "running", f"resumed by a person: {note}")


# -- the reconciler ----------------------------------------------------------------------------------------------------

def _crash_point(name):
    """Tests interrupt a run at a named point to prove it resumes without repeating work (env only, never set in use)."""
    if os.environ.get("CREATOROS_AUTONOMY_CRASH") == name:
        os._exit(137)


def advance(conn, store, ws, run_id, worker_id, *, render_seconds=900) -> dict:
    """Do every step that can be done now. Safe to call again at any time. With a worker id, this process also works
    the render tasks (a single machine); with None it only orchestrates and the workers do the work."""
    with db.tenant(conn, ws):
        r = get(conn, run_id)
    if r["status"] in ("completed", "partially_completed", "failed", "cancelled"):
        return {"status": r["status"]}
    for vid in r["variant_ids"]:
        with db.tenant(conn, ws):
            r = get(conn, run_id)
            if r["status"] == "cancelled":
                return {"status": "cancelled"}
            if policy._stop_switch_engaged(conn, r["channel_id"]):
                return _stopped(conn, ws, r)
            if r["status"] == "stopped":
                return {"status": "stopped", "reason": r["status_reason"]}
        _variant(conn, store, ws, r, vid, worker_id, render_seconds)
    with db.tenant(conn, ws):
        r = get(conn, run_id)
        if r["status"] not in ("cancelled", "stopped") and policy._stop_switch_engaged(conn, r["channel_id"]):
            return _stopped(conn, ws, r)
    return _settle(conn, store, ws, run_id)


def _stopped(conn, ws, r) -> dict:
    reason = conn.execute("select reason from stop_switch where (channel_id is null or channel_id = %s) and state = 'engaged'"
                          " order by created_at desc limit 1", (r["channel_id"],)).fetchone()
    why = reason["reason"] if reason else "the stop switch is on"
    _set_run(conn, r["id"], "stopped", f"stop switch: {why}")
    for s in steps(conn, r["id"]):
        if s["status"] == "started":
            _finish(conn, s["id"], "held", error="stopped by the stop switch while in progress; finished work is kept")
    I.raise_(conn, kind="stop_switch", what="The stop switch was engaged while this run was working.",
             why=f"Nothing restricted may run while it is on. Reason given: {why}",
             evidence={"run": str(r["id"]), "steps": [dict(step_key=s["step_key"], status=s["status"]) for s in steps(conn, r["id"])]},
             decision="Release the stop switch (owner) and resume the run, or cancel it.",
             if_none="The run stays stopped. Finished renders and checks are kept; nothing else happens.",
             options=["retry", "cancel_run"], dedupe=f"run:{r['id']}:stop", channel_id=r["channel_id"], run_id=r["id"])
    return {"status": "stopped", "reason": why}


def _blocked_by_intervention(conn, run_id, vid, step) -> str | None:
    """None if the step may run (again); otherwise why not."""
    i = conn.execute("select * from intervention where run_id = %s and variant_id = %s and dedupe_key like %s order by"
                     " created_at desc limit 1", (run_id, vid, f"run:{run_id}:{vid}:{step['step_key'].split(':')[1]}%")).fetchone()
    if i is None:
        return "waiting for a person (no intervention found)" if step["status"] in ("waiting_human", "failed", "refused") else None
    if i["status"] == "open":
        return f"waiting for a person: {i['kind'].replace('_', ' ')}"
    return None


def _variant(conn, store, ws, run, vid, worker_id, render_seconds):
    with db.tenant(conn, ws):
        v = VC.get(conn, vid)
    if v["status"] in ("approved", "rejected", "cancelled"):
        return
    names = STEPS_SUBTITLES if v["format"] == "subtitles" else STEPS_FULL
    for name in names:
        key = f"{vid}:{name}"
        with db.tenant(conn, ws):
            s = _step(conn, run["id"], key)
            if policy._stop_switch_engaged(conn, run["channel_id"]):
                return
            if s is not None and s["status"] in ("done", "skipped"):
                continue
            if s is not None and s["status"] in ("waiting_human", "failed", "refused", "held"):
                why = _blocked_by_intervention(conn, run["id"], vid, s)
                if why:
                    return
                res = _resolution(conn, run["id"], vid, s)
                if res == "skip":
                    VC.set_status(conn, vid, "cancelled", ACTOR, "skipped by a person in a supervised run")
                    _finish(conn, s["id"], "skipped", error="skipped by a person")
                    return
                if res == "cancel_run":
                    _set_run(conn, run["id"], "cancelled", "cancelled by a person through an intervention")
                    return
                if res == "accept" and name in ("decide", "validate", "preflight", "resources"):
                    _finish(conn, s["id"], "done", outputs={"accepted_by_person": True})
                    continue
                if s["status"] == "failed" and s["attempts"] >= MAX_ATTEMPTS and res != "retry":
                    return
            if s is not None and s["status"] == "failed_retryable" and s["attempts"] >= MAX_ATTEMPTS:
                _finish(conn, s["id"], "failed", error=s["error"] + f" (gave up after {s['attempts']} attempts)")
                _raise(conn, run, v, name, "failed_validation" if not s["external"] else "external_ambiguous",
                       f"Step {name} failed {s['attempts']} times.", s["error"] or "a transient error kept recurring",
                       {"step": key, "error": s["error"]}, ["retry", "skip", "cancel_run"])
                return
        ok = _run_step(conn, store, ws, run, vid, name, key, worker_id, render_seconds)
        if not ok:
            return


def _resolution(conn, run_id, vid, step) -> str | None:
    i = conn.execute("select * from intervention where run_id = %s and variant_id = %s and dedupe_key like %s and status ="
                     " 'resolved' order by resolved_at desc limit 1",
                     (run_id, vid, f"run:{run_id}:{vid}:{step['step_key'].split(':')[1]}%")).fetchone()
    return i["resolution"].split(":")[0] if i else None


def _raise(conn, run, v, step, kind, what, why, evidence, options, decision=None, if_none=None):
    n = conn.execute("select count(*) as n from intervention where run_id = %s and variant_id = %s and dedupe_key like %s",
                     (run["id"], v["id"], f"run:{run['id']}:{v['id']}:{step}%")).fetchone()["n"]
    return I.raise_(conn, kind=kind, what=what, why=why, evidence=evidence,
                    decision=decision or "Decide whether to retry after fixing the cause, accept and carry on, or skip.",
                    if_none=if_none or "This variant waits; the rest of the run carries on and nothing is lost.",
                    options=options, dedupe=f"run:{run['id']}:{v['id']}:{step}:{n + 1}", channel_id=run["channel_id"],
                    run_id=run["id"], variant_id=v["id"], production_id=v["child_production_id"])


def _ctx(run, v):
    return {"autonomy_run_id": str(run["id"]), "consent_id": str(run["consent_id"]) if run["consent_id"] else None,
            "variant_id": str(v["id"])}


def _run_step(conn, store, ws, run, vid, name, key, worker_id, render_seconds) -> bool:
    """Run one step. True when it finished and the next may follow."""
    fn = STEP_FUNCS[name]
    external = name == "approval_request"
    try:
        if name == "render":
            with db.tenant(conn, ws):
                prev = _step(conn, run["id"], key)          # a render under way is continued, not counted as a new try
                s = prev if prev is not None and prev["status"] == "started" else \
                    _begin(conn, run["id"], key, "production.render", vid, inputs={})
            out = fn(conn, store, ws, run, vid, s, worker_id=worker_id, render_seconds=render_seconds)
        elif external:
            with db.tenant(conn, ws):
                prev = _step(conn, run["id"], key)
                if prev is not None and prev["status"] == "started":
                    s = prev                                        # a crash between start and finish: reconcile first
                else:
                    s = _begin(conn, run["id"], key, "notify.approval_request", vid, external=True,
                               idem=f"autonomy:{run['id']}:{vid}:approval")
            _crash_point("approval_request:after_begin")
            with db.tenant(conn, ws):
                out = fn(conn, store, ws, run, vid, s)
        else:
            with db.tenant(conn, ws):
                s = _begin(conn, run["id"], key, ACTIONS[name], vid)
                out = fn(conn, store, ws, run, vid, s)
    except policy.PolicyDenied as e:
        with db.tenant(conn, ws):
            v = VC.get(conn, vid)
            s = _begin(conn, run["id"], key, ACTIONS.get(name, name), vid)
            _finish(conn, s["id"], "refused", error=str(e)[:1000], permissions=[{"decision": e.decision.id or "",
                                                                                  "outcome": e.decision.outcome,
                                                                                  "reasons": list(e.decision.reasons)}])
            if "stop switch" in str(e):
                _finish(conn, s["id"], "held", error=str(e)[:1000])
                return False
            kind = "consent_required" if "batch consent" in str(e) else "permission_denied"
            _raise(conn, run, v, name, kind, f"The policy engine refused step {name}.", str(e),
                   {"rules": list(e.decision.rule_keys), "decision": e.decision.id}, ["retry", "skip", "cancel_run"],
                   decision="Give or renew the batch consent, authorise the action, or change the mode; then retry."
                   if kind == "consent_required" else "Check the channel's mode, authorisations and access; then retry.",
                   if_none="Nothing consequential happens for this variant.")
        return False
    except (VC.VariantError, engine.ProductionError) as e:
        with db.tenant(conn, ws):
            v = VC.get(conn, vid)
            s = _begin(conn, run["id"], key, ACTIONS.get(name, name), vid)
            _finish(conn, s["id"], "failed", error=str(e)[:1000])
            kind = ("missing_rights" if "rights" in str(e) else "unusual_cost" if "paid" in str(e)
                    else "approved_content_change" if "not approved" in str(e) else "failed_validation")
            _raise(conn, run, v, name, kind, f"Step {name} could not go ahead.", str(e), {"step": key},
                   ["retry", "skip", "cancel_run"])
        return False
    except RETRYABLE as e:
        with db.tenant(conn, ws):          # the attempt's own transaction was undone, so count the attempt here
            s = _begin(conn, run["id"], key, ACTIONS.get(name, name), vid)
            _finish(conn, s["id"], "failed_retryable", error=f"{type(e).__name__}: {e}"[:1000])
        return False
    return bool(out)


# -- the steps ----------------------------------------------------------------------------------------------------------

def s_permissions(conn, store, ws, run, vid, s):
    v = VC.get(conn, vid)
    d = policy.decide(conn, action="production.start", actor_kind=ACTOR[0], actor_ref=ACTOR[1],
                      context={**_ctx(run, v), "channel_id": v["channel_id"], "dry_run": True})
    if v["format"] == "subtitles":
        d2 = policy.decide(conn, action="variant.validate", actor_kind=ACTOR[0], actor_ref=ACTOR[1],
                           context={"channel_id": v["channel_id"], "subject_id": str(vid)})
        d = d2 if d2.outcome != policy.ALLOW else d
    perms = [{"action": d.action, "decision": d.id, "outcome": d.outcome, "reasons": list(d.reasons), "rules": list(d.rule_keys)}]
    if d.outcome != policy.ALLOW:
        _finish(conn, s["id"], "refused", permissions=perms, error="; ".join(d.reasons))
        if "stop switch" in " ".join(d.reasons):
            _finish(conn, s["id"], "held", error="; ".join(d.reasons))
            return False
        kind = "consent_required" if "batch consent" in " ".join(d.reasons) else "permission_denied"
        _raise(conn, run, v, "permissions", kind, "This run is not permitted to start the variant's production.",
               "; ".join(d.reasons), {"decision": d.id, "rules": list(d.rule_keys), "mode": run["mode"]},
               ["retry", "skip", "cancel_run"],
               decision="Give a batch consent that covers this variant, or authorise production.start for this channel"
               " in supervised mode, or start the production yourself.",
               if_none="The variant is not produced. Nothing else changes.")
        return False
    _finish(conn, s["id"], "done", permissions=perms, consent={"consent": str(run["consent_id"]) if run["consent_id"] else None,
                                                              "checked": bool(run["consent_id"])})
    return True


def s_resources(conn, store, ws, run, vid, s):
    v = VC.get(conn, vid)
    lim = limits(conn, run["channel_id"])
    w = workload(conn, v)
    pf = portfolio(conn, run["channel_id"])
    problems, kind = [], "capacity"
    active = conn.execute("select count(*) as n from autonomy_run where channel_id = %s and status in ('running',"
                          " 'waiting_human') and id <> %s", (run["channel_id"], run["id"])).fetchone()["n"]
    if active >= lim["max_active_runs"]:
        problems.append(f"{active} other supervised run(s) are active; the limit is {lim['max_active_runs']}")
    jobs = conn.execute("select count(*) as n from autonomy_step s join autonomy_run r on r.id = s.run_id where r.channel_id ="
                        " %s and s.action = 'production.start' and s.status = 'done' and s.finished_at >= date_trunc('day',"
                        " now())", (run["channel_id"],)).fetchone()["n"]
    if v["format"] != "subtitles" and jobs >= lim["max_jobs_per_day"]:
        problems.append(f"{jobs} productions were started today; the limit is {lim['max_jobs_per_day']}")
    fails = conn.execute("select count(*) as n from autonomy_step s join autonomy_run r on r.id = s.run_id where r.channel_id ="
                         " %s and s.status in ('failed', 'refused') and s.created_at >= date_trunc('day', now())",
                         (run["channel_id"],)).fetchone()["n"]
    if fails >= lim["failure_budget_per_day"]:
        problems.append(f"{fails} steps failed today; the failure budget is {lim['failure_budget_per_day']}")
    if v["format"] != "subtitles" and pf["workers"] == 0:
        problems.append("no worker is available; work is never sent to a paid or rented machine without approval")
    if pf["review_hours_needed"] > pf["review_hours_available"] + 1e-9:
        problems.append(f"review time this week would be {pf['review_hours_needed']} h of {pf['review_hours_available']} h")
    from ..planning import capacity
    target = capacity.target(conn, run["channel_id"])
    planned = pf["planned_uploads"].get(str(run["channel_id"]), 0)
    if v["format"] != "subtitles" and v["status"] in ("planned", "queued") and planned >= target:
        problems.append(f"{planned} uploads are already planned this week against a target of {target} (a planning"
                        " target; not permission to publish)")
    if float(w["render_minutes"]) > float(lim["max_render_minutes_per_job"]):
        problems.append(f"estimated render {w['render_minutes']} min is over the {lim['max_render_minutes_per_job']} min limit")
        kind = "unusual_resources"
    pdef = conn.execute("select body from pipeline_definition where id = %s", (v["pipeline_id"],)).fetchone()
    paid = VC.paid_steps(pdef["body"], v["params"]) if v["format"] != "subtitles" else []
    if paid:
        problems.append("paid steps would be needed: " + "; ".join(paid))
        kind = "unusual_cost"
    res = {"workload": w, "limits": {k: (float(x) if hasattr(x, "is_finite") else x) for k, x in lim.items()
                                     if k not in ("workspace_id", "created_at", "author_kind", "author_ref", "is_sample")},
           "portfolio": pf, "active_runs": active, "jobs_today": jobs, "failures_today": fails}
    if problems:
        _finish(conn, s["id"], "waiting_human", resources=res, error="; ".join(problems))
        VC.set_status(conn, vid, "queued", ACTOR, "; ".join(problems))
        _raise(conn, run, v, "resources", kind, "The variant is queued: it would go over a limit.", "; ".join(problems), res,
               ["retry", "accept", "skip", "cancel_run"] if kind == "capacity" else ["retry", "skip", "cancel_run"],
               decision="Wait and retry, raise the limit (owner), or skip this variant.",
               if_none="The variant stays queued. Nothing is sent to a paid service and nothing is spent.")
        return False
    _finish(conn, s["id"], "done", resources=res)
    return True


def s_preflight(conn, store, ws, run, vid, s):
    v = VC.get(conn, vid)
    problems = []
    try:
        VC.parent(conn, store, ws, v["parent_production_id"])
    except VC.VariantError as e:
        problems.append(("approved_content_change", str(e)))
    drift = VC.rights_drift(conn, v)
    if drift:
        problems.append(("missing_rights", "; ".join(drift)))
    val = {}
    if v["kind"] == "localisation":
        if not v["script"] and v["format"] != "subtitles" or not all(b.get("text") for b in v["source_beats"]):
            problems.append(("failed_validation", "the translation is not complete"))
        why = L.voice_problems(conn, v)
        if why:
            problems.append(("missing_rights", "voice: " + "; ".join(why)))
        val = L.check(conn, store, ws, vid, actor=ACTOR)
        crit = [f for f in val["failed"] if f["severity"] == "critical"]
        for f in crit:
            k = "uncertain_fact" if f["check"] in ("numbers", "names_and_terms", "meaning_negation") else "failed_validation"
            problems.append((k, f"{f['check']}: {f['finding']}"))
    else:
        c = conn.execute("select * from derivative_candidate where id = %s", (v["candidate_id"],)).fetchone()
        if c["context_needed"]:
            problems.append(("low_confidence", "the planner found that this run of beats needs context it does not"
                             " contain: " + "; ".join(c["context_notes"])))
    if problems:
        _finish(conn, s["id"], "waiting_human", validation={"problems": problems, "checks": val}, error="; ".join(p[1] for p in problems))
        VC.set_status(conn, vid, "blocked", ACTOR, "; ".join(p[1] for p in problems)[:900])
        _raise(conn, run, v, "preflight", problems[0][0], "The variant cannot be produced as it stands.",
               "; ".join(p[1] for p in problems), {"problems": problems, "checks": val}, ["retry", "accept", "skip", "cancel_run"]
               if problems[0][0] == "low_confidence" else ["retry", "skip", "cancel_run"],
               decision="Fix the cause (translation, rights, voice licence, parent approval) and retry, or skip it.",
               if_none="Nothing is rendered for this variant.")
        return False
    _finish(conn, s["id"], "done", validation={"checks": val})
    return True


def s_start(conn, store, ws, run, vid, s):
    v = VC.get(conn, vid)
    pid = VC.start_child(conn, store, ws, vid, actor=ACTOR, policy_context=_ctx(run, v))
    d = conn.execute("select id, outcome, reasons from policy_decision where action = 'production.start' and outcome = 'allow'"
                     " and inputs->>'variant_id' = %s order by created_at desc limit 1", (str(vid),)).fetchone()
    if run["consent_id"]:
        BC.record_use(conn, run["consent_id"], "production.start", vid, run_id=run["id"], decision_id=d["id"])
    pdef = conn.execute("select name, version from pipeline_definition where id = %s", (v["pipeline_id"],)).fetchone()
    _finish(conn, s["id"], "done", outputs={"production": pid}, permissions=[{"decision": str(d["id"]), "outcome": "allow",
                                                                             "reasons": d["reasons"]}],
            consent={"consent": str(run["consent_id"]) if run["consent_id"] else None, "recorded_use": bool(run["consent_id"])},
            inputs={"parent": str(v["parent_production_id"]), "pipeline": f"{pdef['name']}@{pdef['version']}",
                    "script_sha256": v["script_sha256"]})
    return True


def s_render(conn, store, ws, run, vid, s, *, worker_id, render_seconds):
    with db.tenant(conn, ws):
        v = VC.get(conn, vid)
        lim = limits(conn, run["channel_id"])
    pid = v["child_production_id"]
    t0 = time.time()
    budget = min(render_seconds, float(lim["max_render_minutes_per_job"]) * 60)
    done_tasks = 0
    while True:
        with db.tenant(conn, ws):
            st = engine.advance(conn, store, ws, pid)
        if st["status"] != "running":
            break
        if worker_id is None:            # orchestrator only (the schedule): workers do the work; come back next tick
            return False
        did = False
        while local.work_one(conn, store, ws, worker_id):
            did, done_tasks = True, done_tasks + 1
            if done_tasks == 2:
                _crash_point("render:mid")
        if time.time() - t0 > budget:
            with db.tenant(conn, ws):
                _finish(conn, s["id"], "waiting_human", error=f"render ran past {budget / 60:.1f} min")
                _raise(conn, run, v, "render", "unusual_resources", "The render is taking longer than its limit.",
                       f"It has run {time.time() - t0:.0f} s; the limit is {budget:.0f} s.", {"production": str(pid)},
                       ["retry", "skip", "cancel_run"], decision="Let it continue (retry), or skip it.",
                       if_none="The render pauses where it is; finished segments are kept and reused.")
            return False
        if not did:
            time.sleep(0.05)
    with db.tenant(conn, ws):
        p = RC.production(conn, pid)
        use = conn.execute("select count(*) as runs, coalesce(sum(wall_ms), 0) as wall, coalesce(sum(cpu_ms), 0) as cpu,"
                           " count(*) filter (where status = 'reused') as reused from step_run where production_id = %s",
                           (pid,)).fetchone()
        res = {"step_runs": use["runs"], "reused": use["reused"], "wall_ms": int(use["wall"]), "cpu_ms": int(use["cpu"]),
               "seconds": round(time.time() - t0, 2), "cost_micros": 0}
        if p["status"] == "held":
            _finish(conn, s["id"], "held", resources=res, error=p["status_reason"])
            return False
        if p["status"] != "done":
            _finish(conn, s["id"], "failed", resources=res, error=f"{p['status']}: {p['status_reason']}"[:1000])
            kind = "uncertain_fact" if "source" in p["status_reason"] else "failed_validation"
            _raise(conn, run, v, "render", kind, f"The render {p['status']}.", p["status_reason"] or "see the production",
                   {"production": str(pid), "status": p["status"]}, ["retry", "skip", "cancel_run"])
            VC.sync(conn, store, ws, vid, ACTOR)
            return False
        _finish(conn, s["id"], "done", resources=res, outputs={"production": str(pid), "final": str(p["final_artefact_id"])})
        VC.set_status(conn, vid, "validating", ACTOR, "rendered; checks running")
    return True


def s_review(conn, store, ws, run, vid, s):
    v = VC.get(conn, vid)
    pid = v["child_production_id"]
    a = findings.analyse(conn, store, ws, pid, actor=ACTOR)
    b = similarity.run(conn, store, ws, pid, actor=ACTOR)
    c = disclosure.assess(conn, store, ws, pid, actor=ACTOR)
    _finish(conn, s["id"], "done", outputs={"analysis": a.get("run"), "similarity": b.get("run"),
                                            "disclosure": len(c) if isinstance(c, (list, tuple)) else str(c)[:200]},
            models={"reviewer": "deterministic analysers (Phase 5); no model reviewer is promoted"})
    return True


def s_validate(conn, store, ws, run, vid, s):
    v = VC.get(conn, vid)
    out = D.validate(conn, store, ws, vid, actor=ACTOR) if v["kind"] == "derivative" else L.validate(conn, store, ws, vid,
                                                                                                      actor=ACTOR)
    _finish(conn, s["id"], "done", validation=out)
    return True


def s_decide(conn, store, ws, run, vid, s):
    v = VC.get(conn, vid)
    checks = D.latest_checks(conn, vid)
    fails = [c for c in checks if c["result"] == "fail" and c["severity"] in ("critical", "major")]
    raised = []
    if fails:
        raised.append(_raise(conn, run, v, "decide", "failed_validation", "The variant failed its own checks.",
                             "; ".join(f"{c['check_id']}: {c['finding']}" for c in fails)[:900],
                             {"checks": [dict(check=c["check_id"], severity=c["severity"], finding=c["finding"],
                                              beat=c["beat_id"]) for c in fails]}, ["retry", "accept", "skip", "cancel_run"],
                             decision="Fix the variant (new candidate, corrected translation) and retry, or skip it."
                             " Accepting carries on to review, where the same failures still block approval.",
                             if_none="The variant is not offered for approval."))
    if v["child_production_id"]:
        unconf = conn.execute("select * from review_finding f where production_id = %s and source = 'model' and not exists"
                              " (select 1 from finding_decision d where d.finding_id = f.id and d.decision <> 'unresolved')",
                              (v["child_production_id"],)).fetchall()
        facts = conn.execute("select * from review_finding where production_id = %s and category ilike '%%fact%%' and severity"
                             " in ('critical', 'major')", (v["child_production_id"],)).fetchall()
        if unconf or facts:
            raised.append(_raise(conn, run, v, "decide", "uncertain_fact", "A fact in the variant is uncertain.",
                                 "the review found statements it could not confirm against the cited sources",
                                 {"findings": [dict(category=f["category"], finding=f["finding"], beat=f["beat_id"])
                                               for f in list(unconf) + list(facts)]},
                                 ["retry", "accept", "skip", "cancel_run"],
                                 decision="Check the statement against its source and correct it, or accept it as checked.",
                                 if_none="The variant is not offered for approval."))
    if raised:
        _finish(conn, s["id"], "waiting_human", outputs={"interventions": raised})
        VC.set_status(conn, vid, "blocked", ACTOR, "waiting for a person: " + ", ".join(c["check_id"] for c in fails)[:500])
        return False
    _finish(conn, s["id"], "done", outputs={"interventions": []})
    return True


def s_approval_request(conn, store, ws, run, vid, s):
    """Prepare the approval request: the readiness record and one notification. Reconciled before it is ever repeated."""
    v = VC.get(conn, vid)
    key = s["idempotency_key"]
    have = conn.execute("select id from notification where dedupe_key = %s", (key,)).fetchone()
    if have is not None:
        _finish(conn, s["id"], "done", outputs={"notification": str(have["id"]), "reconciled": True})
        return True
    state = None
    if v["child_production_id"]:
        state = readiness.record(conn, store, ws, v["child_production_id"], actor=ACTOR)["state"]
        VC.sync(conn, store, ws, vid, ACTOR)
    nid = notifications.emit(conn, kind="autonomy", severity="action", title=f"Review and approve: {v['title']}"[:200],
                             body=f"A {v['kind']} ({v['format']}, {v['language']}) is ready for its own review. Current"
                                  f" state: {state or 'checks done'}. Approving it is your decision; CreatorOS does not"
                                  " approve or publish anything.", channel_id=run["channel_id"], dedupe_key=key)
    _finish(conn, s["id"], "done", outputs={"notification": str(nid), "readiness": state, "reconciled": False})
    return True


STEP_FUNCS = {"permissions": s_permissions, "resources": s_resources, "preflight": s_preflight, "start": s_start,
              "render": s_render, "review": s_review, "validate": s_validate, "decide": s_decide,
              "approval_request": s_approval_request}
ACTIONS = {"permissions": "policy.check", "resources": "resources.check", "preflight": "preflight.check",
           "start": "production.start", "render": "production.render", "review": "review.run", "validate": "variant.validate",
           "decide": "interventions.check", "approval_request": "notify.approval_request"}


def _settle(conn, store, ws, run_id) -> dict:
    with db.tenant(conn, ws):
        r = get(conn, run_id)
        if r["status"] in ("cancelled", "stopped"):
            return {"status": r["status"], "reason": r["status_reason"]}
        per = {}
        for vid in r["variant_ids"]:
            v = VC.get(conn, vid)
            names = STEPS_SUBTITLES if v["format"] == "subtitles" else STEPS_FULL
            last = _step(conn, run_id, f"{vid}:{names[-1]}")
            if v["status"] == "cancelled":
                per[str(vid)] = "skipped"
            elif last is not None and last["status"] == "done":
                per[str(vid)] = "approval_requested"
            elif I.open_for(conn, run_id=run_id, variant_id=vid):
                per[str(vid)] = "waiting_human"
            else:
                per[str(vid)] = "in_progress"
        vals = set(per.values())
        if vals == {"approval_requested"}:
            _set_run(conn, run_id, "completed", "every variant is waiting for its own review and approval")
        elif "in_progress" in vals:
            _set_run(conn, run_id, "running", "")
        elif "waiting_human" in vals:
            _set_run(conn, run_id, "waiting_human", f"{sum(1 for x in per.values() if x == 'waiting_human')} variant(s) need a person")
        elif vals <= {"approval_requested", "skipped"} and "approval_requested" in vals:
            _set_run(conn, run_id, "partially_completed", "some variants were skipped")
        elif vals == {"skipped"}:
            _set_run(conn, run_id, "cancelled", "every variant was skipped")
        r = get(conn, run_id)
        return {"status": r["status"], "variants": per, "reason": r["status_reason"]}


def stuck(conn, *, max_age_s=6 * 3600) -> list[dict]:
    """Runs marked running that have not moved for a while (the orchestrator may have stopped). Monitoring only."""
    return conn.execute("select r.*, (select max(coalesce(s.finished_at, s.created_at)) from autonomy_step s where s.run_id ="
                        " r.id) as last_step from autonomy_run r where r.status = 'running' and coalesce((select"
                        " max(coalesce(s.finished_at, s.created_at)) from autonomy_step s where s.run_id = r.id), r.created_at)"
                        " < now() - make_interval(secs => %s)", (max_age_s,)).fetchall()


def report_stuck(conn, *, max_age_s=6 * 3600) -> int:
    n = 0
    for r in stuck(conn, max_age_s=max_age_s):
        if notifications.emit(conn, kind="autonomy", severity="action", title="A supervised run has not moved",
                              body=f"Run {r['id']} has been running with no progress since {r['last_step'] or r['created_at']}."
                                   " The orchestrator may be stopped; nothing is lost, and advancing the run resumes it.",
                              channel_id=r["channel_id"], dedupe_key=f"autonomy:stuck:{r['id']}:{r['updated_at']:%Y%m%d%H}"):
            n += 1
    return n


def history(conn, run_id) -> dict:
    r = get(conn, run_id)
    return {"run": dict(r), "steps": [dict(s) for s in steps(conn, run_id)],
            "interventions": [dict(i) for i in conn.execute("select * from intervention where run_id = %s order by created_at",
                                                             (run_id,))]}
