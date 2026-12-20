"""The pipeline editor: drafts, validation, dry runs, versions, activation, rollback and templates.

A pipeline is edited as a draft (one mutable working copy per pipeline, every edit logged). Saving turns
the draft into a new numbered version, but only if validation finds no critical error; there is no way
around that check. A saved version's body never changes. Which version runs is a separate, append-only
stream of state events (validated -> active -> archived), so rollback is an event that makes an earlier
version active again, and every production keeps the exact version it was started with.

Only registered steps and treatments can appear in a pipeline: the editor offers them from the
registries and validation refuses anything else, so the editor can never run arbitrary code.
"""
from __future__ import annotations

import copy
import json

from psycopg.types.json import Jsonb

from .. import audit, finance, policy
from . import pipeline as pl
from .registry import ARTEFACT_TYPES, STEPS, TREATMENTS, base_type, digest, is_list, is_optional, load_all

TEMPLATES = {          # template id -> built-in definition file (stored in the database as role 'template')
    "clip_commentary": "clip_commentary",
    "narrated_documentary": "narrated_documentary",
    "coded_explainer": "coded_explainer",
    "still_image_storytelling": "still_image_story",
    "capture_led": "capture_led",
    "character_animation": "character_animation",
    "hybrid_production": "hybrid_production",
}
REQUIRED_FINAL = ("video_render", "quality_report")   # every executable pipeline makes a video and checks it


class EditorError(ValueError):
    def __init__(self, msg, report=None):
        super().__init__(msg)
        self.report = report


def _ask(conn, action, actor, **ctx):
    policy.enforce(conn, action=action, actor_kind=actor[0], actor_ref=actor[1], context=ctx)


# -- states ------------------------------------------------------------------------------------------

def _events(conn, name):
    return conn.execute("select * from pipeline_state_event where name = %s order by created_at, id", (name,)).fetchall()


def active_version(conn, name) -> int | None:
    act = None
    for e in _events(conn, name):
        if e["state"] == "active":
            act = e["version"]
        elif e["state"] == "archived" and e["version"] == act:
            act = None
    return act


def version_state(conn, name, version) -> str:
    last = [e["state"] for e in _events(conn, name) if e["version"] == version]
    if last and last[-1] == "archived":
        return "archived"
    if active_version(conn, name) == version:
        return "active"
    return "validated"


def runnable_version(conn, name) -> int | None:
    act = active_version(conn, name)
    if act is not None:
        return act
    for r in conn.execute("select version from pipeline_definition where name = %s and role = 'pipeline' order by version desc",
                          (name,)):
        if version_state(conn, name, r["version"]) != "archived":
            return r["version"]
    return None


def versions(conn, name) -> list[dict]:
    rows = conn.execute("select name, version, body_hash, change_summary, validation, derived_from, author_kind, author_ref,"
                        " created_at from pipeline_definition where name = %s and role = 'pipeline' order by version", (name,)).fetchall()
    return [{**dict(r), "state": version_state(conn, name, r["version"])} for r in rows]


# -- templates ---------------------------------------------------------------------------------------

def seed_templates(conn, actor=("step", "templates")) -> list[str]:
    """Store every built-in template as an editable definition (role 'template'). Safe to run again."""
    out = []
    for tid, f in TEMPLATES.items():
        body = pl.load_builtin(f)
        body = {**body, "name": "tpl_" + tid, "version": 1}
        pl.compile(body)
        h = pl.definition_hash(body)
        old = conn.execute("select body_hash from pipeline_definition where name = %s and version = 1", (body["name"],)).fetchone()
        if old is None:
            conn.execute("insert into pipeline_definition (workspace_id, name, version, body, body_hash, description, role,"
                         " change_summary, validation, author_kind, author_ref) values (app_workspace(), %s, 1, %s, %s, %s,"
                         " 'template', 'built-in template', %s, %s, %s)",
                         (body["name"], Jsonb(body), h, body.get("description", ""), Jsonb(validate(body)), *actor))
        out.append(tid)
    return out


