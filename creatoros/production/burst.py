"""Burst workers: temporary extra workers for busy rendering periods.

A burst is requested by the owner with a provider, a number of workers, a time limit and a per-worker task
limit. Its cost is estimated from a recorded price before anything starts, and the request is refused if
there is no recorded price or the estimate does not fit the monthly budget (US$0 today, so only free local
or simulated workers can start). Started workers are ordinary workers of kind 'burst': they reach the control
plane over the worker protocol only (no database access), report what they can do, take only tasks whose
needs match their tags, run only registered steps, and stop when their token is revoked or their task limit
is reached. A worker that stops answering loses its lease and the task goes to another worker.

Providers:
- local_process: worker processes on this machine (python -m creatoros.worker.runtime). Free.
- simulated: worker registrations with declared capabilities and no machine, for testing assignment and
  shutdown. Free; never runs anything.
- runpod: rented GPU machines. Not approved: no recorded price and a US$0 cap, so always refused here.
"""
from __future__ import annotations

import os
import subprocess
import sys

from psycopg.types.json import Jsonb

from .. import audit, broker, finance, policy

PROVIDERS = {
    "local_process": {"usd_per_worker_hour": "0", "basis": "own hardware; electricity not metered", "starts": "process"},
    "simulated": {"usd_per_worker_hour": "0", "basis": "simulated registration; no machine runs", "starts": "none"},
    "runpod": {"usd_per_worker_hour": None, "basis": "no recorded price for burst machines; a quote must be recorded first",
               "starts": "rented"},
}
ACTOR = ("step", "burst")


class BurstError(ValueError):
    pass


def _event(conn, burst_id, kind, detail, actor=ACTOR):
    conn.execute("insert into burst_event (workspace_id, burst_id, kind, detail, author_kind, author_ref) values"
                 " (app_workspace(), %s, %s, %s, %s, %s)", (burst_id, kind, Jsonb(detail), *actor))


def request(conn, *, provider: str, workers: int, hours: float, actor, tags=("cpu", "ffmpeg"), max_jobs_each: int = 50) -> dict:
    """Record a burst request and decide it. Refusals are kept (they are evidence), nothing starts."""
    policy.enforce(conn, action="burst.request", actor_kind=actor[0], actor_ref=actor[1], context={"provider": provider})
    if provider not in PROVIDERS:
        raise BurstError(f"provider must be one of {list(PROVIDERS)}")
    p = PROVIDERS[provider]
    est = None if p["usd_per_worker_hour"] is None else round(finance.to_micros(p["usd_per_worker_hour"]) * workers * hours)
    row = conn.execute("insert into burst_request (workspace_id, provider, workers, hours, tags, max_jobs_each,"
                       " estimate_micros, estimate_basis, author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s,"
                       " %s, %s, %s, %s, %s) returning *",
                       (provider, workers, hours, list(tags), max_jobs_each, est, p["basis"], *actor)).fetchone()
    _event(conn, row["id"], "requested", {"provider": provider, "workers": workers, "hours": hours,
                                          "estimate_micros": est}, actor)
    why = None
    if est is None:
        why = f"refused: {p['basis']}"
    elif est > 0:
        d = policy.decide(conn, action="spend.commit", actor_kind=actor[0], actor_ref=actor[1],
                          context={"amount_micros": est, "currency": "USD", "purpose": f"burst {row['id']}"})
        if d.outcome != policy.ALLOW:
            why = "refused by the budget: " + "; ".join(d.reasons)
    if why:
        row = conn.execute("update burst_request set status = 'refused', status_reason = %s where id = %s returning *",
                           (why, row["id"])).fetchone()
        _event(conn, row["id"], "refused", {"reason": why}, actor)
        audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action="burst.refused", subject=str(row["id"]),
                     detail={"provider": provider, "reason": why})
    else:
        audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action="burst.approved", subject=str(row["id"]),
                     detail={"provider": provider, "workers": workers, "estimate_micros": est})
    return dict(row)


