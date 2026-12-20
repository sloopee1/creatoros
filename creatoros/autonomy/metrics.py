"""What Phase 9 work produced and what it cost, from the records alone. Counts are counts: a finished production says
nothing about an audience, and audience figures appear only where first-party analytics exist for a published variant.

Rules are never changed from these numbers. A pattern seen here becomes a registered experiment (Phase 8 trials) and,
if it holds, a lesson a person approves; the derivative planner and the checks keep their versioned rules until then.
"""
from __future__ import annotations

from ..opportunity.common import wilson


def report(conn, channel_id=None) -> dict:
    ch = " and channel_id = %s" if channel_id else ""
    a = [channel_id] if channel_id else []
    out = {}
    for kind in ("derivative", "localisation"):
        rows = conn.execute(f"select * from variant where kind = %s{ch}", [kind, *a]).fetchall()
        decided = [r for r in rows if r["status"] in ("approved", "rejected")]
        approved = sum(1 for r in decided if r["status"] == "approved")
        ids = [r["child_production_id"] for r in rows if r["child_production_id"]]
        prod = conn.execute("select status, count(*) as n from production where id = any(%s) group by status", (ids,)).fetchall()
        use = conn.execute("select coalesce(sum(wall_ms), 0) as wall, coalesce(sum(cpu_ms), 0) as cpu, count(*) as runs,"
                           " count(*) filter (where status = 'failed') as failed from step_run where production_id = any(%s)",
                           (ids,)).fetchone()
        cost = conn.execute("select coalesce(sum(amount_micros), 0) as s from cost_entry where run_ref = any(%s)",
                            ([str(x) for x in ids],)).fetchone()["s"] if ids else 0
        reasons = {}
        for r in rows:
            if r["status"] in ("rejected", "failed", "cancelled", "blocked") and r["status_reason"]:
                reasons[r["status_reason"][:80]] = reasons.get(r["status_reason"][:80], 0) + 1
        fails = conn.execute("select check_id, count(*) as n from variant_check c join variant v on v.id = c.variant_id where"
                             f" v.kind = %s and c.result = 'fail'{' and v.channel_id = %s' if channel_id else ''}"
                             " group by check_id order by n desc", [kind, *a]).fetchall()
        lo, hi = wilson(approved, len(decided)) if decided else (None, None)
        done = sum(1 for r in rows if r["status"] == "approved")
        out[kind] = {
            "variants": len(rows), "decided": len(decided), "approved": approved,
            "approval_rate": {"value": round(approved / len(decided), 3) if decided else None,
                              "interval_95": [round(lo, 3), round(hi, 3)] if decided else None,
                              "note": "insufficient evidence" if len(decided) < 10 else ""},
            "status_reasons": reasons, "failed_checks": {r["check_id"]: r["n"] for r in fails},
            "renders": {r["status"]: r["n"] for r in prod},
            "resources": {"wall_ms": int(use["wall"]), "cpu_ms": int(use["cpu"]), "step_runs": use["runs"],
                          "failed_step_runs": use["failed"]},
            "cost_micros": int(cost), "cost_per_completed_micros": (int(cost) // done) if done else None,
            "cost_basis": "the cost ledger; local work records no cost",
        }
    corr = conn.execute("select count(*) as n from translation_beat where revision > 1").fetchone()["n"]
    out["localisation"]["translation_corrections"] = corr
    out["localisation"]["language_reviews"] = conn.execute("select count(*) as n from approval where subject_type ="
                                                           " 'language_review'").fetchone()["n"]
    vfail = conn.execute("select count(*) as n from step_run s join variant v on v.child_production_id = s.production_id where"
                         " v.kind = 'localisation' and s.node_id = 'voice' and s.status = 'failed'").fetchone()["n"]
    out["localisation"]["revoicing_failures"] = vfail
    runs = conn.execute(f"select status, count(*) as n from autonomy_run where true{ch} group by status", a).fetchall()
    total = sum(r["n"] for r in runs)
    inter = conn.execute(f"select kind, count(*) as n from intervention where true{ch} group by kind", a).fetchall()
    steps = conn.execute("select s.status, count(*) as n from autonomy_step s join autonomy_run r on r.id = s.run_id"
                         f"{' where r.channel_id = %s' if channel_id else ''} group by s.status", a).fetchall()
    out["supervised"] = {
        "runs": {r["status"]: r["n"] for r in runs}, "runs_total": total,
        "completion_rate": round(sum(r["n"] for r in runs if r["status"] == "completed") / total, 3) if total else None,
        "interventions": {r["kind"]: r["n"] for r in inter},
        "interventions_per_run": round(sum(r["n"] for r in inter) / total, 2) if total else None,
        "steps": {r["status"]: r["n"] for r in steps},
    }
    pubs = conn.execute("select count(distinct v.id) as n from variant v join upload_job j on j.production_id ="
                        " v.child_production_id where j.yt_video_id is not null").fetchone()["n"]
    out["performance"] = {"published_variants": pubs,
                          "note": "no first-party audience figures exist for any variant" if not pubs else
                          "see the measurement pages for these videos; completion is not audience success"}
    return out