def templates(conn) -> list[dict]:
    return [{"id": r["name"].removeprefix("tpl_"), "name": r["name"], "title": r["body"].get("title", r["name"]),
             "description": r["description"], "treatments": r["body"].get("treatments", []), "nodes": len(r["body"]["nodes"])}
            for r in conn.execute("select * from pipeline_definition where role = 'template' order by name")]


# -- drafts ------------------------------------------------------------------------------------------

def _log(conn, name, op, detail, body, actor):
    conn.execute("insert into pipeline_draft_event (workspace_id, name, op, detail, body_hash, author_kind, author_ref)"
                 " values (app_workspace(), %s, %s, %s, %s, %s, %s)", (name, op, Jsonb(detail), digest("draft", body), *actor))


def _new_draft(conn, name, body, *, actor, title="", base_version=None, derived_from=""):
    if not pl.re_name(name):
        raise EditorError("a pipeline name is lower case letters, digits and _ (2-61 characters), starting with a letter")
    if conn.execute("select 1 from pipeline_definition where name = %s", (name,)).fetchone() and base_version is None:
        raise EditorError(f"a pipeline named {name} already exists; open its draft instead")
    if conn.execute("select 1 from pipeline_draft where name = %s", (name,)).fetchone():
        raise EditorError(f"{name} already has a draft")
    body = copy.deepcopy(body)
    body["name"], body["version"] = name, (base_version or 0) + 1
    if title:
        body["title"] = title
    conn.execute("insert into pipeline_draft (workspace_id, name, title, body, base_version, derived_from, author_kind,"
                 " author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s)",
                 (name, body.get("title", title or name), Jsonb(body), base_version, derived_from, *actor))
    _log(conn, name, "create", {"from": derived_from}, body, actor)
    audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action="pipeline.draft_created", subject=name,
                 detail={"from": derived_from})
    return draft(conn, name)


def from_template(conn, template: str, name: str, *, actor, title="") -> dict:
    _ask(conn, "pipeline.edit", actor, pipeline=name)
    t = conn.execute("select * from pipeline_definition where name = %s and role = 'template'", ("tpl_" + template,)).fetchone()
    if t is None:
        raise EditorError(f"no template {template}")
    return _new_draft(conn, name, t["body"], actor=actor, title=title or t["body"].get("title", ""), derived_from=f"tpl_{template}@1")


def copy_pipeline(conn, source: str, name: str, *, actor, version: int | None = None, title="") -> dict:
    _ask(conn, "pipeline.edit", actor, pipeline=name)
    v = version or runnable_version(conn, source)
    src = conn.execute("select * from pipeline_definition where name = %s and version = %s", (source, v)).fetchone()
    if src is None:
        raise EditorError(f"no saved pipeline {source} version {v}")
    return _new_draft(conn, name, src["body"], actor=actor, title=title or f"Copy of {src['body'].get('title', source)}",
                      derived_from=f"{source}@{v}")


def open_draft(conn, name: str, *, actor, version: int | None = None) -> dict:
    """Start editing an existing pipeline: the draft begins from the active (or given) version."""
    d = conn.execute("select * from pipeline_draft where name = %s", (name,)).fetchone()
    if d:
        return dict(d)
    _ask(conn, "pipeline.edit", actor, pipeline=name)
    v = version or runnable_version(conn, name)
    src = conn.execute("select * from pipeline_definition where name = %s and version = %s and role = 'pipeline'", (name, v)).fetchone()
    if src is None:
        raise EditorError(f"no saved pipeline {name}")
    top = conn.execute("select max(version) as v from pipeline_definition where name = %s", (name,)).fetchone()["v"]
    return _new_draft(conn, name, src["body"], actor=actor, base_version=top, derived_from=f"{name}@{v}")


def draft(conn, name) -> dict:
    d = conn.execute("select * from pipeline_draft where name = %s", (name,)).fetchone()
    if d is None:
        raise EditorError(f"{name} has no draft")
    return dict(d)


def discard_draft(conn, name, *, actor):
    _ask(conn, "pipeline.edit", actor, pipeline=name)
    d = draft(conn, name)
    _log(conn, name, "discard", {}, d["body"], actor)
    conn.execute("delete from pipeline_draft where name = %s", (name,))


