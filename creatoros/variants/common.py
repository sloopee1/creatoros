"""Shared pieces for derivatives and language variants.

A variant is a child production of one exact approved parent render. Its script is rebuilt from the parent's
beats (beat ids kept), it runs on the parent's pipeline through the universal engine, and its rights snapshot,
source beats and source segments are fixed when it is planned. Nothing here approves anything: a variant's
child render goes through its own checks, review and approval (Phase 5), and the variant's own checks feed the
readiness engine.
"""
from __future__ import annotations

import hashlib
import json
import re
import shlex

from psycopg.types.json import Jsonb

from .. import audit, policy
from ..production import engine
from ..production import pipeline as pl
from ..production.registry import load_all
from ..production.steps_common import parse_script
from ..review import common as RC
from ..review import readiness


class VariantError(ValueError):
    pass


PLACEHOLDER_ACTOR = ("step", "variants")


def ask(conn, action, actor, **ctx):
    return policy.enforce(conn, action=action, actor_kind=actor[0], actor_ref=actor[1], context=ctx)


def log(conn, variant_id, kind, actor, **detail):
    conn.execute("insert into variant_event (workspace_id, variant_id, kind, detail, author_kind, author_ref) values"
                 " (app_workspace(), %s, %s, %s, %s, %s)", (variant_id, kind, Jsonb(_j(detail)), *actor))
    audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action=f"variant.{kind}", subject=str(variant_id),
                 detail=_j(detail))


def _j(x):
    return json.loads(json.dumps(x, default=str))


def get(conn, variant_id) -> dict:
    try:
        r = conn.execute("select * from variant where id = %s", (str(variant_id),)).fetchone()
    except Exception:  # noqa: BLE001 - a malformed id is "no such variant"
        r = None
    if r is None:
        raise VariantError("no such variant")
    return r


def of_production(conn, prod_id):
    return conn.execute("select * from variant where child_production_id = %s", (prod_id,)).fetchone()


def fingerprint(v: dict) -> str:
    """What a consent to work on this variant covers. Any change to these is a material change."""
    keys = ("id", "kind", "parent_production_id", "channel_id", "pipeline_id", "language", "voice_profile_id", "title",
            "script_sha256", "params", "format")
    return hashlib.sha256(json.dumps({k: str(v[k]) if v.get(k) is not None else None for k in keys}, sort_keys=True,
                                     default=str).encode()).hexdigest()


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


# -- the parent -----------------------------------------------------------------------------------------------------

def parent(conn, store, ws, prod_id, *, require_approved=True) -> dict:
    """The parent render with its script, plan, research and pipeline. Refuses an unapproved parent."""
    p = RC.production(conn, prod_id)
    if p["status"] != "done":
        raise VariantError("the parent render has not finished")
    if p["channel_id"] is None:
        raise VariantError("the parent render has no channel")
    if require_approved:
        st = readiness.compute(conn, prod_id, store, ws)
        if st["state"] != "approved":
            raise VariantError(f"the parent render is {st['state'].replace('_', ' ')}, not approved; derivatives and"
                               " language variants are made only from approved long-form videos")
    load_all()
    pdef = conn.execute("select * from pipeline_definition where id = %s", (p["pipeline_id"],)).fetchone()
    plan = RC.plan(conn, store, ws, prod_id)
    script = RC.script(conn, store, ws, prod_id)
    if plan is None or script is None:
        raise VariantError("the parent render has no timeline plan or script on record")
    parsed = parse_script(script, _default_narration(pdef["body"]))
    return {"production": p, "pipeline": pdef, "plan": plan, "script": script, "parsed": parsed,
            "research": RC.research(conn, store, ws, prod_id), "root": RC.video_root(conn, prod_id)}


def _default_narration(body) -> str:
    for n in body["nodes"]:
        if n["step"] == "script.parse":
            return n.get("config", {}).get("default_narration", "footage")
    return "footage"


def rights_snapshot(conn, prod_id) -> tuple[list, dict]:
    p = RC.production(conn, prod_id)
    ids = set(p["asset_ids"]) | {r["asset_id"] for r in conn.execute(
        "select distinct asset_id from artefact where production_id = %s and asset_id is not null", (prod_id,))}
    rows = conn.execute("select * from asset where id = any(%s) order by title", (list(ids),)).fetchall()
    snap = {str(a["id"]): {"title": a["title"], "source": a["source"], "rights_basis": a["rights_basis"],
                           "verification": a["verification"], "licence": a["licence"], "attribution": a["attribution"],
                           "restrictions": a["restrictions"], "expires_at": str(a["expires_at"]) if a["expires_at"] else None,
                           "placeholder": a["placeholder"]} for a in rows}
    return [a["id"] for a in rows if a["id"] in set(p["asset_ids"])], snap


