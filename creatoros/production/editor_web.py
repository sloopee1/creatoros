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
        from ..ui.web import render
        return render(conn, actor[1], title="Pipelines", body=render_index(conn), active="pipelines")

    @app.get("/pipelines/{name}/edit", response_class=HTMLResponse)
    def page(name: str, production: str | None = None, version: int | None = None, p=Depends(person, scope="function")):
        conn, actor = who(p)
        from ..ui.web import render
        return render(conn, actor[1], title=f"Pipeline {name}", body=render_editor(conn, name, production=production, version=version),
                      active="pipelines", crumbs=[(name, "")])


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


COLOURS = {"done": "#d8f0de", "running": "#e3eefc", "error": "#fbe1e1", None: "#ffffff"}


def svg_graph(body, rep, status=None) -> str:
    pos = layout(body)
    W, H, gx, gy = 170, 54, 210, 76
    bad = {x["node"] for x in rep["errors"] if x.get("node")}
    warned = {x["node"] for x in rep["warnings"] if x.get("node")}
    ncols = max([c for c, _ in pos.values()] or [0]) + 1
    nrows = max([r for _, r in pos.values()] or [0]) + 1
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{ncols * gx + 20}" height="{nrows * gy + 30}" '
           'class="pipe-graph" role="group" aria-label="Pipeline graph: steps and their connections">',
           '<defs><marker id="ar" viewBox="0 0 10 10" refX="10" refY="5" markerWidth="7" markerHeight="7" orient="auto">'
           '<path d="M0,0L10,5L0,10z" fill="#8a93a3"/></marker></defs>']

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
                out.append(f'<path d="M{x1},{y1} C{mx},{y1} {mx},{y2} {x2},{y2}" fill="none" stroke="#b4bbc7" '
                           f'stroke-width="1.5" marker-end="url(#ar)"><title>{e(ref)} -> {e(n["id"])}.{e(slot)}</title></path>')
    for k in body.get("inputs", {}):
        x, y = xy(f"input.{k}")
        out.append(f'<rect x="{x}" y="{y}" width="{W}" height="{H}" rx="27" fill="#eef4fd" stroke="#257de0"/>'
                   f'<text x="{x + 14}" y="{y + 22}" font-size="12.5" font-weight="600" fill="#11151c">input: {e(k)}</text>'
                   f'<text x="{x + 14}" y="{y + 40}" font-size="11" fill="#5b6472" font-family="JetBrains Mono, monospace">{e(body["inputs"][k])}</text>')
    for n in body.get("nodes", []):
        if n["id"] not in pos:
            continue
        x, y = xy(n["id"])
        st = (status or {}).get(n["id"], {}).get("state")
        stroke = "#d83a3b" if n["id"] in bad else ("#c98a00" if n["id"] in warned else "#9aa2af")
        sw = 2.5 if n["id"] in bad or n["id"] in warned else 1.2
        dash = ' stroke-dasharray="5,3"' if n.get("when") else ""
        spec = STEPS.get(n.get("step", ""))
        sub = (spec.name if spec else "NOT REGISTERED") + (" · each" if n.get("foreach") else "")
        out.append(f'<g class="node" data-node="{e(n["id"])}" onclick="pick(\'{e(n["id"])}\')" onkeydown="if(event.key===\'Enter\'||event.key===\' \'){{event.preventDefault();pick(\'{e(n["id"])}\')}}" tabindex="0" role="button">'
                   f'<rect x="{x}" y="{y}" width="{W}" height="{H}" rx="8" fill="{COLOURS.get(st, "#fff")}" stroke="{stroke}"'
                   f' stroke-width="{sw}"{dash}/><text x="{x + 12}" y="{y + 22}" font-size="12.5" font-weight="600" fill="#11151c" font-family="JetBrains Mono, monospace">{e(n["id"])}</text>'
                   f'<text x="{x + 12}" y="{y + 40}" font-size="11" fill="#5b6472">{e(sub if len(sub) <= 28 else sub[:27] + "…")}'
                   f'<title>{e(sub)}</title></text></g>')
    out.append("</svg>")
    return "".join(out)


