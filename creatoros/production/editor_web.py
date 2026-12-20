"""The visual pipeline editor: pages and routes.

The page draws a pipeline as a graph (pipeline inputs on the left, each step a box, each connection an
arrow), colours each box by its validation result and, when a production is chosen, by its execution
status. Every button calls the same editor functions the API exposes, so the page can do nothing the
policy engine and the validator would not allow.
"""
from __future__ import annotations

import html
import json
import uuid

from fastapi import Depends, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

from .. import policy
from . import editor as ED
from . import pipeline as pl
from .registry import STEPS, load_all


class FromTemplate(BaseModel):
    template: str
    name: str
    title: str = ""


class CopyReq(BaseModel):
    name: str
    version: int | None = None
    title: str = ""


class EditReq(BaseModel):
    op: str
    args: dict = {}


class SaveReq(BaseModel):
    summary: str


class DryReq(BaseModel):
    version: int | None = None
    params: dict = {}
    script: str | None = None


class ReasonReq(BaseModel):
    reason: str = ""


def _j(x):
    return json.loads(json.dumps(x, default=str))


def mount(app, *, store, person, same_site_post):
    load_all()
    post = {"dependencies": [Depends(same_site_post)]}

    def who(p):
        conn, me = p
        return conn, ("person", str(me["user_id"]))

    def run(fn):
        try:
            return _j(fn())
        except policy.PolicyDenied as e:
            return JSONResponse({"detail": str(e), "outcome": e.decision.outcome}, status_code=403)
        except ED.EditorError as e:
            return JSONResponse({"detail": str(e), "validation": e.report}, status_code=422)
        except (pl.PipelineError, ValueError, KeyError) as e:
            return JSONResponse({"detail": str(e)}, status_code=422)

    @app.get("/api/v1/pipelines")
    def list_pipelines(p=Depends(person, scope="function")):
        conn, actor = who(p)
        return _j(summary(conn))

    @app.get("/api/v1/pipelines/catalogue")
    def catalogue(p=Depends(person, scope="function")):
        return _j(ED.catalogue())

    @app.get("/api/v1/pipelines/templates")
    def tpls(p=Depends(person, scope="function")):
        conn, actor = who(p)
        ED.seed_templates(conn)
        return _j(ED.templates(conn))

    @app.post("/api/v1/pipelines/from-template", **post)
    def from_template(body: FromTemplate, p=Depends(person, scope="function")):
        conn, actor = who(p)
        ED.seed_templates(conn)
        return run(lambda: ED.from_template(conn, body.template, body.name, actor=actor, title=body.title))

    @app.post("/api/v1/pipelines/{name}/copy", **post)
    def copy(name: str, body: CopyReq, p=Depends(person, scope="function")):
        conn, actor = who(p)
        return run(lambda: ED.copy_pipeline(conn, name, body.name, actor=actor, version=body.version, title=body.title))

    @app.post("/api/v1/pipelines/{name}/draft", **post)
    def open_draft(name: str, p=Depends(person, scope="function")):
        conn, actor = who(p)
        return run(lambda: ED.open_draft(conn, name, actor=actor))

    @app.get("/api/v1/pipelines/{name}/draft")
    def get_draft(name: str, p=Depends(person, scope="function")):
        conn, actor = who(p)
        return run(lambda: {"draft": ED.draft(conn, name), "validation": ED.validate(ED.draft(conn, name)["body"])})

    @app.post("/api/v1/pipelines/{name}/draft/edit", **post)
    def edit(name: str, body: EditReq, p=Depends(person, scope="function")):
        conn, actor = who(p)
        return run(lambda: ED.edit(conn, name, body.op, actor=actor, **body.args))

    @app.post("/api/v1/pipelines/{name}/draft/discard", **post)
    def discard(name: str, p=Depends(person, scope="function")):
        conn, actor = who(p)
        return run(lambda: ED.discard_draft(conn, name, actor=actor) or {"ok": True})

    @app.post("/api/v1/pipelines/{name}/dry-run", **post)
    def dry(name: str, body: DryReq, p=Depends(person, scope="function")):
        conn, actor = who(p)

        def go():
            if body.version:
                d = conn.execute("select body from pipeline_definition where name = %s and version = %s",
                                 (name, body.version)).fetchone()
                if d is None:
                    raise ED.EditorError("no such version")
                b = d["body"]
            else:
                b = ED.draft(conn, name)["body"]
            return ED.dry_run(b, params=body.params or None, script=body.script)
        return run(go)

    @app.post("/api/v1/pipelines/{name}/save", **post)
    def save(name: str, body: SaveReq, p=Depends(person, scope="function")):
        conn, actor = who(p)
        return run(lambda: ED.save_version(conn, name, summary=body.summary, actor=actor))

    @app.get("/api/v1/pipelines/{name}/versions")
    def versions(name: str, p=Depends(person, scope="function")):
        conn, actor = who(p)
        return _j({"versions": ED.versions(conn, name), "active": ED.active_version(conn, name)})

    @app.get("/api/v1/pipelines/{name}/compare")
    def compare(name: str, a: int, b: int, p=Depends(person, scope="function")):
        conn, actor = who(p)
        return run(lambda: ED.compare(conn, name, a, b))

    @app.post("/api/v1/pipelines/{name}/versions/{v}/{action}", **post)
    def state(name: str, v: int, action: str, body: ReasonReq, p=Depends(person, scope="function")):
        conn, actor = who(p)
        fn = {"activate": ED.activate, "rollback": ED.rollback, "archive": ED.archive, "restore": ED.restore}.get(action)
        if action == "restore-to-draft":
            return run(lambda: ED.restore_to_draft(conn, name, v, actor=actor))
        if fn is None:
            raise HTTPException(404, "unknown action")
        return run(lambda: fn(conn, name, v, actor=actor, reason=body.reason) or {"ok": True, "versions": ED.versions(conn, name)})

    @app.get("/api/v1/pipelines/{name}/status/{production_id}")
    def status(name: str, production_id: str, p=Depends(person, scope="function")):
        conn, actor = who(p)
        return _j(execution_status(conn, production_id))

    @app.get("/pipelines", response_class=HTMLResponse)
    def index(p=Depends(person, scope="function")):
        conn, actor = who(p)
        ED.seed_templates(conn)
        return HTMLResponse(render_index(conn))

    @app.get("/pipelines/{name}/edit", response_class=HTMLResponse)
    def page(name: str, production: str | None = None, version: int | None = None, p=Depends(person, scope="function")):
        conn, actor = who(p)
        return HTMLResponse(render_editor(conn, name, production=production, version=version))