def rights_drift(conn, v) -> list[str]:
    """What changed in the assets' rights since the variant was planned (rejected, expired, basis changed)."""
    out = []
    now = conn.execute("select now() as n").fetchone()["n"]
    for aid, was in v["rights"].items():
        a = conn.execute("select * from asset where id = %s", (aid,)).fetchone()
        if a is None:
            out.append(f"asset {was['title']} is no longer in the registry")
            continue
        if a["verification"] == "rejected":
            out.append(f"{a['title']}: its rights were rejected after the variant was planned")
        elif a["rights_basis"] != was["rights_basis"]:
            out.append(f"{a['title']}: rights basis changed from {was['rights_basis']} to {a['rights_basis']}")
        if a["expires_at"] is not None and a["expires_at"] <= now:
            out.append(f"{a['title']}: its licence expired on {a['expires_at']:%Y-%m-%d}")
    return out


# -- scripts --------------------------------------------------------------------------------------------------------

def _num(v):
    return str(int(v)) if float(v).is_integer() else str(v)


def beat_line(b: dict, *, text: str | None = None, params: dict | None = None) -> str:
    """One script line for a parsed beat, keeping its id, treatment, parameters and sources."""
    p = dict(b["params"])
    p.update(params or {})
    body = b["text"] if text is None else text
    if b["kind"] == "C":
        if text is not None:
            p["text"] = body
        if p.get("text") == body:
            p.pop("text")
    toks = [b["treatment"]]
    for k, val in p.items():
        if k == "data":
            for lab, _ in val:
                if any(ch in str(lab) for ch in ":,"):
                    raise VariantError(f"beat {b['id']}: a chart label may not contain ':' or ','")
            val = ",".join(f"{lab}:{_num(x)}" for lab, x in val)
        elif k == "seconds":
            val = _num(val)
        toks.append(f"{k}={shlex.quote(str(val))}")
    if b.get("sources"):
        toks.append("src=" + ",".join(b["sources"]))
    toks.append(f"id={b['id']}")
    if "\n" in body:
        raise VariantError(f"beat {b['id']}: a line of narration may not contain a line break")
    return f"{b['kind']}[{' '.join(toks)}]: {body}"


def script_from(title: str, beats: list[dict], texts: dict | None = None, on_screen: dict | None = None) -> str:
    lines = [f"TITLE: {title}"]
    for b in beats:
        lines.append(beat_line(b, text=(texts or {}).get(b["id"]), params=(on_screen or {}).get(b["id"])))
    return "\n".join(lines) + "\n"


def paid_steps(pdef_body, params) -> list[str]:
    """Steps of this pipeline that would cost money with these parameters (the spending cap is US$0)."""
    from ..production.registry import STEPS
    load_all()
    plan = pl.compile(pdef_body, params)
    out = []
    for node in plan.order:
        c = STEPS[node.step].cost or {}
        if "by_config" in c:
            c = c["options"].get(node.config.get(c["by_config"]), {})
        if c.get("kind") == "paid_api":
            out.append(f"{node.id} ({node.step}: {c.get('basis', 'paid')})")
    return out


WORD = re.compile(r"[A-Za-zÀ-ÿ0-9']+")


def words(text: str) -> list[str]:
    return WORD.findall(text)


NUMBER = re.compile(r"(?<![\w.])\d{1,3}(?:[ ,.]\d{3})+(?![\w])|\d+(?:[.,]\d+)?")


def numbers(text: str) -> list[str]:
    """Numbers in a line, written the same way whatever the language's separators (1,822 = 1.822 = 1822)."""
    out = []
    for m in NUMBER.findall(text):
        s = m.replace(" ", "")
        if re.fullmatch(r"\d{1,3}(?:[,.]\d{3})+", s):
            s = re.sub(r"[,.]", "", s)
        else:
            s = s.replace(",", ".")
        out.append(s)
    return sorted(out)