def edit(conn, name: str, op: str, *, actor, **args) -> dict:
    """Apply one edit to the draft and return it with a fresh validation report. Edits never run anything."""
    _ask(conn, "pipeline.edit", actor, pipeline=name, op=op)
    d = draft(conn, name)
    body = copy.deepcopy(d["body"])
    nodes = body["nodes"]
    ids = [n["id"] for n in nodes]

    def node(i):
        for n in nodes:
            if n["id"] == i:
                return n
        raise EditorError(f"no step '{i}' in this pipeline")
    load_all()
    if op == "add_step":
        sid, nid = args["step"], args["node_id"]
        if sid not in STEPS:
            raise EditorError(f"'{sid}' is not a registered step; only registered steps can be added")
        if nid in ids or nid == "input" or not pl.re_node(nid):
            raise EditorError(f"step id '{nid}' is taken or not allowed")
        n = {"id": nid, "step": sid, "in": {}, "config": {}}
        if STEPS[sid].fan_out:
            n["foreach"] = {"from": args.get("foreach_from") or next(iter(STEPS[sid].inputs)), "list": STEPS[sid].fan_out}
        pos = args.get("position")
        nodes.insert(len(nodes) if pos is None else max(0, min(int(pos), len(nodes))), n)
    elif op == "remove_step":
        nid = args["node_id"]
        node(nid)
        users = [n["id"] for n in nodes if any((r if isinstance(r, str) else "").split(".")[0] == nid or
                                               (isinstance(r, list) and any(x.split(".")[0] == nid for x in r))
                                               for r in n.get("in", {}).values())]
        if users and not args.get("disconnect", False):
            raise EditorError(f"'{nid}' feeds {users}; disconnect them first (or remove with disconnect)")
        body["nodes"] = nodes = [n for n in nodes if n["id"] != nid]
        for n in nodes:
            for slot, r in list(n.get("in", {}).items()):
                if isinstance(r, list):
                    n["in"][slot] = [x for x in r if x.split(".")[0] != nid]
                elif r.split(".")[0] == nid:
                    del n["in"][slot]
    elif op == "move_step":
        nid, pos = args["node_id"], int(args["position"])
        n = node(nid)
        nodes.remove(n)
        nodes.insert(max(0, min(pos, len(nodes))), n)
    elif op == "connect":
        n = node(args["node_id"])
        slot, src = args["slot"], args["source"]
        spec = STEPS.get(n["step"])
        if spec and slot not in spec.inputs:
            raise EditorError(f"step {n['step']} has no input '{slot}'")
        if args.get("append") and spec and is_list(spec.inputs[slot]):
            cur = n.setdefault("in", {}).get(slot)
            cur = [] if cur is None else (cur if isinstance(cur, list) else [cur])
            n["in"][slot] = cur + [src]
        else:
            n.setdefault("in", {})[slot] = src
    elif op == "disconnect":
        n = node(args["node_id"])
        n.get("in", {}).pop(args["slot"], None)
    elif op == "configure":
        n = node(args["node_id"])
        if args.get("value", None) is None and args.get("unset"):
            n.get("config", {}).pop(args["key"], None)
        else:
            n.setdefault("config", {})[args["key"]] = args["value"]
    elif op == "set_foreach":
        n = node(args["node_id"])
        if args.get("foreach") is None:
            n.pop("foreach", None)
        else:
            n["foreach"] = args["foreach"]
    elif op == "set_condition":
        n = node(args["node_id"])
        if args.get("when") is None:
            n.pop("when", None)
        else:
            n["when"] = args["when"]
    elif op == "set_param":
        if args.get("unset"):
            body.setdefault("params", {}).pop(args["key"], None)
        else:
            body.setdefault("params", {})[args["key"]] = args["value"]
    elif op == "add_treatment":
        if args["treatment"] not in TREATMENTS:
            raise EditorError(f"'{args['treatment']}' is not a registered treatment")
        if args["treatment"] not in body.setdefault("treatments", []):
            body["treatments"].append(args["treatment"])
    elif op == "remove_treatment":
        body["treatments"] = [t for t in body.get("treatments", []) if t != args["treatment"]]
    elif op == "set_input":
        if args.get("type") is None:
            body["inputs"].pop(args["input_name"], None)
        else:
            body["inputs"][args["input_name"]] = args["type"]
    elif op == "rename":
        body["title"] = str(args["title"])[:120]
        conn.execute("update pipeline_draft set title = %s where name = %s", (body["title"], name))
    elif op == "describe":
        body["description"] = str(args["description"])[:2000]
    else:
        raise EditorError(f"unknown edit '{op}'")
    conn.execute("update pipeline_draft set body = %s, updated_at = now() where name = %s", (Jsonb(body), name))
    _log(conn, name, op, {k: v for k, v in args.items()}, body, actor)
    return {"draft": {**d, "body": body}, "validation": validate(body)}