# -- data for the page -------------------------------------------------------------------------------

def summary(conn) -> dict:
    names = [r["name"] for r in conn.execute("select distinct name from pipeline_definition where role = 'pipeline' order by name")]
    drafts = {r["name"]: r for r in conn.execute("select name, title, updated_at, derived_from from pipeline_draft")}
    out = []
    for n in sorted(set(names) | set(drafts)):
        vs = ED.versions(conn, n) if n in names else []
        out.append({"name": n, "title": (drafts[n]["title"] if n in drafts else (vs[-1] and vs[-1].get("name"))) or n,
                    "active": ED.active_version(conn, n) if vs else None, "versions": len(vs),
                    "states": {v["version"]: v["state"] for v in vs}, "draft": n in drafts})
    return {"pipelines": out}


def execution_status(conn, production_id) -> dict:
    try:
        pid = str(uuid.UUID(production_id))
    except ValueError:
        raise HTTPException(404, "no such production") from None
    p = conn.execute("select p.status, p.status_reason, d.name, d.version from production p join pipeline_definition d on"
                     " d.id = p.pipeline_id where p.id = %s", (pid,)).fetchone()
    if p is None:
        raise HTTPException(404, "no such production")
    nodes = {}
    for r in conn.execute("select node_id, status, error from step_run where production_id = %s", (pid,)):
        n = nodes.setdefault(r["node_id"], {"done": 0, "reused": 0, "queued": 0, "failed": 0, "refused": 0, "errors": []})
        n[r["status"]] += 1
        if r["error"]:
            n["errors"].append(r["error"][:200])
    for n in nodes.values():
        n["state"] = ("error" if n["failed"] or n["refused"] else "running" if n["queued"] else "done")
    return {"production": pid, "pipeline": f"{p['name']}@{p['version']}", "status": p["status"],
            "reason": p["status_reason"], "nodes": nodes}