def start_child(conn, store, ws, variant_id, *, actor, policy_context=None) -> str:
    """Start the variant's child production through the universal engine. Happens once per variant."""
    v = get(conn, variant_id)
    if v["child_production_id"] is not None:
        return str(v["child_production_id"])
    if v["status"] in ("approved", "rejected", "cancelled"):
        raise VariantError(f"the variant is {v['status']}")
    par = parent(conn, store, ws, v["parent_production_id"])           # still approved?
    drift = rights_drift(conn, v)
    if drift:
        raise VariantError("rights changed since this variant was planned: " + "; ".join(drift))
    pdef = conn.execute("select * from pipeline_definition where id = %s", (v["pipeline_id"],)).fetchone()
    paid = paid_steps(pdef["body"], v["params"])
    if paid:
        raise VariantError("this variant would use paid steps, and the spending cap is US$0: " + "; ".join(paid))
    if v["kind"] == "localisation":
        from . import localise
        if not v["script"]:
            raise VariantError("the translation is not complete, so there is nothing to render")
        checks = localise.translation_checks(conn, v, localise.current(conn, v["id"]), localise._params(par))
        crit = [f"{r[0]}" + (f" at {r[5]}" if r[5] else "") for r in checks if r[1] == "fail" and r[2] == "critical"]
        if crit:
            raise VariantError("the translation fails its checks: " + ", ".join(crit))
        why = localise.voice_problems(conn, v)
        if why:
            raise VariantError("the voice cannot be used: " + "; ".join(why))
    assets = None
    man = RC.artefact(conn, v["parent_production_id"], "input", "manifest")
    if man is not None:
        m = RC.read_json(store, ws, man)
        assets = {a["key"]: a["asset_id"] for a in m["assets"]}
    pid = engine.start(conn, store, ws, pipeline=pdef["name"], version=pdef["version"], title=v["title"], script=v["script"],
                       assets=assets, research=par["research"], params=v["params"], channel_id=v["channel_id"],
                       actor=actor, policy_context={"variant_id": str(v["id"]), **(policy_context or {})})
    conn.execute("update variant set child_production_id = %s, status = 'producing', status_reason = '' where id = %s",
                 (pid, v["id"]))
    log(conn, v["id"], "production_started", actor, production=str(pid), pipeline=f"{pdef['name']}@{pdef['version']}")
    return str(pid)


def set_status(conn, variant_id, status, actor, reason=""):
    v = get(conn, variant_id)
    if v["status"] == status and v["status_reason"] == reason:
        return
    conn.execute("update variant set status = %s, status_reason = %s where id = %s", (status, reason[:1000], variant_id))
    log(conn, variant_id, "status", actor, before=v["status"], after=status, reason=reason[:300])


def sync(conn, store, ws, variant_id, actor=PLACEHOLDER_ACTOR) -> dict:
    """Bring a variant's status in line with its child render and its review (never approves by itself)."""
    v = get(conn, variant_id)
    if v["status"] in ("approved", "rejected", "cancelled") or v["child_production_id"] is None:
        return dict(v)
    p = RC.production(conn, v["child_production_id"])
    if p["status"] in ("failed", "blocked"):
        set_status(conn, v["id"], "failed", actor, f"the render {p['status']}: {p['status_reason']}")
    elif p["status"] in ("running", "held"):
        set_status(conn, v["id"], "producing", actor, p["status_reason"])
    else:
        st = readiness.compute(conn, p["id"], store, ws)
        last = conn.execute("select decision from approval where subject_type = 'video' and subject_id = %s order by"
                            " created_at desc limit 1", (p["id"],)).fetchone()
        if last is not None and last["decision"] == "rejected":
            set_status(conn, v["id"], "rejected", actor, "rejected by a person")
        elif st["state"] == "approved":
            set_status(conn, v["id"], "approved", actor, "approved by a person after its own review")
        elif st["state"] == "rejected":
            set_status(conn, v["id"], "rejected", actor, "rejected by a person")
        else:
            set_status(conn, v["id"], "in_review", actor, st["state"].replace("_", " "))
    return dict(get(conn, variant_id))


def children(conn, parent_root) -> list[dict]:
    return conn.execute("select * from variant where parent_root_id = %s order by created_at", (parent_root,)).fetchall()


def _approval(conn, subject_type, subject_id, *, person, action, note, detail):
    d = ask(conn, action, ("person", person), subject_id=str(subject_id))
    conn.execute("insert into approval (workspace_id, subject_type, subject_id, decision, note, detail, author_kind,"
                 " author_ref, policy_decision_id) values (app_workspace(), %s, %s, 'approved', %s, %s, 'person', %s, %s)",
                 (subject_type, subject_id, note, Jsonb(_j(detail)), person, d.id))


def approve_title(conn, variant_id, *, person, note=""):
    """The variant's own title, approved by a person (it is not the parent's)."""
    v = get(conn, variant_id)
    _approval(conn, "variant_title", variant_id, person=person, action="variant.title.approve", note=note,
              detail={"title": v["title"]})
    log(conn, variant_id, "title_approved", ("person", person), title=v["title"])


def accept_check(conn, variant_id, check_id, *, person, reason):
    """A person accepts a major (never a critical) failure of one of the variant's own checks, with a reason."""
    if len(reason.strip()) < 10:
        raise VariantError("give a reason")
    run = conn.execute("select run from variant_check where variant_id = %s order by created_at desc limit 1",
                       (variant_id,)).fetchone()
    c = conn.execute("select * from variant_check where variant_id = %s and run = %s and check_id = %s",
                     (variant_id, run["run"] if run else None, check_id)).fetchone()
    if c is None:
        raise VariantError("no such check in the latest run")
    if c["severity"] == "critical":
        raise VariantError("a critical failure cannot be accepted; fix it")
    _approval(conn, "variant_check_accept", variant_id, person=person, action="variant.check.accept", note=reason,
              detail={"check": check_id, "run": str(run["run"])})
    log(conn, variant_id, "check_accepted", ("person", person), check=check_id, reason=reason[:300])
