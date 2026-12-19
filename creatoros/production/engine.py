"""The universal production engine (control plane side).

It runs any compiled pipeline. It is a reconciler: `advance()` looks at what is recorded, queues
what is ready, collects what has finished, and can be called again at any time; a crash between two
calls loses nothing because every fact lives in Postgres and every task is idempotent. Workers do
the work through the task broker and never see the database.

Caching: every node run has a cache key made of the step and its version, its settings, the content
hashes of its inputs, and (for nodes that run once per item) only the item fields the step declares
as mattering. A key seen before, whose files are still in storage, is reused instead of run. A
segment's item fields are its content key, which leaves out its position, so a change to one beat
re-renders that beat's segments and nothing else.

All functions run inside db.tenant().
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import uuid

from psycopg.types.json import Jsonb

from .. import audit, broker, finance, policy, storage
from . import pipeline as pl
from . import timeline as tlmod
from .registry import ARTEFACT_TYPES, STEPS, canon, digest, load_all

ACTOR = ("step", "production")
TASK_KIND = "production"
ALLOWED_BASES = {"own_work", "generated", "licensed", "cc0", "cc_by", "public_domain"}


class ProductionError(ValueError):
    pass


# -- pipeline definitions ------------------------------------------------------------------------

def save_pipeline(conn, defn: dict, *, actor: tuple[str, str]) -> dict:
    """Store a definition version after it compiles. A saved version can never be changed."""
    pl.compile(defn)
    h = pl.definition_hash(defn)
    old = conn.execute("select * from pipeline_definition where name = %s and version = %s",
                       (defn["name"], defn["version"])).fetchone()
    if old:
        if old["body_hash"] != h:
            raise ProductionError(f"{defn['name']} version {defn['version']} already exists with different content;"
                                  " save it as a new version")
        return old
    row = conn.execute("insert into pipeline_definition (workspace_id, name, version, body, body_hash, description,"
                       " author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s) returning *",
                       (defn["name"], defn["version"], Jsonb(defn), h, defn.get("description", ""), *actor)).fetchone()
    audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action="pipeline.saved", subject=defn["name"],
                 detail={"version": defn["version"], "hash": h})
    return row


def edit_pipeline(conn, name: str, change, *, actor) -> dict:
    """Make the next version of a pipeline from the latest one. `change` edits a copy of the body."""
    cur = conn.execute("select body from pipeline_definition where name = %s order by version desc limit 1",
                       (name,)).fetchone()
    if cur is None:
        raise ProductionError(f"no pipeline named {name}")
    body = json.loads(json.dumps(cur["body"]))
    change(body)
    body["version"] = cur["body"]["version"] + 1
    return save_pipeline(conn, body, actor=actor)


# -- asset and rights registry ----------------------------------------------------------------------

def register_asset(conn, store, ws, path: str, *, kind, title, source, rights_basis, source_ref="", creator="",
                   licence="", permitted_usage="", attribution="", restrictions="", expires_at=None,
                   verified_by=None, verified_note="", placeholder=False, actor=("person", "owner")) -> uuid.UUID:
    sha, _ = store.put_file(ws, path)
    storage.register(conn, store, ws, sha, actor=actor)
    meta = {}
    if kind == "video":
        meta["duration"] = _duration(path)
    row = conn.execute(
        "insert into asset (workspace_id, kind, title, sha256, source, source_ref, creator, rights_basis, licence,"
        " permitted_usage, attribution, restrictions, expires_at, verification, verified_by, verified_note,"
        " placeholder, meta, author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,"
        " %s, %s, %s, %s, %s, %s, %s, %s, %s) returning id",
        (kind, title, sha, source, source_ref, creator, rights_basis, licence, permitted_usage, attribution,
         restrictions, expires_at, "verified" if verified_by else "unverified", verified_by, verified_note,
         placeholder, Jsonb(meta), *actor)).fetchone()
    audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action="asset.registered", subject=str(row["id"]),
                 detail={"title": title, "basis": rights_basis, "sha": sha})
    return row["id"]


def verify_asset(conn, asset_id, *, by: str, decision: str, note: str) -> None:
    if decision not in ("verified", "rejected") or not note.strip():
        raise ProductionError("a rights decision needs 'verified' or 'rejected' and a written reason")
    conn.execute("update asset set verification = %s, verified_by = %s, verified_note = %s where id = %s",
                 (decision, by, note, asset_id))
    audit.append(conn, actor_kind="person", actor_ref=by, action=f"asset.{decision}", subject=str(asset_id),
                 detail={"note": note[:500]})


def rights_problems(a: dict) -> list[tuple[str, str]]:
    """(severity, reason) for one asset. Empty means its rights basis is sufficient."""
    out = []
    if a["verification"] == "rejected":
        out.append(("critical", "rights rejected"))
    elif a["rights_basis"] not in ALLOWED_BASES:
        out.append(("critical", f"rights basis '{a['rights_basis']}' is not sufficient for production"))
    elif a["verification"] != "verified":
        out.append(("critical", "rights not verified by a person"))
    if a["expires_at"] is not None and a["expires_at"].timestamp() < __import__("time").time():
        out.append(("critical", "licence expired"))
    if a["rights_basis"] == "cc_by" and not a["attribution"]:
        out.append(("critical", "CC BY needs an attribution text"))
    return out


def _duration(path) -> float:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                       capture_output=True, text=True)
    return round(float(r.stdout.strip() or 0), 3)


# -- productions -------------------------------------------------------------------------------------

def _put_bytes(conn, store, ws, data: bytes, name: str) -> tuple[str, int]:
    import tempfile
    d = tempfile.mkdtemp()
    p = os.path.join(d, name)
    with open(p, "wb") as f:
        f.write(data)
    sha, size = store.put_file(ws, p)
    storage.register(conn, store, ws, sha, actor=ACTOR)
    shutil.rmtree(d, ignore_errors=True)
    return sha, size


def _input_artefact(conn, store, ws, prod_id, name, atype, data: bytes, media_type) -> uuid.UUID:
    sha, size = _put_bytes(conn, store, ws, data, name)
    return conn.execute(
        "insert into artefact (workspace_id, production_id, type, sha256, size_bytes, media_type, node_id, slot,"
        " provenance, validation, author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, 'input', %s,"
        " %s, 'pass', %s, %s) returning id",
        (prod_id, atype, sha, size, media_type, name, Jsonb({"source": "production input"}), *ACTOR)).fetchone()["id"]


def start(conn, store, ws, *, pipeline: str, version: int | None = None, title: str, script: str,
          assets: dict[str, uuid.UUID] | None = None, research: dict | None = None, params: dict | None = None,
          channel_id=None, parent_id=None, actor=("person", "owner")) -> uuid.UUID:
    """Create a production. `assets` maps the script's asset keys to registered asset ids."""
    load_all()
    policy.enforce(conn, action="production.start", actor_kind=actor[0], actor_ref=actor[1],
                   context={"channel_id": channel_id, "pipeline": pipeline, "parent_id": parent_id})
    q = "select * from pipeline_definition where name = %s" + (" and version = %s" if version else "") + \
        " order by version desc limit 1"
    pdef = conn.execute(q, (pipeline, version) if version else (pipeline,)).fetchone()
    if pdef is None:
        raise ProductionError(f"no saved pipeline {pipeline}")
    plan = pl.compile(pdef["body"], params)          # refuses bad parameters before anything is made
    rows = []
    for key, aid in (assets or {}).items():
        a = conn.execute("select * from asset where id = %s", (aid,)).fetchone()
        if a is None:
            raise ProductionError(f"asset '{key}' is not in the registry")
        if a["verification"] == "rejected":
            raise ProductionError(f"asset '{key}' has rejected rights and cannot be used at all")
        rows.append((key, a))
    prod = conn.execute(
        "insert into production (workspace_id, channel_id, parent_id, title, pipeline_id, params, asset_ids,"
        " author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s, %s) returning id",
        (channel_id, parent_id, title, pdef["id"], Jsonb(plan.params), [a["id"] for _, a in rows], *actor)).fetchone()["id"]
    manifest = {"assets": [{"key": k, "asset_id": str(a["id"]), "sha": a["sha256"], "kind": a["kind"],
                            "title": a["title"], "duration": a["meta"].get("duration")} for k, a in rows]}
    manifest["files"] = sorted({x["sha"] for x in manifest["assets"]})
    inputs = {}
    for name, atype in plan.inputs.items():
        if atype == "script":
            inputs[name] = _input_artefact(conn, store, ws, prod, name, atype, script.encode(), "text/plain")
        elif atype == "asset_manifest":
            inputs[name] = _input_artefact(conn, store, ws, prod, name, atype, canon(manifest).encode(), "application/json")
        elif atype == "research":
            if research is None:
                raise ProductionError("this pipeline needs a research record")
            inputs[name] = _input_artefact(conn, store, ws, prod, name, atype, canon(research).encode(), "application/json")
        else:
            raise ProductionError(f"cannot supply pipeline input '{name}' of type {atype}")
    conn.execute("update production set inputs = %s where id = %s", (Jsonb({k: str(v) for k, v in inputs.items()}), prod))
    audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action="production.started", subject=str(prod),
                 detail={"pipeline": f"{pipeline}@{pdef['version']}", "title": title, "assets": len(rows)})
    return prod