def render_index(conn) -> str:
    """Pipelines and the templates a new one can start from. Returns a page body for the shell."""
    from ..ui import components as U
    sm = summary(conn)
    rows = [[U.raw(f'<a href="/pipelines/{e(x["name"])}/edit"><b>{e(x["name"])}</b></a>'), U.raw(f'<span class="num">{e(x["active"] or "—")}</span>'),
             U.raw(f'<span class="num">{x["versions"]}</span>'), U.badge("draft open", "info") if x["draft"] else "—",
             U.raw(" ".join(U.badge(f"v{k} {v}", U.tone_of(v)) for k, v in x["states"].items()))] for x in sm["pipelines"]]
    pipes = U.card(U.table(["Pipeline", "Active version", "Versions", "Draft", "Versions by state"], rows,
                           empty_state=U.empty("No pipelines yet", "Start one from a template below.", ic="workflow", compact=True)),
                   title="Pipelines", ic="workflow", flush=True)
    tpl = []
    for t in ED.templates(conn):
        tpl.append(U.card(f'<p class="muted small">{e(t["description"])}</p><div class="row wrap" style="gap:6px">'
                          + "".join(U.badge(x.replace("_", " "), "idle") for x in t["treatments"]) + "</div>",
                          title=t["title"], ic="layers", foot=U.button("Use this template", size="sm", ic="plus", act="/api/v1/pipelines/from-template",
                                                                       body={"template": t["id"]}, go="/pipelines/{name}/edit",
                                                                       form={"title": f"New pipeline from {t['title']}", "body": "This makes a draft"
                                                                             " you can change, validate and save. Nothing runs until you save it.",
                                                                             "fields": [{"name": "name", "label": "Name", "help": "Lower case, digits and _",
                                                                                         "placeholder": "my_pipeline", "min": 2}]}, done="Draft created")))
    templates = U.section("Templates", U.grid(*tpl, cols=3) if tpl else U.empty("No templates", ic="layers"),
                          sub="A template is an editable pipeline definition. Using one makes a draft you can change, validate and save as a new pipeline.")
    return U.header("Pipelines", lede="The steps a production runs, as a versioned graph. Every change is validated before it can be saved, and"
                                      " a version only runs after a person makes it active.") + pipes + templates


