"""Rights compliance for one render: every file the render uses, checked against the asset registry.

Downloading or holding a file is never treated as permission. A problem has a code, a severity and whether any
exception route exists. Only one problem has one: footage held on a commentary (fair dealing for criticism or
review) basis, which Hamdan chose on 19 Dec 2026. Its exception needs a documented decision by the owner naming
the legal basis, the on-screen and description credit, and how the narration analyses the clip. Unknown,
rejected or expired rights, missing attribution and unregistered files have no exception route at all.
"""
from __future__ import annotations

import datetime as dt

from psycopg.types.json import Jsonb

from .. import audit
from ..production.engine import ALLOWED_BASES
from . import common as C

EXCEPTION_FIELDS = ("legal_basis", "credit_text", "analysis_note")


def _problems_for(conn, a, used_shas) -> list[dict]:
    out = []

    def add(code, sev, why, exceptionable=False):
        out.append({"asset": str(a["id"]), "title": a["title"], "code": code, "severity": sev, "why": why,
                    "exceptionable": exceptionable, "basis": a["rights_basis"], "source": a["source"]})
    if a["verification"] == "rejected":
        add("rights_rejected", "critical", "a person rejected this asset's rights")
    elif a["rights_basis"] == "commentary_claim":
        add("commentary_claim_unverified", "critical",
            "held for commentary (fair dealing for criticism or review); needs a documented exception", True)
    elif a["rights_basis"] not in ALLOWED_BASES:
        add("basis_insufficient", "critical", f"rights basis '{a['rights_basis']}' is not a basis for use")
    elif a["verification"] != "verified":
        add("rights_unverified", "critical", "a person has not verified this asset's rights evidence")
    if a["expires_at"] is not None:
        if a["expires_at"] < dt.datetime.now(dt.timezone.utc):
            add("licence_expired", "critical", f"licence expired {a['expires_at']:%d %b %Y}")
        elif a["expires_at"] < dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=30):
            add("licence_expiring", "minor", f"licence expires {a['expires_at']:%d %b %Y}")
    if a["rights_basis"] == "cc_by" and not a["attribution"]:
        add("attribution_missing", "critical", "CC BY needs an attribution text")
    if a["source"] not in ("own_work", "generated") and not a["source_ref"]:
        add("provenance_missing", "critical", "no record of where this file came from")
    terms = f"{a['licence']} {a['restrictions']}".lower()
    if "non-commercial" in terms or "noncommercial" in terms or " nc" in f" {terms}" or "-nc" in terms:
        add("licence_restricts_commercial", "major", "the licence restricts commercial use; a monetised channel cannot rely on it")
    others = conn.execute("select id, rights_basis, verification from asset where sha256 = %s and id <> %s",
                          (a["sha256"], a["id"])).fetchall()
    clash = [o for o in others if o["rights_basis"] != a["rights_basis"] or o["verification"] == "rejected"]
    if clash:
        add("conflicting_records", "critical", f"{len(clash)} other record(s) of the same file disagree about its rights")
    return out