# -- validation ---------------------------------------------------------------------------------------

def validate(body: dict, *, worker_tags: set | None = None) -> dict:
    """Every problem, attributed to a step where it can be. 'critical' errors block saving and running."""
    load_all()
    errors, warnings = [], []

    def err(code, msg, node=None):
        errors.append({"code": code, "message": msg, "node": node, "severity": "critical"})

    def warn(code, msg, node=None):
        warnings.append({"code": code, "message": msg, "node": node, "severity": "warning"})
    for k in ("name", "inputs", "nodes"):
        if k not in body:
            err("definition", f"the definition is missing '{k}'")
    if errors:
        return {"ok": False, "errors": errors, "warnings": warnings}
    params = body.get("params", {})
    inputs = body["inputs"]
    for nm, t in inputs.items():
        if base_type(t) not in ARTEFACT_TYPES:
            err("input_type", f"pipeline input '{nm}' has unknown type '{t}'")
    for t in body.get("treatments", []):
        if t not in TREATMENTS:
            err("treatment", f"treatment '{t}' is not registered")
    nodes = body["nodes"]
    ids = [n.get("id") for n in nodes]
    dup = {i for i in ids if ids.count(i) > 1}
    for i in dup:
        err("node_id", f"two steps share the id '{i}'", i)
    by = {n.get("id"): n for n in nodes}
    outputs = {}
    for n in nodes:
        i, spec = n.get("id"), STEPS.get(n.get("step", ""))
        if spec is None:
            err("step_registration", f"'{n.get('step')}' is not a registered step", i)
            continue
        fe = n.get("foreach")
        outputs[i] = {k: (base_type(v) + "[]" if fe else v) for k, v in spec.outputs.items()}
        try:
            spec.check_config(pl._params_into(n.get("config", {}), params))
        except ValueError as e:
            err("config", str(e).replace(f"{spec.id}: ", ""), i)
        if bool(fe) != bool(spec.fan_out):
            err("foreach", f"{spec.id} {'runs once per item and needs' if spec.fan_out else 'cannot take'} a 'for each'", i)
        elif fe and (fe.get("from") not in spec.inputs or fe.get("list") != spec.fan_out):
            err("foreach", f"'for each' must read list '{spec.fan_out}' from one of its inputs", i)
        if n.get("when") is not None:
            w = n["when"]
            if not isinstance(w, dict) or set(w) != {"param", "equals"}:
                err("condition", "a condition needs exactly 'param' and 'equals'", i)
            elif w["param"] not in params:
                err("condition", f"condition uses unknown parameter '{w['param']}'", i)
        for slot in set(n.get("in", {})) - set(spec.inputs):
            err("input_slot", f"{spec.id} has no input '{slot}'", i)
    # connections and types
    for n in nodes:
        i, spec = n.get("id"), STEPS.get(n.get("step", ""))
        if spec is None:
            continue
        for slot, want in spec.inputs.items():
            ref = n.get("in", {}).get(slot)
            if ref in (None, []):
                if not is_optional(want):
                    err("missing_input", f"required input '{slot}' ({base_type(want)}) is not connected", i)
                continue
            refs = ref if isinstance(ref, list) else [ref]
            if isinstance(ref, list) and not is_list(want):
                err("connection", f"input '{slot}' takes one {base_type(want)}; it cannot join several sources", i)
            for r in refs:
                if not isinstance(r, str) or "." not in r:
                    err("connection", f"input '{slot}' must point at 'step.output' or 'input.name'", i)
                    continue
                src, _, out = r.partition(".")
                if src == "input":
                    have = inputs.get(out)
                    if have is None:
                        err("connection", f"input '{slot}' points at pipeline input '{out}', which does not exist", i)
                        continue
                elif src in by:
                    if src not in outputs:
                        continue
                    have = outputs[src].get(out)
                    if have is None:
                        err("connection", f"input '{slot}' points at '{src}.{out}', but {src} has no output '{out}'", i)
                        continue
                else:
                    err("connection", f"input '{slot}' points at unknown step '{src}'", i)
                    continue
                if base_type(have) != base_type(want):
                    err("type", f"input '{slot}' wants {base_type(want)} but '{r}' gives {base_type(have)}", i)
                elif is_list(have) and not is_list(want):
                    err("type", f"input '{slot}' takes one {base_type(want)} but '{r}' is a list", i)
                elif is_list(want) and not is_list(have):
                    err("type", f"input '{slot}' takes a list but '{r}' is a single {base_type(have)}", i)
    # incompatible steps: a step built against particular producers should be fed by at least one of them
    for n in nodes:
        spec = STEPS.get(n.get("step", ""))
        if spec and spec.compatible_with:
            srcs = {by[r.split(".")[0]]["step"] for r in _flat(n.get("in", {})) if isinstance(r, str)
                    and r.split(".")[0] in by and by[r.split(".")[0]].get("step") in STEPS}
            if not srcs & set(spec.compatible_with):
                err("compatibility", f"{spec.id} only works on the output of {list(spec.compatible_with)}; none feeds it",
                    n.get("id"))
    # cycles
    graph = {n.get("id"): {(r if isinstance(r, str) else "").split(".")[0] for r in _flat(n.get("in", {}))} - {"input", ""}
             for n in nodes}
    state = {}

    def visit(i, path):
        if state.get(i) == "done" or i not in graph:
            return None
        if state.get(i) == "busy":
            return path + [i]
        state[i] = "busy"
        for s in sorted(graph[i]):
            c = visit(s, path + [i])
            if c:
                return c
        state[i] = "done"
        return None
    for i in graph:
        c = visit(i, [])
        if c:
            start = c.index(c[-1])
            err("cycle", "dependency cycle: " + " -> ".join(reversed(c[start:])), c[-1])
            break
    # list order follows dependencies (a warning: the engine orders by dependency anyway)
    pos = {n.get("id"): k for k, n in enumerate(nodes)}
    for i, srcs in graph.items():
        for s in srcs:
            if s in pos and pos[s] > pos[i]:
                warn("order", f"'{i}' is listed before '{s}', which it depends on", i)
    # treatments: each listed method needs the step that makes its media, wired into the timeline
    from .steps_methods import PRODUCERS
    steps_used = {n.get("step") for n in nodes}
    for t in body.get("treatments", []):
        if t in PRODUCERS and PRODUCERS[t] not in steps_used:
            err("treatment_support", f"treatment '{t}' needs a '{PRODUCERS[t]}' step; this pipeline has none")
        tr = TREATMENTS.get(t)
        if tr and tr.rights == "asset_rights" and "asset_manifest" not in {base_type(x) for x in inputs.values()}:
            err("rights", f"treatment '{t}' uses outside media, so the pipeline needs an asset_manifest input (the rights registry)")
    # outputs: a video, and the signal checks run on it
    made = {base_type(t) for o in outputs.values() for t in o.values()}
    for need in REQUIRED_FINAL:
        if need not in made:
            err("required_step", {"video_render": "the pipeline never assembles a video (add video.assemble)",
                                  "quality_report": "the video is never checked (add qc.signal); checks cannot be left out"}[need])
    for n in nodes:
        if n.get("step") == "qc.signal" and n.get("when") is not None:
            err("required_step", "the signal checks cannot be made conditional", n.get("id"))
        if n.get("step") == "video.assemble" and n.get("when") is not None:
            err("required_step", "assembling the video cannot be made conditional", n.get("id"))
    # resources and money
    for n in nodes:
        spec = STEPS.get(n.get("step", ""))
        if spec is None:
            continue
        tags = set(spec.resources.get("tags", []))
        if worker_tags is not None and not tags <= worker_tags:
            warn("resources", f"no registered worker offers {sorted(tags - worker_tags)}", n.get("id"))
        if spec.resources.get("gpu"):
            warn("resources", f"{spec.id} needs a GPU worker", n.get("id"))
        try:
            cfg = spec.check_config(pl._params_into(n.get("config", {}), params))
        except ValueError:
            continue
        c = spec.cost
        if "by_config" in c:
            c = c["options"].get(cfg.get(c["by_config"]), c)
        if c.get("kind") == "paid_api":
            warn("cost", f"{spec.id} uses a paid provider ({c.get('basis')}); it is refused while the budget does not cover it",
                 n.get("id"))
    # unused outputs (dead steps)
    used = {(r if isinstance(r, str) else "").split(".")[0] for n in nodes for r in _flat(n.get("in", {}))}
    for n in nodes:
        spec = STEPS.get(n.get("step", ""))
        if spec and n.get("id") not in used and not set(map(base_type, spec.outputs.values())) & set(REQUIRED_FINAL):
            warn("unused", f"nothing uses the output of '{n.get('id')}'", n.get("id"))
    # last line of defence: the compiler itself
    if not errors:
        try:
            pl.compile(body)
        except pl.PipelineError as e:
            err("compiler", str(e))
    return {"ok": not errors, "errors": errors, "warnings": warnings}