def start(conn, burst_id, *, actor, control_url: str | None = None, declared: dict | None = None) -> dict:
    """Register the burst's workers and start them. Returns {"workers": [...], "processes": [...]}.
    The worker tokens go only into the started processes' environment; they are not returned for simulated
    workers either (those never connect)."""
    b = conn.execute("select * from burst_request where id = %s", (burst_id,)).fetchone()
    if b is None:
        raise BurstError("no such burst")
    if b["status"] != "requested":
        raise BurstError(f"this burst is {b['status']}; only an approved request can start")
    p = PROVIDERS[b["provider"]]
    if p["starts"] == "rented":
        raise BurstError("rented burst machines are not approved")
    if p["starts"] == "process" and not control_url:
        raise BurstError("local burst workers need the control plane's address")
    out, procs = [], []
    for k in range(b["workers"]):
        name = f"burst-{str(burst_id)[:8]}-{k + 1}"
        wid, token = broker.register_worker(conn, name=name, kind="burst", actor_ref=actor[1])
        conn.execute("update worker set burst_id = %s where id = %s", (burst_id, wid))
        if p["starts"] == "none":       # simulated: the capabilities are declared, not probed
            broker.record_probe(conn, wid, {"simulated": True, **(declared or {})}, list(b["tags"]))
        else:
            env = {**os.environ, "CREATOROS_URL": control_url, "CREATOROS_WORKER_TOKEN": token,
                   "CREATOROS_LEASE_SECONDS": os.environ.get("CREATOROS_BURST_LEASE", "20"),
                   "CREATOROS_MAX_JOBS": str(b["max_jobs_each"]), "CREATOROS_IDLE_EXIT": str(float(b["hours"]) * 3600),
                   "CREATOROS_EXTRA_TAGS": "burst", "CREATOROS_WORKER_NAME": name}
            env.pop("CREATOROS_DSN", None)                   # no database access, by construction
            procs.append(subprocess.Popen([sys.executable, "-m", "creatoros.worker.runtime"], env=env,
                                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        _event(conn, burst_id, "worker_registered", {"worker": str(wid), "name": name}, actor)
        out.append({"id": wid, "name": name})
    conn.execute("update burst_request set status = 'running', started_at = now() where id = %s", (burst_id,))
    _event(conn, burst_id, "started", {"workers": len(out)}, actor)
    audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action="burst.started", subject=str(burst_id),
                 detail={"workers": len(out), "provider": b["provider"]})
    return {"workers": out, "processes": procs}


def health(conn, burst_id, *, stale_seconds: float = 60) -> dict:
    """Workers not heard from within `stale_seconds` are unhealthy; their leases expire on their own and the
    tasks go to the next worker. Returns the state of each worker and any tasks that were taken back."""
    ws = conn.execute("select w.*, (w.last_seen_at is null or w.last_seen_at < now() - make_interval(secs => %s)) as stale"
                      " from worker w where burst_id = %s order by name", (stale_seconds, burst_id)).fetchall()
    out = []
    for w in ws:
        held = conn.execute("select id, lease_until < now() as expired from task where lease_worker_id = %s and status = 'leased'",
                            (w["id"],)).fetchall()
        state = "stopped" if w["revoked_at"] else ("unhealthy" if w["stale"] else "healthy")
        if state == "unhealthy":
            _event(conn, burst_id, "unhealthy", {"worker": str(w["id"]), "leased": len(held)})
        out.append({"worker": w["name"], "state": state, "tags": w["tags"], "capabilities": w["capabilities"],
                    "leased": len(held), "expired_leases": sum(1 for h in held if h["expired"])})
    return {"workers": out}


def stop(conn, burst_id, *, actor, reason: str = "") -> dict:
    """Revoke every worker token of the burst. Running workers finish nothing further: their next call is
    refused and they exit; a task they held goes back to the queue when its lease runs out."""
    policy.enforce(conn, action="burst.stop", actor_kind=actor[0], actor_ref=actor[1], context={"burst": str(burst_id)})
    b = conn.execute("select * from burst_request where id = %s", (burst_id,)).fetchone()
    if b is None or b["status"] not in ("running", "requested"):
        raise BurstError("only a running or approved burst can be stopped")
    conn.execute("update burst_request set status = 'draining' where id = %s", (burst_id,))
    _event(conn, burst_id, "drain", {"reason": reason}, actor)
    revoked = conn.execute("update worker set revoked_at = now() where burst_id = %s and revoked_at is null returning id, name",
                           (burst_id,)).fetchall()
    for w in revoked:
        _event(conn, burst_id, "worker_stopped", {"worker": str(w["id"]), "name": w["name"]}, actor)
    held = conn.execute("select count(*) as n from task t join worker w on w.id = t.lease_worker_id where w.burst_id = %s"
                        " and t.status = 'leased'", (burst_id,)).fetchone()["n"]
    conn.execute("update burst_request set status = 'stopped', stopped_at = now(), status_reason = %s where id = %s",
                 (reason or "stopped", burst_id))
    _event(conn, burst_id, "stopped", {"workers": len(revoked), "tasks_returning_to_queue": held}, actor)
    p = PROVIDERS[b["provider"]]
    if b["provider"] == "local_process":      # real local work: a measured zero. Simulated bursts cost nothing and
        finance.record_cost(conn, provider="own_hardware",   # are not written to the ledger as if they were spend.
                            item=f"burst {str(burst_id)[:8]} (local_process, {b['workers']} workers)", amount_micros=0,
                            currency="USD", basis="measured", author_kind=actor[0], author_ref=actor[1], run_ref=str(burst_id))
    audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action="burst.stopped", subject=str(burst_id),
                 detail={"workers": len(revoked), "tasks_returning_to_queue": held, "basis": p["basis"]})
    return {"workers_stopped": len(revoked), "tasks_returning_to_queue": held}


def report(conn, burst_id) -> dict:
    b = conn.execute("select * from burst_request where id = %s", (burst_id,)).fetchone()
    runs = conn.execute("select count(*) as n, coalesce(sum(r.wall_ms), 0) as wall, coalesce(sum(r.cpu_ms), 0) as cpu from step_run r"
                        " where r.metrics->>'burst' = %s and r.status = 'done'", (str(burst_id),)).fetchone()
    ev = [dict(e) for e in conn.execute("select kind, detail, created_at from burst_event where burst_id = %s order by created_at",
                                        (burst_id,))]
    return {"burst": dict(b), "steps_run": runs["n"], "wall_ms": runs["wall"], "cpu_ms": runs["cpu"],
            "actual_cost_usd": 0.0, "cost_basis": PROVIDERS[b["provider"]]["basis"], "events": ev}