def layout(body: dict) -> dict:
    """Columns by dependency depth (pipeline inputs in column 0), rows in definition order."""
    nodes = body.get("nodes", [])
    ids = {n["id"] for n in nodes}
    deps = {n["id"]: {r.split(".")[0] for r in ED._flat(n.get("in", {})) if isinstance(r, str)} & ids for n in nodes}
    depth = {}

    def d(i, seen=()):
        if i in depth:
            return depth[i]
        if i in seen:
            return 1                      # a cycle: drawn anyway, validation reports it
        depth[i] = 1 + max([d(s, seen + (i,)) for s in deps[i]] or [0])
        return depth[i]
    for n in nodes:
        d(n["id"])
    cols = {}
    for n in nodes:
        cols.setdefault(depth[n["id"]], []).append(n["id"])
    pos = {f"input.{k}": (0, r) for r, k in enumerate(body.get("inputs", {}))}
    for c, members in cols.items():
        for r, i in enumerate(members):
            pos[i] = (c, r)
    return pos


def e(x):
    return html.escape(str(x if x is not None else ""))


COLOURS = {"done": "#d8f0de", "running": "#fff2cc", "error": "#f6d3cf", None: "#ffffff"}


def svg_graph(body, rep, status=None) -> str:
    pos = layout(body)
    W, H, gx, gy = 170, 54, 210, 76
    bad = {x["node"] for x in rep["errors"] if x.get("node")}
    warned = {x["node"] for x in rep["warnings"] if x.get("node")}
    ncols = max([c for c, _ in pos.values()] or [0]) + 1
    nrows = max([r for _, r in pos.values()] or [0]) + 1
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{ncols * gx + 20}" height="{nrows * gy + 30}" '
           'style="background:#fbfaf7;border:1px solid #ddd">',
           '<defs><marker id="ar" viewBox="0 0 10 10" refX="10" refY="5" markerWidth="7" markerHeight="7" orient="auto">'
           '<path d="M0,0L10,5L0,10z" fill="#777"/></marker></defs>']

    def xy(k):
        c, r = pos[k]
        return 10 + c * gx, 15 + r * gy
    for n in body.get("nodes", []):
        for slot, r in n.get("in", {}).items():
            for ref in (r if isinstance(r, list) else [r]):
                if not isinstance(ref, str):
                    continue
                src = ref if ref.startswith("input.") else ref.split(".")[0]
                if src not in pos or n["id"] not in pos:
                    continue
                x1, y1 = xy(src)
                x2, y2 = xy(n["id"])
                x1, y1, y2 = x1 + W, y1 + H / 2, y2 + H / 2
                mx = (x1 + x2) / 2
                out.append(f'<path d="M{x1},{y1} C{mx},{y1} {mx},{y2} {x2},{y2}" fill="none" stroke="#999" '
                           f'stroke-width="1.3" marker-end="url(#ar)"><title>{e(ref)} -> {e(n["id"])}.{e(slot)}</title></path>')
    for k in body.get("inputs", {}):
        x, y = xy(f"input.{k}")
        out.append(f'<rect x="{x}" y="{y}" width="{W}" height="{H}" rx="27" fill="#eef3fb" stroke="#7a9cc6"/>'
                   f'<text x="{x + 12}" y="{y + 22}" font-size="13" font-weight="600">input: {e(k)}</text>'
                   f'<text x="{x + 12}" y="{y + 40}" font-size="11" fill="#555">{e(body["inputs"][k])}</text>')
    for n in body.get("nodes", []):
        if n["id"] not in pos:
            continue
        x, y = xy(n["id"])
        st = (status or {}).get(n["id"], {}).get("state")
        stroke = "#c0392b" if n["id"] in bad else ("#d68910" if n["id"] in warned else "#555")
        sw = 3 if n["id"] in bad or n["id"] in warned else 1.2
        dash = ' stroke-dasharray="5,3"' if n.get("when") else ""
        spec = STEPS.get(n.get("step", ""))
        sub = (spec.name if spec else "NOT REGISTERED") + (" · each" if n.get("foreach") else "")
        out.append(f'<g class="node" data-node="{e(n["id"])}" onclick="pick(\'{e(n["id"])}\')" style="cursor:pointer">'
                   f'<rect x="{x}" y="{y}" width="{W}" height="{H}" rx="6" fill="{COLOURS.get(st, "#fff")}" stroke="{stroke}"'
                   f' stroke-width="{sw}"{dash}/><text x="{x + 10}" y="{y + 21}" font-size="13" font-weight="600">{e(n["id"])}</text>'
                   f'<text x="{x + 10}" y="{y + 39}" font-size="10.5" fill="#555">{e(sub if len(sub) <= 28 else sub[:27] + "…")}'
                   f'<title>{e(sub)}</title></text></g>')
    out.append("</svg>")
    return "".join(out)