def _flat(ins: dict):
    for r in ins.values():
        if isinstance(r, list):
            yield from r
        else:
            yield r


# -- dry run ------------------------------------------------------------------------------------------

def dry_run(body: dict, *, params: dict | None = None, script: str | None = None) -> dict:
    """Plan without running: the order steps would run in, how many times each runs (counted from a sample
    script when one is given), switched-off steps, worker needs, and estimated time and cost. Nothing is
    rendered, queued or charged."""
    rep = validate(body)
    if not rep["ok"]:
        return {"ok": False, "validation": rep, "steps": []}
    plan = pl.compile(body, params)
    counts = {}
    beats = None
    if script is not None:
        from .steps_common import parse_script
        parse = next((n for n in plan.order if n.step == "script.parse"), None)
        beats = parse_script(script, parse.config["default_narration"] if parse else "title_card")
    active = {n.id for n in plan.order}
    steps, total_s, est = [], 0.0, 0
    for n in plan.order:
        spec = STEPS[n.step]
        runs = 1
        if n.foreach:
            if beats is not None and n.foreach["list"] in ("beats", "narration_items"):
                items = beats[n.foreach["list"]]
                where = n.foreach.get("where", {})
                runs = sum(all(it.get(k) == v for k, v in where.items()) for it in items)
            else:
                runs = None          # known only once the source exists (segments, manifest assets)
        c = spec.cost
        if "by_config" in c:
            c = c["options"][n.config[c["by_config"]]]
        secs = spec.expected_runtime_s * (runs if runs is not None else 1)
        total_s += secs
        if c.get("kind") == "paid_api" and c.get("usd_per_run_estimate"):
            est += finance.to_micros(c["usd_per_run_estimate"]) * (runs or 1)
        steps.append({"node": n.id, "step": spec.key(), "after": sorted(s for s in n.sources() if s != "input"),
                      "runs": runs, "for_each": n.foreach, "worker_needs": spec.resources.get("tags", []),
                      "estimated_seconds": round(secs, 1), "cost_kind": c.get("kind"),
                      "cost_estimate": c.get("usd_per_run_estimate"), "cost_basis": c.get("basis")})
    skipped = [n["id"] for n in body["nodes"] if n["id"] not in active]
    return {"ok": True, "validation": rep, "pipeline": plan.name, "plan_hash": plan.hash, "params": plan.params,
            "steps": steps, "skipped_by_condition": skipped, "beats": len(beats["beats"]) if beats else None,
            "estimated_seconds": round(total_s, 1), "estimated_paid_usd": est / finance.MICROS,
            "note": "dry run: nothing was rendered, queued or charged; times are the steps' own rough estimates"}


