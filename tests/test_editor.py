"""Phase 7: the pipeline editor, validation, dry runs, versions, rollback and templates."""
import json

import psycopg
import pytest

from creatoros import db, identity, policy
from creatoros.production import editor as ED
from creatoros.production import engine, local, pipeline
from tests.test_methods import FIX, M, SMALL, capfile, produce, rows, scenes  # noqa: F401

DOC = """TITLE: Lens
C[title_card]: THE LENS
N[generated_image scene=lighthouse seed=2]: Lighthouses once burned fires.
N[chart data="Idea:1822,First light:1823" title="Dates"]: Fresnel proposed rings of glass.
"""


def C(M):
    return M["conn"]


def tenant(M):
    return db.tenant(M["conn"], M["ws"])


@pytest.fixture()
def E(M):
    import uuid
    with tenant(M):
        ED.seed_templates(C(M))
        editor_id = C(M).execute("insert into user_account (workspace_id, email, display_name, author_kind, author_ref) values"
                                 " (app_workspace(), %s, 'Ed', 'step', 't') returning id",
                                 (f"ed-{uuid.uuid4().hex[:6]}@example.test",)).fetchone()["id"]
        C(M).execute("insert into membership (workspace_id, user_id, role, author_kind, author_ref) values"
                     " (app_workspace(), %s, 'editor', 'step', 't')", (editor_id,))
    return {**M, "editor": ("person", str(editor_id))}


def test_templates_are_stored_as_editable_definitions_and_all_validate(E):
    with tenant(E):
        t = {x["id"]: x for x in ED.templates(C(E))}
        assert set(t) == {"clip_commentary", "narrated_documentary", "coded_explainer", "still_image_storytelling",
                          "capture_led", "character_animation", "hybrid_production"}
        for r in C(E).execute("select name, validation, role from pipeline_definition where role = 'template'"):
            assert r["validation"]["ok"], (r["name"], r["validation"]["errors"])
        assert ED.seed_templates(C(E)) and len(ED.templates(C(E))) == 7          # safe to run again


def test_create_from_a_template_edit_validate_save_and_produce_without_engine_changes(E):
    a = E["actor"]
    with tenant(E):
        d = ED.from_template(C(E), "coded_explainer", "lens_explainer", actor=a, title="Lens explainer")
        assert d["body"]["name"] == "lens_explainer" and d["derived_from"] == "tpl_coded_explainer@1"
        # add a step, connect it, configure it, reorder it, add a treatment
        ED.edit(C(E), "lens_explainer", "set_param", actor=a, key="hero", value=False)
        r = ED.edit(C(E), "lens_explainer", "add_step", actor=a, step="video.generate", node_id="hero")
        assert any(x["code"] == "missing_input" and x["node"] == "hero" for x in r["validation"]["errors"])
        ED.edit(C(E), "lens_explainer", "connect", actor=a, node_id="hero", slot="beats", source="parse.beats")
        ED.edit(C(E), "lens_explainer", "set_foreach", actor=a, node_id="hero",
                foreach={"from": "beats", "list": "beats", "where": {"treatment": "generated_video"}})
        ED.edit(C(E), "lens_explainer", "configure", actor=a, node_id="hero", key="fps", value={"param": "fps"})
        ED.edit(C(E), "lens_explainer", "set_condition", actor=a, node_id="hero", when={"param": "hero", "equals": True})
        ED.edit(C(E), "lens_explainer", "connect", actor=a, node_id="timeline", slot="media", source="hero.video", append=True)
        r = ED.edit(C(E), "lens_explainer", "add_treatment", actor=a, treatment="generated_video")
        assert r["validation"]["ok"], r["validation"]["errors"]
        r = ED.edit(C(E), "lens_explainer", "move_step", actor=a, node_id="hero", position=0)
        assert r["validation"]["ok"] and any(w["code"] == "order" for w in r["validation"]["warnings"])
        ED.edit(C(E), "lens_explainer", "move_step", actor=a, node_id="hero", position=3)
        ED.edit(C(E), "lens_explainer", "configure", actor=a, node_id="visuals", key="width", value=640)
        ED.edit(C(E), "lens_explainer", "rename", actor=a, title="Lens explainer with hero shots")
        v1 = ED.save_version(C(E), "lens_explainer", summary="first version: coded explainer plus optional hero shots", actor=a)
        assert v1["version"] == 1 and v1["validation"]["ok"] and v1["change_summary"].startswith("first version")
        assert ED.version_state(C(E), "lens_explainer", 1) == "validated"
        hist = [h["op"] for h in ED.history(C(E), "lens_explainer")]
        assert hist[:3] == ["create", "set_param", "add_step"] and "save" in hist
    pid, st = produce(E, "lens_explainer", DOC)
    p = rows(E, "select * from production where id = %s", pid)[0]
    assert p["status"] == "done" and p["readiness"] in ("engineering_complete", "production_ready"), (st, p["status_reason"])
    assert not any(r["node_id"] == "hero" for r in rows(E, "select node_id from step_run where production_id = %s", pid))
    vis = rows(E, "select metrics from step_run where production_id = %s and node_id = 'visuals'", pid)
    assert vis and all(v["metrics"]["measured"]["wall_ms"] >= 0 for v in vis)