def render_index(conn) -> str:
    from .web import PAGE
    s = summary(conn)
    rows = "".join(f'<tr><td><a href="/pipelines/{e(x["name"])}/edit">{e(x["name"])}</a></td><td>{e(x["active"] or "—")}</td>'
                   f'<td>{x["versions"]}</td><td>{"yes" if x["draft"] else ""}</td>'
                   f'<td class=muted>{e(", ".join(f"v{k}: {v}" for k, v in x["states"].items()))}</td></tr>' for x in s["pipelines"])
    tp = "".join(f'<tr><td>{e(t["title"])}</td><td class=muted>{e(t["description"])}</td><td>{e(", ".join(t["treatments"]))}</td>'
                 f'<td><button onclick="fromTpl(\'{e(t["id"])}\')">Use</button></td></tr>' for t in ED.templates(conn))
    js = """<script>
async function api(path, body){const r=await fetch(path,{method:'POST',headers:{'X-Requested-With':'CreatorOS',
'Content-Type':'application/json'},body:JSON.stringify(body||{})});const j=await r.json();if(!r.ok){alert(j.detail||r.status);
throw j}return j}
async function fromTpl(t){const n=prompt('Name for the new pipeline (lower case, digits, _)');if(!n)return;
await api('/api/v1/pipelines/from-template',{template:t,name:n});location='/pipelines/'+n+'/edit'}
</script>"""
    body = (f"<h1>Pipelines</h1><table><tr><th>Pipeline</th><th>Active version</th><th>Versions</th><th>Draft</th><th>States</th>"
            f"</tr>{rows}</table><h2>Templates</h2><p class=muted>A template is an editable pipeline definition. Using one makes"
            f" a draft you can change, validate and save as a new pipeline.</p><table><tr><th>Template</th><th>What it makes</th>"
            f"<th>Treatments</th><th></th></tr>{tp}</table>{js}")
    return PAGE.format(title="Pipelines", body=body)