# -- versions -----------------------------------------------------------------------------------------

def save_version(conn, name: str, *, summary: str, actor) -> dict:
    """Validate the draft and store it as the next version. Critical errors refuse the save, always."""
    _ask(conn, "pipeline.save", actor, pipeline=name)
    d = draft(conn, name)
    if not summary or len(summary.strip()) < 3:
        raise EditorError("say what changed (a change summary is required)")
    body = copy.deepcopy(d["body"])
    top = conn.execute("select max(version) as v from pipeline_definition where name = %s", (name,)).fetchone()["v"] or 0
    body["version"] = top + 1
    rep = validate(body)
    if not rep["ok"]:
        raise EditorError(f"{len(rep['errors'])} critical problem(s); the pipeline was not saved", rep)
    h = pl.definition_hash(body)
    row = conn.execute("insert into pipeline_definition (workspace_id, name, version, body, body_hash, description, role,"
                       " change_summary, validation, derived_from, author_kind, author_ref) values (app_workspace(), %s, %s,"
                       " %s, %s, %s, 'pipeline', %s, %s, %s, %s, %s) returning *",
                       (name, body["version"], Jsonb(body), h, body.get("description", ""), summary.strip(), Jsonb(rep),
                        d["derived_from"], *actor)).fetchone()
    conn.execute("insert into pipeline_state_event (workspace_id, name, version, state, reason, author_kind, author_ref)"
                 " values (app_workspace(), %s, %s, 'validated', %s, %s, %s)", (name, body["version"], summary.strip(), *actor))
    conn.execute("update pipeline_draft set base_version = %s, body = %s, updated_at = now() where name = %s",
                 (body["version"], Jsonb({**body, "version": body["version"] + 1}), name))
    _log(conn, name, "save", {"version": body["version"], "summary": summary.strip()}, body, actor)
    audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action="pipeline.version_saved", subject=name,
                 detail={"version": body["version"], "hash": h, "warnings": len(rep["warnings"])})
    return dict(row)