def compliance(conn, store, ws, prod_id) -> dict:
    """Uses database records only: the assets a render named and the assets its steps recorded using, plus any
    file the signal check found unregistered. So the policy engine can call it without file access."""
    p = C.production(conn, prod_id)
    ids = set(p["asset_ids"]) | {r["asset_id"] for r in conn.execute(
        "select distinct asset_id from artefact where production_id = %s and asset_id is not null", (prod_id,))}
    rows = conn.execute("select * from asset where id = any(%s)", (list(ids),)).fetchall()
    used = {a["sha256"] for a in rows}
    rr = conn.execute("select evidence from check_result where production_id = %s and check_id = 'rights_records'"
                      " order by created_at desc limit 1", (prod_id,)).fetchone()
    unregistered = (rr["evidence"].get("unregistered_files") if rr else None) or []
    problems = []
    for a in rows:
        problems += _problems_for(conn, a, used)
    for sha in unregistered:
        problems.append({"asset": None, "title": f"file {sha[:12]}", "code": "unregistered_file", "severity": "critical",
                         "why": "a file in the render is not in the asset registry", "exceptionable": False})
    if rr is None:
        problems.append({"asset": None, "title": "this render", "code": "rights_not_checked", "severity": "critical",
                         "why": "the rights check did not run on this render", "exceptionable": False})
    by_sha = {a["sha256"]: a for a in rows}
    excepted = {}
    for r in conn.execute("select * from approval where subject_type = 'rights_exception' and decision = 'approved'"
                          " and detail->>'production_id' = %s", (str(prod_id),)):
        excepted[(r["detail"].get("asset"), r["detail"].get("code"))] = str(r["id"])
    for pr in problems:
        pr["exception"] = excepted.get((pr["asset"], pr["code"]))
    obligations = [{"asset": a["title"], "credit": a["attribution"]} for a in by_sha.values() if a["attribution"]]
    obligations += [{"asset": pr["title"], "credit": r["detail"].get("credit_text")}
                    for pr in problems if pr["exception"]
                    for r in [conn.execute("select detail from approval where id = %s", (pr["exception"],)).fetchone()]]
    blocking = [x for x in problems if x["severity"] == "critical" and not x["exception"]]
    return {"assets": len(by_sha), "files_used": len(used) + len(unregistered), "problems": problems, "blocking": blocking,
            "obligations": obligations}


def grant_exception(conn, store, ws, prod_id, asset_id, code, *, person, detail: dict, note: str) -> str:
    """The owner accepts one exceptionable rights problem for one render, with the evidence written down."""
    missing = [k for k in EXCEPTION_FIELDS if len(str(detail.get(k, "")).strip()) < 10]
    if missing:
        raise C.ReviewError("a rights exception needs " + ", ".join(missing) + " (at least 10 characters each)")
    p = C.production(conn, prod_id)
    comp = compliance(conn, store, ws, prod_id)
    prob = next((x for x in comp["problems"] if x["asset"] == str(asset_id) and x["code"] == code), None)
    if prob is None:
        raise C.ReviewError("that render has no such rights problem")
    d = C.ask(conn, "rights.exception", ("person", person), channel_id=p["channel_id"], subject_id=str(asset_id),
              problem=code, production_id=str(prod_id))
    aid = conn.execute("insert into approval (workspace_id, subject_type, subject_id, decision, note, detail, policy_decision_id,"
                       " author_kind, author_ref) values (app_workspace(), 'rights_exception', %s, 'approved', %s, %s, %s,"
                       " 'person', %s) returning id",
                       (asset_id, note, Jsonb({**{k: detail[k] for k in EXCEPTION_FIELDS}, "evidence": detail.get("evidence", ""),
                                               "asset": str(asset_id), "code": code, "production_id": str(prod_id)}),
                        d.id, person)).fetchone()["id"]
    audit.append(conn, actor_kind="person", actor_ref=person, action="rights.exception_granted", subject=str(asset_id),
                 detail={"code": code, "production": str(prod_id), "approval": str(aid)})
    return str(aid)


def grant_commentary(conn, store, ws, prod_id, *, person, detail: dict, note: str = "") -> dict:
    """One decision by the owner covering every commentary clip in one render. It is still recorded clip by clip, each
    with the same evidence and its own source, so nothing is hidden behind the single form. It covers this render only
    and only the commentary problem: any other rights problem stays as it is."""
    open_ = [x for x in compliance(conn, store, ws, prod_id)["problems"]
             if x["code"] == "commentary_claim_unverified" and x["exceptionable"] and not x["exception"]]
    if not open_:
        raise C.ReviewError("this render has no commentary clips waiting for a decision")
    with conn.transaction():
        ids = [grant_exception(conn, store, ws, prod_id, x["asset"], x["code"], person=person, detail=detail,
                               note=note or f"one decision for all {len(open_)} commentary clips in this video") for x in open_]
    return {"clips": len(ids), "exceptions": ids}