@pytest.mark.parametrize("change, code", [
    (lambda b: b["nodes"].append({"id": "evil", "step": "os.system", "in": {}}), "step_registration"),
    (lambda b: b["nodes"][0]["in"].update(script="input.nope"), "connection"),
    (lambda b: b["nodes"][0]["in"].update(script="qc.report"), "type"),
    (lambda b: [n for n in b["nodes"] if n["id"] == "timing"][0]["in"].update(beats="assemble.video"), "type"),
    (lambda b: [n for n in b["nodes"] if n["id"] == "visuals"][0]["config"].update(provider="dall_e"), "config"),
    (lambda b: [n for n in b["nodes"] if n["id"] == "visuals"][0]["config"].update(colour="red"), "config"),
    (lambda b: [n for n in b["nodes"] if n["id"] == "visuals"][0]["config"].update(width={"param": "nope"}), "config"),
    (lambda b: [n for n in b["nodes"] if n["id"] == "visuals"].__getitem__(0).pop("foreach"), "foreach"),
    (lambda b: b["nodes"].__setitem__(slice(None), [n for n in b["nodes"] if n["id"] != "qc"]), "required_step"),
    (lambda b: [n for n in b["nodes"] if n["id"] == "qc"][0].update(when={"param": "captions", "equals": True}), "required_step"),
    (lambda b: b["treatments"].append("scene3d"), "treatment_support"),
    (lambda b: b["treatments"].append("hologram"), "treatment"),
    (lambda b: b["inputs"].pop("manifest") and b["treatments"].append("still_image"), "rights"),
    (lambda b: [n for n in b["nodes"] if n["id"] == "parse"][0]["in"].update(script="captions.captions"), "cycle"),
])
def test_validation_finds_every_kind_of_problem_and_names_the_step(change, code):
    b = pipeline.load_builtin("coded_explainer")
    change(b)
    rep = ED.validate(b)
    assert not rep["ok"] and code in {x["code"] for x in rep["errors"]}, rep["errors"]


def test_a_cycle_is_named_and_paid_providers_and_missing_workers_are_warned():
    b = pipeline.load_builtin("coded_explainer")
    [n for n in b["nodes"] if n["id"] == "parse"][0]["in"]["script"] = "assemble.video"
    rep = ED.validate(b)
    cyc = [x for x in rep["errors"] if x["code"] == "cycle"]
    assert cyc and "->" in cyc[0]["message"] and "parse" in cyc[0]["message"]
    h = pipeline.load_builtin("hybrid_production")
    h["params"]["video_provider"] = "paid_video_api"
    rep = ED.validate(h, worker_tags={"cpu"})
    assert rep["ok"] and {"cost", "resources"} <= {w["code"] for w in rep["warnings"]}