def _state(conn, name, version, state, reason, actor):
    if conn.execute("select 1 from pipeline_definition where name = %s and version = %s and role = 'pipeline'",
                    (name, version)).fetchone() is None:
        raise EditorError(f"no saved pipeline {name} version {version}")
    conn.execute("insert into pipeline_state_event (workspace_id, name, version, state, reason, author_kind, author_ref)"
                 " values (app_workspace(), %s, %s, %s, %s, %s, %s)", (name, version, state, reason, *actor))
    audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action=f"pipeline.{state}", subject=name,
                 detail={"version": version, "reason": reason})


def activate(conn, name, version, *, actor, reason=""):
    _ask(conn, "pipeline.activate", actor, pipeline=name)
    if version_state(conn, name, version) == "archived":
        raise EditorError(f"version {version} is archived; restore it first")
    _state(conn, name, version, "active", reason or "made active", actor)


def rollback(conn, name, version, *, actor, reason=""):
    """Make an earlier version active again. Nothing is deleted or rewritten; later versions stay saved."""
    _ask(conn, "pipeline.activate", actor, pipeline=name)
    cur = active_version(conn, name)
    if cur is not None and version >= cur:
        raise EditorError(f"roll back to a version before the active one ({cur})")
    if version_state(conn, name, version) == "archived":
        _state(conn, name, version, "validated", "restored from the archive for a rollback", actor)
    _state(conn, name, version, "active", reason or f"rolled back from version {cur}", actor)


def archive(conn, name, version, *, actor, reason=""):
    _ask(conn, "pipeline.archive", actor, pipeline=name)
    if active_version(conn, name) == version:
        raise EditorError("this is the active version; make another version active before archiving it")
    _state(conn, name, version, "archived", reason or "archived", actor)


