"""Per-video pipeline recommender: transparent rules, every figure labelled measured or not.

Each saved pipeline may carry a "profile" in its definition (what it is good for, what it needs,
its rights risk). Time and money come from this workspace's own finished productions; when there
are none, the answer says so instead of inventing a number.
"""
from __future__ import annotations

from .engine import rights_problems

RISK = {"low": 0, "medium": 1, "high": 2}


def _measured(conn, pipeline_name):
    rows = conn.execute(
        "select p.id, p.params, (select coalesce(sum(wall_ms), 0) from step_run s where s.production_id = p.id and s.status = 'done') as wall,"
        " (select coalesce(sum((cost->>'actual_micros')::bigint), 0) from step_run s where s.production_id = p.id) as spent,"
        " (select (meta->>'frames')::int from artefact a where a.production_id = p.id and a.node_id = 'assemble' and a.slot = 'video'"
        "   order by created_at desc limit 1) as frames"
        " from production p join pipeline_definition d on d.id = p.pipeline_id"
        " where d.name = %s and p.status = 'done' and p.parent_id is null", (pipeline_name,)).fetchall()
    rows = [r for r in rows if r["frames"]]
    if not rows:
        return None
    secs_video = sum(r["frames"] / int(r["params"].get("fps", 24)) for r in rows)
    return {"productions": len(rows), "work_seconds_per_video_minute": round(float(sum(r["wall"] for r in rows)) / 1000 / (secs_video / 60), 1),
            "money_spent_usd": float(sum(r["spent"] for r in rows)) / 1e6, "basis": "measured on this workspace's finished productions"}


def recommend(conn, concept: dict) -> dict:
    """concept: {format: commentary|explainer|story|data, needs_show_footage: bool, minutes: n,
                 rights_risk_tolerance: low|medium|high}"""
    fmt = concept.get("format", "explainer")
    tol = RISK.get(concept.get("rights_risk_tolerance", "low"), 0)
    minutes = float(concept.get("minutes", 8))
    latest = {}
    for r in conn.execute("select name, version, body from pipeline_definition order by name, version"):
        latest[r["name"]] = r
    footage_ok = [a for a in conn.execute("select * from asset where kind = 'video' and source <> 'generated'")
                  if not rights_problems(a)]
    out = []
    for name, r in latest.items():
        prof = r["body"].get("profile", {})
        reasons, score, blocked = [], 0, []
        if fmt in prof.get("formats", []):
            score += 3
            reasons.append(f"made for '{fmt}' videos")
        else:
            reasons.append(f"not designed for '{fmt}' videos")
        risk = prof.get("rights_risk", "medium")
        if RISK[risk] > tol:
            score -= 3
            reasons.append(f"rights risk {risk} is above the tolerance you set")
        else:
            reasons.append(f"rights risk {risk}")
        if prof.get("needs_footage"):
            if not footage_ok:
                blocked.append("no source footage with verified rights in the asset registry")
            else:
                reasons.append(f"{len(footage_ok)} footage asset(s) with verified rights available")
            if concept.get("needs_show_footage") is False:
                score -= 1
        elif concept.get("needs_show_footage"):
            score -= 2
            reasons.append("the idea needs show footage; this pipeline uses none")
        m = _measured(conn, name)
        timing = ({"work_minutes_estimate": round(m["work_seconds_per_video_minute"] * minutes / 60, 1),
                   "basis": f"estimate: {m['work_seconds_per_video_minute']} s of work per video minute, measured over"
                            f" {m['productions']} production(s), times {minutes:g} minutes"} if m else
                  {"work_minutes_estimate": None, "basis": "not measured yet: no finished production of this pipeline"})
        cost = {"money_spent_so_far_usd": m["money_spent_usd"] if m else None,
                "paid_steps": [n["step"] for n in r["body"]["nodes"] if n.get("config", {}).get("provider") not in
                               (None, {"param": "voice_provider"}, {"param": "visual_provider"}, "procedural", "placeholder_espeak")],
                "basis": "measured actual spend; paid providers are off while the monthly cap is US$0"}
        out.append({"pipeline": f"{name} v{r['version']}", "score": score if not blocked else None, "blocked_by": blocked,
                    "reasons": reasons, "time": timing, "cost": cost, "steps": len(r["body"]["nodes"]),
                    "quality_note": prof.get("quality_note", "")})
    out.sort(key=lambda x: (x["score"] is None, -(x["score"] or 0)))
    pick = next((x for x in out if x["score"] is not None), None)
    return {"recommended": pick["pipeline"] if pick else None, "options": out,
            "why": (f"{pick['pipeline']}: " + "; ".join(pick["reasons"])) if pick else "no pipeline can run this idea now",
            "method": "transparent rules over each pipeline's profile and this workspace's measurements; no model involved"}