def test_critical_errors_cannot_be_saved_or_run_by_any_route(E):
    a = E["actor"]
    with tenant(E):
        ED.from_template(C(E), "coded_explainer", "broken_one", actor=a)
        ED.edit(C(E), "broken_one", "remove_step", actor=a, node_id="qc")
        with pytest.raises(ED.EditorError, match="critical") as ex:
            ED.save_version(C(E), "broken_one", summary="try to save without checks", actor=a)
        assert any(x["code"] == "required_step" for x in ex.value.report["errors"])
        assert C(E).execute("select count(*) as n from pipeline_definition where name = 'broken_one'").fetchone()["n"] == 0
        with pytest.raises(ED.EditorError, match="change summary"):
            ED.save_version(C(E), "broken_one", summary="", actor=a)
        with pytest.raises(ED.EditorError, match="registered step"):
            ED.edit(C(E), "broken_one", "add_step", actor=a, step="shell.exec", node_id="x")
        # the old save path compiles too: an invalid body never becomes a version
        bad = pipeline.load_builtin("coded_explainer")
        bad.update(name="raw_bad", version=1)
        bad["nodes"][0]["in"]["script"] = "nowhere.x"
        with pytest.raises(pipeline.PipelineError):
            engine.save_pipeline(C(E), bad, actor=a)
        # only people edit; the system cannot
        with pytest.raises(policy.PolicyDenied, match="only a person"):
            ED.edit(C(E), "broken_one", "rename", actor=("step", "planner"), title="x")
        # saved versions never change
        ED.edit(C(E), "broken_one", "add_step", actor=a, step="qc.signal", node_id="qc")
        for slot, src in (("video", "assemble.video"), ("plan", "timeline.plan"), ("captions", "captions.captions")):
            ED.edit(C(E), "broken_one", "connect", actor=a, node_id="qc", slot=slot, source=src)
        ED.save_version(C(E), "broken_one", summary="checks put back", actor=a)
        with pytest.raises((psycopg.errors.RaiseException, psycopg.errors.InsufficientPrivilege)), C(E).transaction():
            C(E).execute("update pipeline_definition set body = '{}' where name = 'broken_one'")
        with pytest.raises(psycopg.errors.CheckViolation), C(E).transaction():
            C(E).execute("insert into pipeline_state_event (workspace_id, name, version, state, author_kind, author_ref)"
                         " values (app_workspace(), 'broken_one', 1, 'active', 'step', 'auto')")


def test_dry_run_counts_runs_from_a_sample_script_and_runs_nothing(E):
    b = pipeline.load_builtin("hybrid_production")
    from tests.test_methods import HYBRID
    with tenant(E):
        before = C(E).execute("select count(*) as n from task").fetchone()["n"]
    r = ED.dry_run(b, script=HYBRID)
    steps = {s["node"]: s for s in r["steps"]}
    assert r["ok"] and r["beats"] == 5 and steps["voice"]["runs"] == 4 and steps["hero"]["runs"] == 1
    assert steps["scenes3d"]["runs"] == 1 and steps["scenes2d"]["runs"] == 1 and steps["render"]["runs"] is None
    assert r["estimated_paid_usd"] == 0 and "nothing was rendered" in r["note"]
    off = ED.dry_run(b, params={"hero_shots": False}, script=HYBRID)
    assert off["skipped_by_condition"] == ["hero"]
    with tenant(E):
        assert C(E).execute("select count(*) as n from task").fetchone()["n"] == before
    bad = pipeline.load_builtin("hybrid_production")
    bad["nodes"] = [n for n in bad["nodes"] if n["id"] != "qc"]
    assert ED.dry_run(bad)["ok"] is False