def restore(conn, name, version, *, actor, reason=""):
    _ask(conn, "pipeline.archive", actor, pipeline=name)
    _state(conn, name, version, "validated", reason or "restored from the archive", actor)


def restore_to_draft(conn, name, version, *, actor):
    """Put an old version's definition back into the draft, to build the next version from it."""
    _ask(conn, "pipeline.edit", actor, pipeline=name)
    src = conn.execute("select body from pipeline_definition where name = %s and version = %s", (name, version)).fetchone()
    if src is None:
        raise EditorError(f"no saved pipeline {name} version {version}")
    d = open_draft(conn, name, actor=actor)
    top = conn.execute("select max(version) as v from pipeline_definition where name = %s", (name,)).fetchone()["v"]
    body = {**copy.deepcopy(src["body"]), "version": top + 1}
    conn.execute("update pipeline_draft set body = %s, updated_at = now() where name = %s", (Jsonb(body), name))
    _log(conn, name, "restore_to_draft", {"version": version}, body, actor)
    return {**d, "body": body}


def diff(a: dict, b: dict) -> dict:
    """What changed from definition a to definition b, step by step."""
    na, nb = {n["id"]: n for n in a.get("nodes", [])}, {n["id"]: n for n in b.get("nodes", [])}
    changed = []
    for i in sorted(set(na) & set(nb)):
        fields = [f for f in ("step", "in", "config", "foreach", "when") if na[i].get(f) != nb[i].get(f)]
        if fields:
            changed.append({"node": i, "fields": fields, "before": {f: na[i].get(f) for f in fields},
                            "after": {f: nb[i].get(f) for f in fields}})
    order_a = [i for i in [n["id"] for n in a.get("nodes", [])] if i in nb]
    order_b = [i for i in [n["id"] for n in b.get("nodes", [])] if i in na]
    return {"added": sorted(set(nb) - set(na)), "removed": sorted(set(na) - set(nb)), "changed": changed,
            "reordered": order_a != order_b,
            "params": {k: [a.get("params", {}).get(k), b.get("params", {}).get(k)]
                       for k in set(a.get("params", {})) | set(b.get("params", {}))
                       if a.get("params", {}).get(k) != b.get("params", {}).get(k)},
            "treatments": {"added": sorted(set(b.get("treatments", [])) - set(a.get("treatments", []))),
                           "removed": sorted(set(a.get("treatments", [])) - set(b.get("treatments", [])))},
            "inputs": {k: [a.get("inputs", {}).get(k), b.get("inputs", {}).get(k)]
                       for k in set(a.get("inputs", {})) | set(b.get("inputs", {}))
                       if a.get("inputs", {}).get(k) != b.get("inputs", {}).get(k)}}


def compare(conn, name, va, vb) -> dict:
    a = conn.execute("select body from pipeline_definition where name = %s and version = %s", (name, va)).fetchone()
    b = conn.execute("select body from pipeline_definition where name = %s and version = %s", (name, vb)).fetchone()
    if a is None or b is None:
        raise EditorError("both versions must exist")
    return diff(a["body"], b["body"])


def catalogue() -> dict:
    """What the editor may offer: registered steps, artefact types and treatments. Nothing else can be added."""
    load_all()
    return {"steps": [{"id": s.id, "version": s.version, "name": s.name, "description": s.description,
                       "inputs": s.inputs, "outputs": s.outputs, "fan_out": s.fan_out,
                       "config": {k: {"type": f.type.__name__, "default": f.default, "required": f.required,
                                      "choices": list(f.choices) if f.choices else None} for k, f in s.config.items()},
                       "worker_needs": s.resources.get("tags", []), "cost": s.cost} for s in STEPS.values()],
            "treatments": [{"id": t.id, "method": t.method, "timing": t.timing, "renderer": t.renderer, "rights": t.rights}
                           for t in TREATMENTS.values()],
            "types": sorted(ARTEFACT_TYPES)}


def history(conn, name) -> list[dict]:
    return [dict(r) for r in conn.execute("select op, detail, body_hash, author_kind, author_ref, created_at from"
                                          " pipeline_draft_event where name = %s order by created_at", (name,))]


__all__ = ["json"]