def render_editor(conn, name, *, production=None, version=None) -> str:
    """The pipeline editor. Returns a page body for the shell; every edit goes through the editor API and is validated there."""
    from ..ui import components as U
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
        nid = e(n["id"])
        acts = ("" if not editable else '<div class="row wrap" style="gap:6px;margin-top:12px">'
                + U.button("Change a setting", size="sm", onclick=f"conf('{nid}')") + U.button("Connect an input", size="sm", onclick=f"conn_('{nid}')")
                + U.button("Condition", size="sm", onclick=f"cond('{nid}')") + U.button("Move", size="sm", onclick=f"move('{nid}')")
                + U.button("Remove step", size="sm", kind="danger-ghost", onclick=f"rm('{nid}')") + "</div>")
        details.append(
            f'<div class="det" id="det-{nid}" hidden><h3>{nid} <span class="muted">— {e(spec.name if spec else n.get("step"))}</span></h3>'
            f'<p class="muted small">{e(spec.description if spec else "This step is not registered and cannot run.")}</p>'
            + "".join(U.callout(x["severity"], x["message"], tone="bad" if x["severity"] == "critical" else "warn") for x in issues)
            + U.table(["Input", "Type", "Connected to"], [[k, U.raw(f"<code>{e(t)}</code>"), str(n.get("in", {}).get(k, "—"))]
                                                         for k, t in (spec.inputs if spec else {}).items()], dense=True)
            + U.table(["Output", "Type"], [[k, U.raw(f"<code>{e(t)}</code>")] for k, t in (spec.outputs if spec else {}).items()], dense=True)
            + U.table(["Setting", "Value", "Default", "Allowed"], [[k, U.raw(f"<code>{e(json.dumps(n.get('config', {}).get(k, '')))}</code>"), str(f.default),
                                                                  ", ".join(map(str, f.choices)) if f.choices else f.type.__name__] for k, f in cfg.items()], dense=True)
            + (f'<p class="small">For each: <code>{e(n.get("foreach"))}</code></p>' if n.get("foreach") else "")
            + (f'<p class="small">Only when: <code>{e(n.get("when"))}</code></p>' if n.get("when") else "")
            + (f'<p class="small">Execution: {U.status((st or {}).get("state"))} <span class="meta">{e(st)}</span></p>' if st else "") + acts + "</div>")
    cat = ED.catalogue()
    step_opts = json.dumps([[s_["id"], f'{s_["id"]} — {s_["name"]}'] for s_ in cat["steps"]])
    tr_opts = json.dumps([[t["id"], t["id"]] for t in cat["treatments"]])
    vs = ED.versions(conn, name)
    vrows = []
    for v in vs:
        menu = U.menu(U.raw(U.icon("ellipsis", 16)), [U.raw(f'<button role="menuitem" onclick="st({v["version"]},\'{a}\')">{lbl}</button>') for a, lbl in (
            ("activate", "Make active"), ("rollback", "Roll back to this"), ("archive", "Archive"), ("restore", "Restore"),
            ("restore-to-draft", "Copy into draft"))], kind="ghost", size="sm", title=f"Actions for v{v['version']}")
        vrows.append([U.raw(f'<a href="?version={v["version"]}" class="num">v{v["version"]}</a>'), U.status(v["state"]), v["change_summary"],
                      U.raw(f'<span class="meta num">{e(v["author_ref"])[:12]}</span> {U.time_rel(v["created_at"])}'), U.raw(menu)])
    issues = ([U.callout(f'{x["node"] or "pipeline"}', x["message"], tone="bad") for x in rep["errors"]]
              + [U.callout(f'{x["node"] or "pipeline"}', x["message"], tone="warn") for x in rep["warnings"]])
    ok = (U.badge("valid", "ok") if rep["ok"] else U.badge(f'{len(rep["errors"])} critical problem(s): cannot be saved or run', "bad"))
    if editable:
        actions = (U.button("Add step", ic="plus", onclick="addStep()") + U.button("Treatments", ic="layers", onclick="treat()")
                   + U.button("Rename", onclick="ren()") + U.button("Discard draft", kind="danger-ghost", act=f"/api/v1/pipelines/{e(name)}/draft/discard",
                                                                     confirm="Discard the draft? Saved versions are kept.", done="Draft discarded")
                   + U.button("Save as new version", kind="primary", ic="check", onclick="save()", disabled=not rep["ok"],
                              title=None if rep["ok"] else "Fix the critical problems first"))
    else:
        actions = (U.button("Edit (open a draft)", kind="primary", act=f"/api/v1/pipelines/{e(name)}/draft", go=f"/pipelines/{e(name)}/edit", done="Draft opened")
                   + U.button("Copy as a new pipeline", ic="copy", act=f"/api/v1/pipelines/{e(name)}/copy", go="/pipelines/{name}/edit",
                              form={"title": "Copy as a new pipeline", "fields": [{"name": "name", "label": "Name for the copy", "min": 2}]}, done="Copied"))
    legend = U.raw('<div class="legend"><span><i style="background:#fff;border:2px solid #d83a3b"></i>critical problem</span>'
                   '<span><i style="background:#fff;border:2px solid #c98a00"></i>warning</span><span><i style="background:#fff;border:1px dashed #9aa2af"></i>conditional step</span>'
                   '<span><i style="background:#d8f0de"></i>done or reused</span><span><i style="background:#e3eefc"></i>running</span><span><i style="background:#fbe1e1"></i>failed</span></div>')
    dry_v = 'null' if editable else str(version or ED.runnable_version(conn, name))
    js = f"""<script>const base='/api/v1/pipelines/{e(name)}';const STEP_OPTS={step_opts};const TR_OPTS={tr_opts};
const C=window.CreatorOS;
function pick(n){{document.querySelectorAll('.det').forEach(d=>d.hidden=true);document.querySelectorAll('.node').forEach(g=>g.classList.toggle('sel',g.dataset.node===n));
const d=document.getElementById('det-'+n);if(d){{d.hidden=false;document.getElementById('det-hint').hidden=true}}}}
function why(j){{return j&&j.body&&j.body.validation?j.body.validation.errors.map(x=>(x.node||'pipeline')+': '+x.message).join('; '):''}}
async function ed(op,args){{try{{await C.api(base+'/draft/edit',{{op:op,args:args}});C.toast('ok','Changed');setTimeout(()=>location.reload(),300)}}
catch(err){{const [t,b]=C.explain(err);C.toast('bad',t,(b+' '+why(err)).trim())}}}}
async function addStep(){{const v=await C.dialog({{title:'Add a step',fields:[{{name:'step',label:'Step',type:'select',options:STEP_OPTS}},{{name:'node_id',label:'Step id',placeholder:'e.g. voice2',min:1}}]}});if(v)ed('add_step',v)}}
async function treat(){{const v=await C.dialog({{title:'Treatments',body:'Add or remove a visual treatment this pipeline can use.',fields:[{{name:'treatment',label:'Treatment',type:'select',options:TR_OPTS}},{{name:'op',label:'Action',type:'select',options:[['add_treatment','Add'],['remove_treatment','Remove']]}}]}});if(v)ed(v.op,{{treatment:v.treatment}})}}
async function rm(n){{if(await C.confirm({{title:'Remove step '+n+'?',body:'Its connections are removed too. The draft is validated again.',danger:true,confirmLabel:'Remove'}}))ed('remove_step',{{node_id:n,disconnect:true}})}}
async function move(n){{const v=await C.dialog({{title:'Move '+n,fields:[{{name:'position',label:'New position (0 = first)',type:'number',value:'0'}}]}});if(v)ed('move_step',{{node_id:n,position:parseInt(v.position)}})}}
async function conf(n){{const v=await C.dialog({{title:'Change a setting on '+n,fields:[{{name:'key',label:'Setting name'}},{{name:'value',label:'Value as JSON',help:'e.g. 24, "text", true, {{"param":"fps"}}'}}]}});
if(!v)return;let val;try{{val=JSON.parse(v.value)}}catch(_){{C.toast('bad','Not valid JSON','Put text in double quotes. Nothing was changed.');return}}ed('configure',{{node_id:n,key:v.key,value:val}})}}
async function conn_(n){{const v=await C.dialog({{title:'Connect an input on '+n,fields:[{{name:'slot',label:'Input slot'}},{{name:'source',label:'Source',placeholder:'step.output or input.name'}}]}});if(v)ed('connect',{{node_id:n,slot:v.slot,source:v.source}})}}
async function cond(n){{const v=await C.dialog({{title:'Run '+n+' only when…',body:'Leave the parameter empty to remove the condition.',fields:[{{name:'param',label:'Parameter',required:false}},{{name:'equals',label:'…equals (JSON)',required:false,placeholder:'true'}}]}});
if(!v)return;if(!v.param){{ed('set_condition',{{node_id:n,when:null}});return}}let eq;try{{eq=JSON.parse(v.equals)}}catch(_){{C.toast('bad','Not valid JSON','Nothing was changed.');return}}ed('set_condition',{{node_id:n,when:{{param:v.param,equals:eq}}}})}}
async function ren(){{const v=await C.dialog({{title:'Rename',fields:[{{name:'title',label:'New title'}}]}});if(v)ed('rename',v)}}
async function save(){{const v=await C.dialog({{title:'Save as a new version',body:'The new version is saved as a candidate. It runs only after a person makes it active.',fields:[{{name:'summary',label:'What changed',type:'textarea',min:3}}],confirmLabel:'Save'}});
if(!v)return;try{{await C.api(base+'/save',v);C.toast('ok','Saved');setTimeout(()=>location.reload(),300)}}catch(err){{const [t,b]=C.explain(err);C.toast('bad',t,(b+' '+why(err)).trim())}}}}
async function st(v,a){{const r=await C.dialog({{title:a.replace(/-/g,' ')+' v'+v,fields:[{{name:'reason',label:'Reason',min:3}}]}});if(!r)return;
try{{await C.api(base+'/versions/'+v+'/'+a,r);C.toast('ok','Done');setTimeout(()=>location.reload(),300)}}catch(err){{const [t,b]=C.explain(err);C.toast('bad',t,b)}}}}
async function dry(btn){{btn.classList.add('busy');try{{const j=await C.api(base+'/dry-run',{{script:dscript.value||null,version:{dry_v}}});
dout.textContent=j.ok?j.steps.map(s=>s.node+'  '+s.step+'  runs '+(s.runs??'?')+'  ~'+s.estimated_seconds+'s  '+s.cost_kind).join('\\n')+
'\\nskipped: '+j.skipped_by_condition.join(', ')+'\\ntotal ~'+j.estimated_seconds+'s, paid US$'+j.estimated_paid_usd+'\\n'+j.note:
'not valid: '+j.validation.errors.map(x=>x.message).join('; ')}}catch(err){{const [t,b]=C.explain(err);C.toast('bad',t,b)}}finally{{btn.classList.remove('busy')}}}}
async function cmp(){{const r=await fetch(base+'/compare?a='+encodeURIComponent(ca.value)+'&b='+encodeURIComponent(cb.value));cout.textContent=JSON.stringify(await r.json(),null,1)}}
</script>"""
    side = (U.card(("".join(issues) or U.callout("No critical problems", "This definition validates.", tone="ok")), title="Validation", ic="shield-check")
            + U.card(f'<label class="label" for="dscript">Sample script (optional, to count runs)</label><textarea class="input" id="dscript" rows="4"></textarea>'
                     f'<div class="row" style="margin-top:8px">{U.button("Dry run", ic="play", size="sm", onclick="dry(this)")}<span class="meta">Estimates steps,'
                     f' time and paid cost. Nothing renders.</span></div><pre id="dout" class="cmd" style="margin-top:8px;min-height:2em"></pre>', title="Dry run", ic="play"))
    graph_card = U.card(f'<div class="graph-scroll">{graph}</div>{legend}', title="Graph", ic="workflow",
                        sub="Click a step (or focus it and press Enter) to see its inputs, outputs, settings and problems.")
    det_card = U.card("".join(details) + '<p id="det-hint" class="muted small">No step selected.</p>', title="Step", ic="list-checks")
    compare = (f'<div class="row" style="gap:8px"><label class="small">Compare v<input class="input sm" id="ca" style="width:56px"></label>'
               f'<label class="small">with v<input class="input sm" id="cb" style="width:56px"></label>{U.button("Compare", size="sm", onclick="cmp()")}</div>'
               f'<pre id="cout" class="cmd" style="margin-top:8px"></pre>')
    versions = U.card(U.table(["Version", "State", "Change", "By", ""], vrows) + f'<div class="cb">{compare}</div>', title="Versions", ic="history", flush=True)
    head = U.header(body.get("title") or name, eyebrow=f"Pipeline · {name}", lede=f"{label} · {len(body.get('nodes', []))} steps · treatments: "
                    f"{', '.join(body.get('treatments', [])) or 'none'}", badges=" " + ok, actions=actions)
    return head + graph_card + f'<div class="grid g-main section"><div>{det_card}</div><div class="stack">{side}</div></div>' + versions + js