def test_versions_activate_roll_back_and_old_productions_keep_their_exact_version(E):
    a = E["actor"]
    with tenant(E):
        ED.from_template(C(E), "coded_explainer", "versioned", actor=a)
        ED.save_version(C(E), "versioned", summary="v1 as the template", actor=a)
        ED.activate(C(E), "versioned", 1, actor=a, reason="first")
    p1, _ = produce(E, "versioned", DOC)
    with tenant(E):
        ED.edit(C(E), "versioned", "set_param", actor=a, key="captions", value=False)
        ED.save_version(C(E), "versioned", summary="v2 without captions", actor=a)
        assert ED.active_version(C(E), "versioned") == 1            # saving does not change what runs
    p1b, _ = produce(E, "versioned", DOC)
    with tenant(E):
        assert C(E).execute("select d.version from production p join pipeline_definition d on d.id = p.pipeline_id"
                            " where p.id = %s", (p1b,)).fetchone()["version"] == 1   # the active one, not the newest
        ED.activate(C(E), "versioned", 2, actor=a, reason="try without captions")
    p2, _ = produce(E, "versioned", DOC)
    caps = lambda pid: rows(E, "select count(*) as n from artefact where production_id = %s and type = 'captions'", pid)[0]["n"]  # noqa: E731
    assert caps(p1) == 1 and caps(p2) == 0
    ver = lambda pid: rows(E, "select d.version from production p join pipeline_definition d on d.id = p.pipeline_id"  # noqa: E731
                              " where p.id = %s", pid)[0]["version"]
    assert ver(p1) == 1 and ver(p2) == 2
    with tenant(E):
        d = ED.compare(C(E), "versioned", 1, 2)
        assert d["params"] == {"captions": [True, False]} and not d["added"] and not d["removed"]
        ED.rollback(C(E), "versioned", 1, actor=a, reason="captions are required")
        assert ED.active_version(C(E), "versioned") == 1 and ED.version_state(C(E), "versioned", 2) == "validated"
        with pytest.raises(ED.EditorError, match="before the active"):
            ED.rollback(C(E), "versioned", 2, actor=a)
        ED.archive(C(E), "versioned", 2, actor=a, reason="superseded")
        with pytest.raises(ED.EditorError, match="active version"):
            ED.archive(C(E), "versioned", 1, actor=a)
        with pytest.raises(ED.EditorError, match="archived; restore it first"):
            ED.activate(C(E), "versioned", 2, actor=a)
        with pytest.raises(engine.ProductionError, match="archived"):
            engine.start(C(E), E["store"], E["ws"], pipeline="versioned", version=2, title="t", script=DOC, params=SMALL,
                         actor=a)
        # a rerun of the old production reproduces the same plan: same version, same params, same cache keys
    p3, _ = produce(E, "versioned", DOC)
    assert ver(p3) == 1 and caps(p3) == 1
    keys = lambda pid: sorted(r["cache_key"] for r in rows(E, "select cache_key from step_run where production_id = %s", pid))  # noqa: E731
    assert keys(p3) == keys(p1)
    assert {r["status"] for r in rows(E, "select status from step_run where production_id = %s", p3)} == {"reused"}
    with tenant(E):
        r = ED.restore_to_draft(C(E), "versioned", 2, actor=a)
        assert r["body"]["params"]["captions"] is False and r["body"]["version"] == 3
        # people with the editor role edit and save, but only the owner decides what runs
        ED.edit(C(E), "versioned", "rename", actor=E["editor"], title="edited by the editor")
    with tenant(E):
        with pytest.raises(policy.PolicyDenied, match="owner"):
            ED.activate(C(E), "versioned", 2, actor=E["editor"])
    with tenant(E):
        states = [e["state"] for e in C(E).execute("select state from pipeline_state_event where name = 'versioned'"
                                                   " order by created_at")]
        assert states == ["validated", "active", "validated", "active", "active", "archived"]
        acts = {x["action"] for x in C(E).execute("select action from audit_log where subject = 'versioned'")}
        assert {"pipeline.version_saved", "pipeline.active", "pipeline.archived"} <= acts


def test_copy_an_existing_pipeline_and_remove_a_step_with_its_connections(E):
    a = E["actor"]
    with tenant(E):
        engine.save_pipeline(C(E), pipeline.load_builtin("narrated_documentary"), actor=a)
        d = ED.copy_pipeline(C(E), "narrated_documentary", "doc_copy", actor=a)
        assert d["derived_from"] == "narrated_documentary@1"
        with pytest.raises(ED.EditorError, match="feeds"):
            ED.edit(C(E), "doc_copy", "remove_step", actor=a, node_id="sources")
        r = ED.edit(C(E), "doc_copy", "remove_step", actor=a, node_id="sources", disconnect=True)
        assert "sources" not in [n["id"] for n in r["draft"]["body"]["nodes"]]
        assert any(x["code"] == "missing_input" for x in r["validation"]["errors"])   # what it fed is now unconnected
        for n in ("voice", "timing", "visuals", "timeline"):
            ED.edit(C(E), "doc_copy", "connect", actor=a, node_id=n, slot="beats", source="parse.beats")
        ED.edit(C(E), "doc_copy", "set_input", actor=a, input_name="research", type=None)
        r = ED.edit(C(E), "doc_copy", "configure", actor=a, node_id="visuals", key="provider", value="procedural")
        assert r["validation"]["ok"], r["validation"]["errors"]
        ED.save_version(C(E), "doc_copy", summary="documentary without the source check", actor=a)
        assert ED.compare(C(E), "doc_copy", 1, 1)["removed"] == []
        orig = C(E).execute("select body from pipeline_definition where name = 'narrated_documentary'").fetchone()["body"]
        new = C(E).execute("select body from pipeline_definition where name = 'doc_copy'").fetchone()["body"]
        assert ED.diff(orig, new)["removed"] == ["sources"] and ED.diff(orig, new)["inputs"] == {"research": ["research", None]}