def render_editor(conn, name, *, production=None, version=None) -> str:
    from .web import PAGE
    d = conn.execute("select * from pipeline_draft where name = %s", (name,)).fetchone()
    if version is not None or d is None:
        v = version or ED.runnable_version(conn, name)
        row = conn.execute("select body from pipeline_definition where name = %s and version = %s", (name, v)).fetchone()
        if row is None:
            raise HTTPException(404, "no such pipeline")
        body, editable, label = row["body"], False, f"version {v} ({ED.version_state(conn, name, v)}) — read only"
    else:
        body, editable, label = d["body"], True, f"draft (next version {d['body'].get('version')})"
    rep = ED.validate(body)
    status = execution_status(conn, production)["nodes"] if production else None
    graph = svg_graph(body, rep, status)
    details = []
    for n in body.get("nodes", []):
        spec = STEPS.get(n.get("step", ""))
        st = (status or {}).get(n["id"])
        issues = [x for x in rep["errors"] + rep["warnings"] if x.get("node") == n["id"]]
        cfg = spec.config if spec else {}
        details.append(
            f'<div class="det" id="det-{e(n["id"])}" style="display:none"><h3>{e(n["id"])} — {e(spec.name if spec else n.get("step"))}</h3>'
            f'<p class=muted>{e(spec.description if spec else "This step is not registered and cannot run.")}</p>'
            f'<table><tr><th>Input</th><th>Type</th><th>Connected to</th></tr>' +
            "".join(f'<tr><td>{e(k)}</td><td>{e(t)}</td><td>{e(n.get("in", {}).get(k, "—"))}</td></tr>' for k, t in (spec.inputs if spec else {}).items()) +
            '</table><table><tr><th>Output</th><th>Type</th></tr>' +
            "".join(f'<tr><td>{e(k)}</td><td>{e(t)}</td></tr>' for k, t in (spec.outputs if spec else {}).items()) +
            '</table><table><tr><th>Setting</th><th>Value</th><th>Default</th><th>Allowed</th></tr>' +
            "".join(f'<tr><td>{e(k)}</td><td>{e(json.dumps(n.get("config", {}).get(k, "")))}</td><td>{e(f.default)}</td>'
                    f'<td>{e(", ".join(map(str, f.choices)) if f.choices else f.type.__name__)}</td></tr>' for k, f in cfg.items()) +
            "</table>" + (f'<p>For each: {e(n.get("foreach"))}</p>' if n.get("foreach") else "") +
            (f'<p>Only when: {e(n.get("when"))}</p>' if n.get("when") else "") +
            ("".join(f'<p class={"fail" if x["severity"] == "critical" else "muted"}>{e(x["severity"])}: {e(x["message"])}</p>'
                     for x in issues)) +
            (f'<p>Execution: {e(st)}</p>' if st else "") +
            (f'<p><button onclick="ed(\'remove_step\',{{node_id:\'{e(n["id"])}\',disconnect:true}})">Remove step</button> '
             f'<button onclick="move(\'{e(n["id"])}\')">Move to position…</button> '
             f'<button onclick="conf(\'{e(n["id"])}\')">Change a setting…</button> '
             f'<button onclick="conn_(\'{e(n["id"])}\')">Connect an input…</button> '
             f'<button onclick="cond(\'{e(n["id"])}\')">Condition…</button></p>' if editable else "") + "</div>")
    cat = ED.catalogue()
    opts = "".join(f'<option value="{e(s["id"])}">{e(s["id"])} — {e(s["name"])}</option>' for s in cat["steps"])
    topts = "".join(f'<option value="{e(t["id"])}">{e(t["id"])}</option>' for t in cat["treatments"])
    vs = ED.versions(conn, name)
    vrows = "".join(f'<tr><td><a href="?version={v["version"]}">v{v["version"]}</a></td><td>{e(v["state"])}</td><td>{e(v["change_summary"])}</td>'
                    f'<td class=muted>{e(v["author_ref"])[:12]} {e(str(v["created_at"])[:16])}</td><td>'
                    f'<button onclick="st({v["version"]},\'activate\')">Make active</button> '
                    f'<button onclick="st({v["version"]},\'rollback\')">Roll back to this</button> '
                    f'<button onclick="st({v["version"]},\'archive\')">Archive</button> '
                    f'<button onclick="st({v["version"]},\'restore\')">Restore</button> '
                    f'<button onclick="st({v["version"]},\'restore-to-draft\')">Copy into draft</button></td></tr>' for v in vs)
    errs = "".join(f'<li class=fail>{e(x["node"] or "pipeline")}: {e(x["message"])}</li>' for x in rep["errors"])
    warns = "".join(f'<li class=muted>{e(x["node"] or "pipeline")}: {e(x["message"])}</li>' for x in rep["warnings"])
    tools = (f'''<p><select id=step>{opts}</select> as <input id=nid size=10 placeholder="step id">
<button onclick="ed('add_step',{{step:step.value,node_id:nid.value}})">Add step</button>
&nbsp; <select id=tr>{topts}</select> <button onclick="ed('add_treatment',{{treatment:tr.value}})">Add treatment</button>
<button onclick="ed('remove_treatment',{{treatment:tr.value}})">Remove treatment</button>
&nbsp; <button onclick="ren()">Rename</button></p>
<p><input id=summ size=50 placeholder="What changed (required to save)"> <button onclick="save()">Save as new version</button>
<button onclick="if(confirm('Discard the draft?'))api(base+'/draft/discard').then(()=>location.reload())">Discard draft</button></p>'''
             if editable else
             f'<p><button onclick="api(base+\'/draft\').then(()=>location=\'/pipelines/{e(name)}/edit\')">Edit (open a draft)</button>'
             f' <button onclick="cp()">Copy as a new pipeline</button></p>')
    js = f"""<script>const base='/api/v1/pipelines/{e(name)}';
async function api(path, body){{const r=await fetch(path,{{method:'POST',headers:{{'X-Requested-With':'CreatorOS',
'Content-Type':'application/json'}},body:JSON.stringify(body||{{}})}});const j=await r.json();
if(!r.ok){{alert((j.detail||r.status)+(j.validation?'\\n'+j.validation.errors.map(x=>(x.node||'')+': '+x.message).join('\\n'):''));throw j}}return j}}
function pick(n){{document.querySelectorAll('.det').forEach(d=>d.style.display='none');const d=document.getElementById('det-'+n);if(d)d.style.display='block'}}
async function ed(op,args){{await api(base+'/draft/edit',{{op:op,args:args}});location.reload()}}
function move(n){{const p=prompt('New position (0 = first)');if(p!==null)ed('move_step',{{node_id:n,position:parseInt(p)}})}}
function conf(n){{const k=prompt('Setting name');if(!k)return;const v=prompt('Value as JSON (e.g. 24, "text", true, {{"param":"fps"}})');
if(v!==null)ed('configure',{{node_id:n,key:k,value:JSON.parse(v)}})}}
function conn_(n){{const s=prompt('Input slot');if(!s)return;const r=prompt('Source as step.output or input.name');if(r)ed('connect',{{node_id:n,slot:s,source:r}})}}
function cond(n){{const p=prompt('Run only when parameter… (empty to remove)');if(p===null)return;if(!p){{ed('set_condition',{{node_id:n,when:null}});return}}
const v=prompt('…equals (JSON)');ed('set_condition',{{node_id:n,when:{{param:p,equals:JSON.parse(v)}}}})}}
function ren(){{const t=prompt('New title');if(t)ed('rename',{{title:t}})}}
async function save(){{await api(base+'/save',{{summary:summ.value}});location.reload()}}
async function st(v,a){{const r=prompt('Reason');if(r===null)return;await api(base+'/versions/'+v+'/'+a,{{reason:r}});location.reload()}}
async function cp(){{const n=prompt('Name for the copy');if(n){{await api(base+'/copy',{{name:n}});location='/pipelines/'+n+'/edit'}}}}
async function dry(){{const j=await api(base+'/dry-run',{{script:dscript.value||null,version:{('null' if editable else (version or ED.runnable_version(conn, name)))}}});
dout.textContent=j.ok?j.steps.map(s=>s.node+'  '+s.step+'  runs '+(s.runs??'?')+'  ~'+s.estimated_seconds+'s  '+s.cost_kind).join('\\n')+
'\\nskipped: '+j.skipped_by_condition.join(', ')+'\\ntotal ~'+j.estimated_seconds+'s, paid US$'+j.estimated_paid_usd+'\\n'+j.note:
'not valid: '+j.validation.errors.map(x=>x.message).join('; ')}}
async function cmp(){{const r=await fetch(base+'/compare?a='+ca.value+'&b='+cb.value);cout.textContent=JSON.stringify(await r.json(),null,1)}}
</script>"""
    ok = '<b class=pass>valid</b>' if rep["ok"] else f'<b class=fail>{len(rep["errors"])} critical problem(s): cannot be saved or run</b>'
    legend = ('<p class=muted>Box border: red = critical problem, orange = warning, dashed = conditional step. '
              'Fill (with a production chosen): green done or reused, yellow running, red failed.</p>')
    page = (f'<p><a href="/pipelines">← pipelines</a></p><h1>{e(body.get("title") or name)} <span class=muted>({e(name)}, {e(label)})</span></h1>'
            f'<p>{ok} · {len(body.get("nodes", []))} steps · treatments: {e(", ".join(body.get("treatments", [])))}</p>'
            f'{legend}<div style="overflow:auto">{graph}</div>{tools}<div class=grid><div>{"".join(details)}'
            f'<p class=muted>Click a step to see its inputs, outputs, settings and problems.</p></div><div>'
            f'<h3>Validation</h3><ul>{errs or "<li class=pass>no critical problems</li>"}{warns}</ul>'
            f'<h3>Dry run</h3><textarea id=dscript rows=5 cols=60 placeholder="Optional sample script to count runs"></textarea>'
            f'<br><button onclick="dry()">Dry run</button><pre id=dout></pre></div></div>'
            f'<h2>Versions</h2><table><tr><th>Version</th><th>State</th><th>Change</th><th>By</th><th></th></tr>{vrows}</table>'
            f'<p>Compare v<input id=ca size=2> with v<input id=cb size=2> <button onclick="cmp()">Compare</button></p><pre id=cout></pre>{js}')
    return PAGE.format(title=f"Pipeline {name}", body=page)