def revise(conn, store, ws, parent_id, *, script: str | None = None, params: dict | None = None, actor=("person", "owner"),
           assets: dict | None = None):
    """A new revision of a production: same pipeline, changed script, parameters or (named) assets."""
    p = conn.execute("select p.*, d.name, d.version from production p join pipeline_definition d on d.id = p.pipeline_id"
                     " where p.id = %s", (parent_id,)).fetchone()
    old = {r["slot"]: r for r in conn.execute("select slot, sha256 from artefact where production_id = %s and node_id = 'input'",
                                               (parent_id,))}
    keys = {}
    if "manifest" in old:
        man = json.loads(_read(store, ws, old["manifest"]["sha256"]))
        keys = {a["key"]: uuid.UUID(a["asset_id"]) for a in man["assets"]}
    keys.update({k: uuid.UUID(str(v)) for k, v in (assets or {}).items()})
    research = json.loads(_read(store, ws, old["research"]["sha256"])) if "research" in old else None
    text = script if script is not None else _read(store, ws, old["script"]["sha256"]).decode()
    return start(conn, store, ws, pipeline=p["name"], version=p["version"], title=p["title"], script=text, assets=keys,
                 research=research, params={**p["params"], **(params or {})}, channel_id=p["channel_id"],
                 parent_id=parent_id, actor=actor)