def test_the_editor_page_and_api_through_the_web(E, dsn):
    import httpx as _h
    from fastapi.testclient import TestClient
    from creatoros import api, auth
    from tests.test_signin import CLIENT, ISSUER, SECRET, FakeIdP, sign_in
    with tenant(E):
        email = C(E).execute("select email from user_account where id = %s", (E["owner"],)).fetchone()["email"]
    idp = FakeIdP()
    idp.email = email
    prov = auth.Provider(ISSUER, CLIENT, "x", "http://testserver/auth/callback", http=_h.Client(transport=_h.MockTransport(idp.handler)))
    app = api.create_app(dsn, store=E["store"], provider=prov, session_secret=SECRET, cookie_secure=False)
    H = {"X-Requested-With": "CreatorOS"}
    with TestClient(app, follow_redirects=False) as cl:
        sign_in(cl, idp)
        assert "Templates" in cl.get("/pipelines").text
        r = cl.post("/api/v1/pipelines/from-template", headers=H, json={"template": "character_animation", "name": "web_anim"})
        assert r.status_code == 200, r.text
        assert cl.post("/api/v1/pipelines/web_anim/draft/edit", json={"op": "rename", "args": {"title": "x"}}).status_code == 403
        r = cl.post("/api/v1/pipelines/web_anim/draft/edit", headers=H, json={"op": "remove_step", "args": {"node_id": "qc"}})
        assert r.status_code == 200 and not r.json()["validation"]["ok"]
        page = cl.get("/pipelines/web_anim/edit").text
        assert "<svg" in page and "critical problem" in page and 'data-node="scenes2d"' in page
        r = cl.post("/api/v1/pipelines/web_anim/save", headers=H, json={"summary": "save with no checks"})
        assert r.status_code == 422 and r.json()["validation"]["errors"]
        for slot, src in (("video", "assemble.video"), ("plan", "timeline.plan"), ("captions", "captions.captions")):
            if slot == "video":
                cl.post("/api/v1/pipelines/web_anim/draft/edit", headers=H,
                        json={"op": "add_step", "args": {"step": "qc.signal", "node_id": "qc"}})
            cl.post("/api/v1/pipelines/web_anim/draft/edit", headers=H,
                    json={"op": "connect", "args": {"node_id": "qc", "slot": slot, "source": src}})
        r = cl.post("/api/v1/pipelines/web_anim/dry-run", headers=H, json={"script": "N[rig2d_scene scene=intro]: Hello."})
        assert r.status_code == 200 and r.json()["ok"] and {s["node"]: s["runs"] for s in r.json()["steps"]}["scenes2d"] == 1
        assert cl.post("/api/v1/pipelines/web_anim/save", headers=H, json={"summary": "checks back"}).status_code == 200
        assert cl.post("/api/v1/pipelines/web_anim/versions/1/activate", headers=H, json={"reason": "go"}).status_code == 200
        v = cl.get("/api/v1/pipelines/web_anim/versions").json()
        assert v["active"] == 1 and v["versions"][0]["state"] == "active"
        assert "read only" in cl.get("/pipelines/web_anim/edit?version=1").text
        cat = cl.get("/api/v1/pipelines/catalogue").json()
        assert {"video.generate", "capture.cut", "rig2d.render", "scene3d.render"} <= {s["id"] for s in cat["steps"]}
    pid, _ = produce(E, "web_anim", "N[rig2d_scene scene=intro]: Hello there.", extra={"scenes": scenes()})
    with TestClient(app, follow_redirects=False) as cl:
        sign_in(cl, idp)
        st = cl.get(f"/api/v1/pipelines/web_anim/status/{pid}").json()
        assert st["status"] == "done" and st["nodes"]["scenes2d"]["state"] == "done"
        assert "#d8f0de" in cl.get(f"/pipelines/web_anim/edit?production={pid}").text     # done steps drawn green