def _read(store, ws, sha) -> bytes:
    with store.open(ws, sha) as f:
        return f.read()


# -- running ---------------------------------------------------------------------------------------

def _item_id(item, k):
    return str(item.get("id") or item.get("key") or k)


def _shas(obj, out=None):
    """Every file hash an item points at: 'sha' fields, 'media' values, 'files' lists."""
    out = set() if out is None else out
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == "sha" and isinstance(v, str):
                out.add(v)
            elif k == "media" and isinstance(v, dict):
                out.update(x for x in v.values() if isinstance(x, str))
            elif k == "files" and isinstance(v, list):
                out.update(x for x in v if isinstance(x, str))
            else:
                _shas(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _shas(v, out)
    return out


def _cost(spec, cfg) -> dict:
    c = spec.cost
    if "by_config" in c:
        c = c["options"][cfg[c["by_config"]]]
    return c


def advance(conn, store, ws, prod_id, *, link=None) -> dict:
    """Move a production forward as far as it can go right now. Safe to call any number of times."""
    load_all()
    prod = conn.execute("select p.*, d.body from production p join pipeline_definition d on d.id = p.pipeline_id"
                        " where p.id = %s", (prod_id,)).fetchone()
    if prod is None:
        raise ProductionError("no such production")
    if prod["status"] in ("done", "failed", "blocked"):
        return {"status": prod["status"]}
    if policy._stop_switch_engaged(conn, prod["channel_id"]):
        conn.execute("update production set status = 'held', status_reason = 'stop switch is on' where id = %s", (prod_id,))
        return {"status": "held"}
    if prod["status"] == "held":
        conn.execute("update production set status = 'running', status_reason = '' where id = %s", (prod_id,))
    plan = pl.compile(prod["body"], prod["params"])
    art = {}          # (node, slot) -> list of artefact rows in item order (or one)
    for r in conn.execute("select * from artefact where production_id = %s order by created_at", (prod_id,)):
        art.setdefault((r["node_id"], r["slot"]), []).append(r)
    runs = {(r["node_id"], r["item"]): r for r in conn.execute("select * from step_run where production_id = %s", (prod_id,))}
    stats = {"queued": 0, "reused": 0, "finished": 0, "waiting": 0}
    complete_nodes = set()

    for node in plan.order:
        spec = STEPS[node.step]
        # inputs ready?
        ready, inputs = True, {}
        for slot, (src, out) in node.inputs.items():
            if src == "input":
                aid = prod["inputs"].get(out)
                rows = [r for r in art.get(("input", out), []) if str(r["id"]) == aid]
                inputs[slot] = rows[0] if rows else None
                ready &= bool(rows)
            else:
                if src not in complete_nodes:
                    ready = False
                    break
                rows = art.get((src, out), [])
                inputs[slot] = rows if pl.is_list(plan_node(plan, src).outputs[out]) else (rows[0] if rows else None)
        if not ready:
            stats["waiting"] += 1
            continue
        # the items this node runs for
        if node.foreach:
            src_row = inputs[node.foreach["from"]]
            items = json.loads(_read(store, ws, src_row["sha256"]))[node.foreach["list"]]
            where = node.foreach.get("where", {})
            items = [it for it in items if all(it.get(k) == v for k, v in where.items())]
            todo = [(_item_id(it, k), it) for k, it in enumerate(items)]
        else:
            todo = [("", None)]
        all_done = True
        for item_id, item in todo:
            r = runs.get((node.id, item_id))
            if r is None:
                r = _dispatch(conn, store, ws, prod, node, spec, inputs, item_id, item, link)
                runs[(node.id, item_id)] = r
                stats["reused" if r["status"] == "reused" else "queued"] += 1
            if r["status"] == "queued":
                r = _collect(conn, store, ws, prod, node, spec, r) or r
                runs[(node.id, item_id)] = r
                if r["status"] == "done":
                    stats["finished"] += 1
            if r["status"] in ("failed", "refused"):
                reason = f"{node.id}{'/' + item_id if item_id else ''}: {r['error']}"
                status = "blocked" if (spec.on_failure == "block" or r["status"] == "refused") else "failed"
                conn.execute("update production set status = %s, status_reason = %s, finished_at = now() where id = %s",
                             (status, reason[:1000], prod_id))
                audit.append(conn, actor_kind=ACTOR[0], actor_ref=ACTOR[1], action=f"production.{status}",
                             subject=str(prod_id), detail={"reason": reason[:500]})
                return {"status": status, "reason": reason, **stats}
            all_done &= r["status"] in ("done", "reused")
        if all_done:
            complete_nodes.add(node.id)
            art_rows = conn.execute("select * from artefact where production_id = %s and node_id = %s", (prod_id, node.id)).fetchall()
            order = {iid: k for k, (iid, _) in enumerate(todo)}
            for slot in spec.outputs:
                art[(node.id, slot)] = sorted([a for a in art_rows if a["slot"] == slot], key=lambda a: order.get(a["item"], 0))
    if len(complete_nodes) == len(plan.order):
        return {"status": finish(conn, store, ws, prod_id, plan, art), **stats}
    return {"status": "running", **stats}


def plan_node(plan, node_id):
    return next(n for n in plan.order if n.id == node_id)


def _dispatch(conn, store, ws, prod, node, spec, inputs, item_id, item, link):
    """Reuse a cached result for this exact work, or queue it for a worker."""
    parts = {"step": spec.key(), "code": spec.code_hash, "config": node.config}
    if item is not None:
        parts["item"] = {k: item.get(k) for k in spec.item_fields}
        skip = node.foreach["from"]
    else:
        skip = None
    parts["inputs"] = {slot: ([a["sha256"] for a in v] if isinstance(v, list) else (v["sha256"] if v else None))
                       for slot, v in sorted(inputs.items()) if slot != skip}
    key = digest(parts)
    cost = _cost(spec, node.config)
    base = {"production_id": prod["id"], "node_id": node.id, "item": item_id, "step_id": spec.id,
            "step_version": spec.version, "cache_key": key}

    # 1. cached?
    prev = conn.execute("select * from artefact where cache_key = %s and production_id is not null order by created_at desc",
                        (key,)).fetchall()
    have = {}
    for a in prev:
        have.setdefault(a["slot"], a)
    if set(have) == set(spec.outputs) and all(store.exists(ws, a["sha256"]) for a in have.values()):
        src_run = conn.execute("select id from step_run where production_id = %s and node_id = %s and item = %s",
                               (have[next(iter(have))]["production_id"], have[next(iter(have))]["node_id"],
                                have[next(iter(have))]["item"])).fetchone()
        run = _insert_run(conn, base, "reused", reused_from=src_run["id"] if src_run else None,
                          cost={"actual_micros": 0, "actual_basis": "measured: reused, no work done"})
        for slot, a in have.items():
            _add_artefact(conn, prod["id"], node, slot, item_id, a["type"], a["sha256"], a["size_bytes"], a["media_type"],
                          {**a["meta"], "item": item_id} if item is not None else a["meta"], key,
                          {**a["provenance"], "reused_by": str(prod["id"])}, a["depends_on"], a["asset_id"])
        return run

    # 2. money: a paid step needs budget headroom first
    if cost["kind"] == "paid_api":
        est = finance.to_micros(cost["usd_per_run_estimate"])
        room = finance.headroom(conn, "USD")
        if est > room:
            return _insert_run(conn, base, "refused",
                               error=f"paid step refused: estimated US${cost['usd_per_run_estimate']} exceeds this month's"
                                     f" remaining budget of US${room / finance.MICROS:.2f}",
                               cost={"estimate_micros": est, "estimate_basis": cost["basis"]})
    # 3. queue it
    refs = {}
    for slot, v in inputs.items():
        if v is None:
            continue
        mk = lambda a: {"type": a["type"], "sha": a["sha256"], "meta": a["meta"]}  # noqa: E731
        refs[slot] = [mk(a) for a in v] if isinstance(v, list) else mk(v)
    files = set(_shas(item)) if item is not None else set()
    for slot, v in inputs.items():
        if v is None or isinstance(v, list) or slot == skip:
            continue
        if ARTEFACT_TYPES[v["type"]].media == "json":
            body = json.loads(_read(store, ws, v["sha256"]))
            if isinstance(body, dict) and isinstance(body.get("files"), list):
                files.update(body["files"])
    shas = files | {r["sha"] for r in refs.values() if isinstance(r, dict)} | \
        {x["sha"] for r in refs.values() if isinstance(r, list) for x in r}
    payload = {"step": spec.id, "version": spec.version, "code": spec.code_hash, "config": node.config, "item": item, "inputs": refs,
               "files": sorted(files), "production_id": str(prod["id"]), "node": node.id}
    if link is not None:
        payload["urls"] = {sha: link(sha) for sha in sorted(shas)}
    task = broker.enqueue(conn, kind=TASK_KIND, payload=payload, idempotency_key=f"prod:{prod['id']}:{node.id}:{item_id}:{key}",
                          needs=list(spec.resources.get("tags", ["cpu"])), max_attempts=spec.retry.get("max_attempts", 3),
                          actor=ACTOR, channel_id=prod["channel_id"])
    return _insert_run(conn, base, "queued", task_id=task,
                       cost={"estimate_micros": finance.to_micros(cost["usd_per_run_estimate"]), "estimate_basis": cost["basis"]})


def _insert_run(conn, base, status, *, task_id=None, reused_from=None, error=None, cost=None):
    return conn.execute(
        "insert into step_run (workspace_id, production_id, node_id, item, step_id, step_version, cache_key, status,"
        " task_id, reused_from, error, cost, finished_at, author_kind, author_ref) values (app_workspace(), %s, %s, %s,"
        " %s, %s, %s, %s, %s, %s, %s, %s, case when %s <> 'queued' then now() end, %s, %s) returning *",
        (base["production_id"], base["node_id"], base["item"], base["step_id"], base["step_version"], base["cache_key"],
         status, task_id, reused_from, error, Jsonb(cost or {}), status, *ACTOR)).fetchone()


def _add_artefact(conn, prod_id, node, slot, item, atype, sha, size, media_type, meta, key, prov, deps, asset_id=None):
    ver = conn.execute("select coalesce(max(version), 0) + 1 as v from artefact where production_id = %s and node_id = %s"
                       " and slot = %s and item = %s", (prod_id, node.id, slot, item)).fetchone()["v"]
    return conn.execute(
        "insert into artefact (workspace_id, production_id, type, version, sha256, size_bytes, media_type, node_id, slot,"
        " item, cache_key, meta, provenance, depends_on, asset_id, author_kind, author_ref) values (app_workspace(), %s,"
        " %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) returning *",
        (prod_id, atype, ver, sha, size, media_type, node.id, slot, item, key, Jsonb(meta), Jsonb(prov), deps, asset_id,
         *ACTOR)).fetchone()


def _collect(conn, store, ws, prod, node, spec, run):
    t = broker.status(conn, run["task_id"])
    if t is None or t["status"] in ("queued", "leased"):
        return None
    if t["status"] == "failed":
        return conn.execute("update step_run set status = 'failed', error = %s, finished_at = now() where id = %s returning *",
                            ((t["error"] or "failed")[:2000], run["id"])).fetchone()
    res = t["result"]
    inputs_ids = [str(x) for x in _input_ids(conn, prod["id"], node)]
    for slot, o in res["outputs"].items():
        if slot not in spec.outputs or o["type"] != pl.base_type(spec.outputs[slot]):
            return conn.execute("update step_run set status = 'failed', error = %s, finished_at = now() where id = %s"
                                " returning *", (f"worker returned an unregistered output {slot}", run["id"])).fetchone()
        try:
            storage.register(conn, store, ws, o["sha"], o["media_type"], actor=ACTOR)
        except storage.StorageError as e:
            return conn.execute("update step_run set status = 'failed', error = %s, finished_at = now() where id = %s"
                                " returning *", (f"output {slot} missing from storage: {e}", run["id"])).fetchone()
        meta = dict(o["meta"])
        if node.foreach:
            meta["item"] = run["item"]
        asset_id = None
        if o["type"] in ("generated_visual", "narration"):
            ph = bool(meta.get("placeholder"))
            asset_id = conn.execute(
                "insert into asset (workspace_id, kind, title, sha256, source, source_ref, creator, rights_basis,"
                " verification, verified_by, verified_note, placeholder, meta, author_kind, author_ref) values"
                " (app_workspace(), %s, %s, %s, 'generated', %s, 'CreatorOS', 'generated', 'verified', %s, %s, %s, %s, %s, %s)"
                " returning id",
                ("narration" if o["type"] == "narration" else "generated_visual", f"{node.id} {run['item']}".strip(),
                 o["sha"], f"step_run:{run['id']}", f"step:{spec.key()}",
                 "made by a registered step from recorded inputs" + ("; placeholder" if ph else ""), ph,
                 Jsonb({"provider": meta.get("provider")}), *ACTOR)).fetchone()["id"]
        _add_artefact(conn, prod["id"], node, slot, run["item"], o["type"], o["sha"], o["size"], o["media_type"], meta,
                      run["cache_key"], {"step": spec.id, "step_version": spec.version, "config_hash": digest(node.config),
                                         "inputs": inputs_ids, "task_id": str(run["task_id"]), "step_run": str(run["id"])},
                      inputs_ids, asset_id)
    m = res.get("metrics", {})
    cost = dict(run["cost"])
    cost.update({"actual_micros": 0, "actual_basis": "measured: ran on own or local hardware, no provider charge"})
    return conn.execute("update step_run set status = 'done', wall_ms = %s, cpu_ms = %s, output_bytes = %s, cost = %s,"
                        " worker_ref = %s, finished_at = now() where id = %s returning *",
                        (m.get("wall_ms"), m.get("cpu_ms"), m.get("output_bytes"), Jsonb(cost), res.get("worker"),
                         run["id"])).fetchone()


def _input_ids(conn, prod_id, node):
    ids = []
    for src, out in node.inputs.values():
        ids += [r["id"] for r in conn.execute("select id from artefact where production_id = %s and node_id = %s and slot = %s",
                                              (prod_id, src, out))]
    return ids


# -- finishing: control-plane checks and readiness ---------------------------------------------------

def finish(conn, store, ws, prod_id, plan, art) -> str:
    """Record every check, decide readiness. A critical failure can never be overruled."""
    prod = conn.execute("select * from production where id = %s", (prod_id,)).fetchone()
    video = (art.get(("assemble", "video")) or [None])[0]
    report = (art.get(("qc", "report")) or [None])[0]
    plan_row = (art.get(("timeline", "plan")) or [None])[0]
    tl_row = (art.get(("timeline", "timeline")) or [None])[0]
    results = []

    def add(cid, source, ok, sev, where, evidence, repair=""):
        results.append(dict(check_id=cid, source=source, result="pass" if ok else "fail", severity=sev,
                            location=where, evidence=evidence, repair="" if ok else repair))
    if report is not None:
        for c in json.loads(_read(store, ws, report["sha256"]))["checks"]:
            add(c["check"], "signal", c["result"] == "pass", c["severity"], c["where"], c["evidence"], c["repair"])
    else:
        add("signal_checks_ran", "pipeline", False, "critical", [], {}, "The pipeline has no qc node; add qc.signal")
    rplan = json.loads(_read(store, ws, plan_row["sha256"])) if plan_row else None
    if rplan and tl_row:
        known = {s for s in rplan["files"] if store.exists(ws, s)}
        durs = {r["sha256"]: float(r["meta"]["duration"]) for r in conn.execute(
            "select sha256, meta from asset where kind = 'video' and meta ? 'duration'")}
        probs = tlmod.validate(_read(store, ws, tl_row["sha256"]).decode(), rplan, known, durs)
        add("timeline_references", "timeline", not probs, "critical", [p.get("segment") or p.get("beat") for p in probs],
            {"problems": probs}, "Rebuild the timeline; a reference points at a missing file or outside its range")

    # rights: every asset the render actually uses
    used = set()
    if rplan:
        used |= {s["media"][k] for s in rplan["segments"] for k in s["media"]} | {a["sha"] for a in rplan["audio"]}
    rows = conn.execute("select * from asset where sha256 = any(%s) order by created_at desc", (list(used),)).fetchall()
    by_sha = {}
    for a in rows:
        by_sha.setdefault(a["sha256"], a)
    missing = sorted(s for s in used if s not in by_sha)
    bad, placeholders = [], []
    for sha, a in by_sha.items():
        for sev, why in rights_problems(a):
            bad.append({"asset": str(a["id"]), "title": a["title"], "basis": a["rights_basis"], "why": why, "severity": sev})
        if a["placeholder"]:
            placeholders.append(a["title"])
    add("rights_records", "rights", not missing and not bad, "critical",
        [{"asset": b["asset"], "title": b["title"]} for b in bad] + [{"file": m[:12]} for m in missing],
        {"assets_used": len(used), "problems": bad, "unregistered_files": missing},
        "Register the asset with its rights evidence and have a person verify it, or replace it")
    # provenance: every artefact made by a registered step from recorded inputs
    arts = conn.execute("select id, type, provenance from artefact where production_id = %s", (prod_id,)).fetchall()
    unprov = [str(a["id"]) for a in arts if a["provenance"].get("source") != "production input"
              and (a["provenance"].get("step") not in STEPS or "inputs" not in a["provenance"])]
    add("asset_provenance", "provenance", not unprov, "critical", [{"artefact": x} for x in unprov],
        {"artefacts": len(arts), "without_provenance": len(unprov)}, "Re-run the step that made it")
    add("placeholder_content", "rights", not placeholders, "major", [{"asset": t} for t in placeholders[:20]],
        {"placeholders": len(placeholders)}, "Replace placeholder voice or visuals with approved production providers")

    for r in results:
        conn.execute("insert into check_result (workspace_id, production_id, artefact_id, check_id, source, result,"
                     " severity, location, evidence, repair, author_kind, author_ref) values (app_workspace(), %s, %s, %s,"
                     " %s, %s, %s, %s, %s, %s, %s, %s)",
                     (prod_id, video["id"] if video else None, r["check_id"], r["source"], r["result"], r["severity"],
                      Jsonb(r["location"]), Jsonb(r["evidence"]), r["repair"], *ACTOR))
    crit = [r for r in results if r["result"] == "fail" and r["severity"] == "critical"]
    major = [r for r in results if r["result"] == "fail" and r["severity"] != "critical"]
    if crit or video is None:
        readiness = "blocked"
    elif major:
        readiness = "engineering_complete"
    else:
        readiness = "production_ready"
    reasons = [f"{r['check_id']}: {r['repair'] or 'failed'}" for r in crit + major]
    conn.execute("update production set status = 'done', readiness = %s, readiness_reasons = %s, final_artefact_id = %s,"
                 " finished_at = now() where id = %s", (readiness, Jsonb(reasons), video["id"] if video else None, prod_id))
    total = conn.execute("select coalesce(sum(wall_ms), 0) as w, coalesce(sum(cpu_ms), 0) as c from step_run where"
                         " production_id = %s and status = 'done'", (prod_id,)).fetchone()
    finance.record_cost(conn, provider="own_hardware", item=f"production {prod['title']}"[:200], amount_micros=0,
                        currency="USD", basis="measured", author_kind=ACTOR[0], author_ref=ACTOR[1],
                        channel_id=prod["channel_id"], run_ref=str(prod_id))
    audit.append(conn, actor_kind=ACTOR[0], actor_ref=ACTOR[1], action="production.finished", subject=str(prod_id),
                 detail={"readiness": readiness, "critical_failures": len(crit), "wall_ms": total["w"], "cpu_ms": total["c"]})
    return "done"


def cost_report(conn, prod_id) -> dict:
    rows = conn.execute("select node_id, step_id, status, wall_ms, cpu_ms, output_bytes, cost from step_run"
                        " where production_id = %s", (prod_id,)).fetchall()
    by = {}
    for r in rows:
        b = by.setdefault(r["node_id"], {"step": r["step_id"], "runs": 0, "reused": 0, "wall_ms": 0, "cpu_ms": 0,
                                         "output_bytes": 0, "estimate_micros": 0, "actual_micros": 0})
        b["runs" if r["status"] == "done" else "reused" if r["status"] == "reused" else "runs"] += 1
        for k in ("wall_ms", "cpu_ms", "output_bytes"):
            b[k] += r[k] or 0
        b["estimate_micros"] += r["cost"].get("estimate_micros", 0) if r["status"] == "done" else 0
        b["actual_micros"] += r["cost"].get("actual_micros", 0)
    tot = {k: sum(b[k] for b in by.values()) for k in ("wall_ms", "cpu_ms", "output_bytes", "estimate_micros", "actual_micros")}
    return {"nodes": by, "total": tot,
            "note": "actual = money charged (measured); estimate = what a paid provider would have charged (not spent)"}
