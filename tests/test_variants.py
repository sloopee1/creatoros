"""Phase 9: derivatives, localisation and supervised autonomy. Each required acceptance test tries to get past a gate."""
import os
import subprocess
import sys
import uuid

import pytest

from creatoros import audit, db, policy
from creatoros.autonomy import consent as BC, interventions as INT, runs as R
from creatoros.production import engine, local
from creatoros.publishing import controls, packages as PK
from creatoros.review import decisions, readiness, risk
from creatoros.variants import common as VC, derivatives as D, localise as L
from tests.test_review import E, OWNER, films, package, render, review_all, settle  # noqa: F401  fixtures

PARENT = """TITLE: Lens
C[title_card]: THE LENS
N[generated_image scene=lighthouse seed=2 src=r1]: Lighthouses once burned open fires and candles.
N[generated_image scene=sea seed=3 src=r1]: Most of that light was lost to the sky.
C[title_card]: THE RINGS
N[generated_image scene=lens src=r2]: Fresnel proposed rings of glass in 1822.
N[generated_image scene=lens seed=5 src=r2]: Each ring bent stray light back toward the sea.
N[chart data="Idea:1822,First light:1823" title="Dates" src=r2,r3]: It was installed the next year at Cordouan.
"""
SHORT = {"min_seconds": 2}
ES = {
    "b01": {"text": "LA LENTE"},
    "b02": {"text": "Los faros antes quemaban hogueras y velas."},
    "b03": {"text": "Casi toda esa luz se perdía en el cielo."},
    "b04": {"text": "LOS ANILLOS"},
    "b05": {"text": "Fresnel propuso anillos de vidrio en 1822."},
    "b06": {"text": "Cada anillo devolvía la luz perdida hacia el mar."},
    "b07": {"text": "Se instaló al año siguiente en Cordouan.", "on_screen": {"title": "Fechas", "label0": "Idea",
                                                                              "label1": "Primera luz"},
            "notes": [{"field": "label0", "same_as_source": True, "why": "'Idea' is the same word in Spanish"}]},
}


def T(E):
    return db.tenant(E["conn"], E["ws"])


def approved_parent(E, script=PARENT, voice=False):
    """An approved long-form render. With voice=True it runs on a pipeline version that has a 'voice' parameter."""
    c = E["conn"]
    params = None
    if voice:
        with T(E):
            if not c.execute("select 1 from pipeline_definition where name = 'narrated_documentary' and version = 2").fetchone():
                def add_voice(body):
                    body["params"]["voice"] = "en-us+m3"
                    for n in body["nodes"]:
                        if n["id"] == "voice":
                            n["config"]["voice"] = {"param": "voice"}
                engine.edit_pipeline(c, "narrated_documentary", add_voice, actor=OWNER(E))
    pid = render(E, script=script, params=params)
    with T(E):
        package(E, pid)
        review_all(E, pid)
        settle(E, pid)
        decisions.decide_video(c, E["store"], E["ws"], pid, "approve", person=E["owner"])
        assert readiness.compute(c, pid, E["store"], E["ws"])["state"] == "approved"
    return pid


def finish_child(E, vid, *, title_ok=True):
    """Render the variant's child, run Phase 5 review and the variant's checks; what a person does on a clean one."""
    c = E["conn"]
    with T(E):
        pid = VC.start_child(c, E["store"], E["ws"], vid, actor=OWNER(E))
    st = local.run(c, E["store"], E["ws"], pid, E["wid"], max_seconds=600)
    assert st["status"] == "done", st
    with T(E):
        review_all(E, pid)
        v = VC.get(c, vid)
        out = (D.validate if v["kind"] == "derivative" else L.validate)(c, E["store"], E["ws"], vid)
        if title_ok:
            VC.approve_title(c, vid, person=E["owner"])
    return pid, out


# -- Test 1: parent and derivative relationship ---------------------------------------------------------------------

def test_01_derivative_keeps_its_parent_segments_assets_rights_and_pipeline(E):
    c = E["conn"]
    parent = approved_parent(E)
    with T(E):
        planned = D.plan(c, E["store"], E["ws"], parent, fmt="short", limits=SHORT)
        assert planned["candidates"] and planned["planner"] == D.PLANNER and planned["considered"] > len(planned["candidates"])
        cands = [c.execute("select * from derivative_candidate where id = %s", (x,)).fetchone() for x in planned["candidates"]]
        good = next(x for x in cands if not x["context_needed"])
        assert good["evidence"]["retention"]["available"] is False             # never invented before publishing
        assert "no performance is predicted" in good["evidence"]["performance"]
        vid = D.accept(c, E["store"], E["ws"], good["id"], actor=OWNER(E), title="Rings of glass")
    pid, out = finish_child(E, vid)
    with T(E):
        v = VC.get(c, vid)
        p = c.execute("select * from production where id = %s", (pid,)).fetchone()
        par = c.execute("select * from production where id = %s", (parent,)).fetchone()
        assert v["parent_production_id"] == parent and v["parent_root_id"] == parent and str(v["child_production_id"]) == pid
        assert p["parent_id"] is None                                     # a child, not a repair of the parent
        assert [b["parent_beat"] for b in v["source_beats"]] == good["beat_ids"]
        assert v["source_segments"] == good["source_segments"] and v["source_segments"]
        assert set(v["source_asset_ids"]) == set(par["asset_ids"]) and v["rights"]
        assert all(r["rights_basis"] for r in v["rights"].values())
        assert v["pipeline_id"] == par["pipeline_id"] == p["pipeline_id"]        # the parent's pipeline version, same engine
        with pytest.raises(Exception, match="script is fixed"), c.transaction():
            c.execute("update variant set script = script || 'N: an extra line' where id = %s", (vid,))
        assert (p["params"]["width"], p["params"]["height"]) == (180, 320) and v["modifications"]["aspect"] == "vertical"
        plan = __import__("creatoros.review.common", fromlist=["plan"]).plan(c, E["store"], E["ws"], pid)
        assert [b["id"] for b in plan["beats"]] == good["beat_ids"]           # the parent's beat ids, kept
        assert not out["failed"], out
        settle(E, pid)
        st = readiness.compute(c, pid, E["store"], E["ws"]); assert st["state"] == "ready_for_approval", st["reasons"]
        decisions.decide_video(c, E["store"], E["ws"], pid, "approve", person=E["owner"])
        assert VC.sync(c, E["store"], E["ws"], vid)["status"] == "approved"
        hist = [r["kind"] for r in c.execute("select kind from variant_event where variant_id = %s order by created_at", (vid,))]
        assert hist[:2] == ["planned", "production_started"] and "validated" in hist and "title_approved" in hist


# -- Test 2: derivative quality ---------------------------------------------------------------------------------------

def test_02_missing_context_and_an_unfinished_ending_block_approval(E):
    c = E["conn"]
    parent = approved_parent(E)
    with T(E):
        # "It was installed the next year..." alone: it leans on a date given earlier
        cid = D.propose(c, E["store"], E["ws"], parent, ["b07"], fmt="short", actor=OWNER(E), limits=SHORT)
        cand = c.execute("select * from derivative_candidate where id = %s", (cid,)).fetchone()
        assert cand["context_needed"] and any("refers back" in n for n in cand["context_notes"])
        with pytest.raises(VC.VariantError, match="needs context"):
            D.accept(c, E["store"], E["ws"], cid, actor=OWNER(E), title="Installed")
        vid = D.accept(c, E["store"], E["ws"], cid, actor=OWNER(E), title="Installed", keep_context_problem=True)
    pid, out = finish_child(E, vid)
    failed = {f["check"]: f for f in out["failed"]}
    assert "coherent_opening" in failed and failed["coherent_opening"]["severity"] == "critical"
    with T(E):
        settle(E, pid)
        st = readiness.compute(c, pid, E["store"], E["ws"])
        assert st["state"] == "blocked" and any("coherent_opening" in r for r in st["reasons"])
        with pytest.raises(policy.PolicyDenied):
            decisions.decide_video(c, E["store"], E["ws"], pid, "approve", person=E["owner"])
    # an ending that stops on a question nobody answers is incomplete
    with T(E):
        assert "question" in D._ending_problem("Why did the light vanish?") and "mid-thought" in D._ending_problem("And then:")
        assert D._ending_problem("It ended there.") is None


# -- Test 3: duplicate prevention -------------------------------------------------------------------------------------

def test_03_near_identical_candidates_are_detected_and_recorded(E):
    c = E["conn"]
    parent = approved_parent(E)
    with T(E):
        a = D.propose(c, E["store"], E["ws"], parent, ["b05", "b06"], fmt="short", actor=OWNER(E), limits=SHORT)
        b = D.propose(c, E["store"], E["ws"], parent, ["b05", "b06"], fmt="short", actor=OWNER(E), limits=SHORT)
        w = D.propose(c, E["store"], E["ws"], parent, ["b05", "b06", "b07"], fmt="short", actor=OWNER(E), limits=SHORT)
        ra, rb, rw = (c.execute("select * from derivative_candidate where id = %s", (x,)).fetchone() for x in (a, b, w))
        assert ra["status"] == "proposed" and ra["similarity"] == []
        assert rb["status"] == "rejected" and "near-identical" in rb["status_reason"]
        assert rb["similarity"][0]["other"] == a and rb["similarity"][0]["beat_overlap"] == 1.0
        assert rw["status"] == "proposed" and rw["similarity"] and 0.5 <= rw["similarity"][0]["beat_overlap"] < 0.8  # warning
        assert c.execute("select count(*) as n from audit_log where action = 'derivative.candidate' and detail->>'status' ="
                         " 'rejected'").fetchone()["n"] >= 1
        vid = D.accept(c, E["store"], E["ws"], a, actor=OWNER(E), title="Rings")
        with pytest.raises(VC.VariantError, match="rejected: near-identical"):     # the rejected one cannot be used
            D.accept(c, E["store"], E["ws"], b, actor=OWNER(E), title="Rings again")
        # another format with the same beats is still the same content
        h = D.propose(c, E["store"], E["ws"], parent, ["b05", "b06"], fmt="highlight", actor=OWNER(E), limits=SHORT)
        rh = c.execute("select * from derivative_candidate where id = %s", (h,)).fetchone()
        assert rh["status"] == "rejected" and any(x.get("other_variant") for x in rh["similarity"])
        # the planner leaves out runs that overlap a planned derivative
        p2 = D.plan(c, E["store"], E["ws"], parent, fmt="short", limits=SHORT, limit=5)
        for x in p2["candidates"]:
            r = c.execute("select * from derivative_candidate where id = %s", (x,)).fetchone()
            assert r["status"] == "rejected" or not any(s.get("beat_overlap", 0) >= D.DUPLICATE for s in r["similarity"])


# -- Test 4: independent review ---------------------------------------------------------------------------------------

def test_04_a_derivative_with_a_planted_defect_is_rejected_on_its_own(E):
    c = E["conn"]
    parent = approved_parent(E)
    with T(E):
        cid = D.propose(c, E["store"], E["ws"], parent, ["b05", "b06"], fmt="short", actor=OWNER(E), limits=SHORT)
        vid = D.accept(c, E["store"], E["ws"], cid, actor=OWNER(E), title="Rings")
        # a rights change after planning: the parent itself stops being approved, and the derivative is refused
        aid = next(iter(VC.get(c, vid)["rights"]))
        c.execute("update asset set verification = 'rejected', verified_by = 'owner', verified_note = 'licence withdrawn'"
                  " where id = %s", (aid,))
        assert any("rejected" in x for x in VC.rights_drift(c, VC.get(c, vid)))
        with pytest.raises(VC.VariantError, match="not approved"):
            VC.start_child(c, E["store"], E["ws"], vid, actor=OWNER(E))
        c.execute("update asset set verification = 'verified' where id = %s", (aid,))
        # (a used asset's basis cannot change at all: the database refuses it)
        with pytest.raises(Exception, match="register a new asset"), c.transaction():
            c.execute("update asset set rights_basis = 'cc0' where id = %s", (aid,))
        # planted defects in the derivative only: its render loses its captions and comes out landscape
        c.execute("update variant set params = params || '{\"captions\": false, \"width\": 320, \"height\": 180}'"
                  " where id = %s", (vid,))
    pid, out = finish_child(E, vid)
    assert any(f["check"] == "captions_readable" and f["severity"] == "critical" for f in out["failed"])
    assert any(f["check"] == "aspect_ratio" and f["severity"] == "critical" for f in out["failed"])
    with T(E):
        settle(E, pid)
        st = readiness.compute(c, pid, E["store"], E["ws"])
        assert st["state"] == "blocked" and any("captions" in r for r in st["reasons"])
        assert readiness.compute(c, parent, E["store"], E["ws"])["state"] == "approved"   # the parent is untouched
        with pytest.raises(policy.PolicyDenied):
            decisions.decide_video(c, E["store"], E["ws"], pid, "approve", person=E["owner"])
        decisions.decide_video(c, E["store"], E["ws"], pid, "reject", person=E["owner"], note="captions missing")
        assert VC.sync(c, E["store"], E["ws"], vid)["status"] == "rejected"


# -- localisation helpers ---------------------------------------------------------------------------------------------

ESPEAK_LICENCE = dict(licence="GPL-3.0-or-later (espeak-ng)", licence_ref="https://github.com/espeak-ng/espeak-ng/blob/master/COPYING")


def spanish_voice(E, *, verified=True, **kw):
    c = E["conn"]
    args = {"provider": "placeholder_espeak", "voice": "es", "language": "es", "commercial_use": "permitted",
            "note": "test fixture: the owner's decision on espeak-ng output is recorded here for the test only", **ESPEAK_LICENCE,
            **kw}
    vp = L.add_voice(c, actor=OWNER(E), **args)
    if verified:
        L.decide_voice(c, vp, "verified", actor=OWNER(E), note="licence read at the URL on record (test fixture)")
    return vp


def glossary(E):
    for term in ("Fresnel", "Cordouan"):
        L.add_term(E["conn"], actor=OWNER(E), source_language="en", language="es", term=term, rule="keep",
                   note="a name: never translated")


def spanish_variant(E, parent, beats=ES, **kw):
    c = E["conn"]
    with T(E):
        vp = spanish_voice(E)
        glossary(E)
        vid = L.plan(c, E["store"], E["ws"], parent, "es", actor=OWNER(E), title="La lente de Fresnel", voice_profile_id=vp, **kw)
        L.translate(c, E["store"], E["ws"], vid, beats, actor=OWNER(E))
    return vid


# -- Test 5: localisation traceability --------------------------------------------------------------------------------

def test_05_every_translated_beat_maps_back_to_its_source_beat(E):
    c = E["conn"]
    parent = approved_parent(E, voice=True)
    vid = spanish_variant(E, parent)
    with T(E):
        v = VC.get(c, vid)
        assert v["source_language"] == "en" and v["modifications"]["source_language_guess"]["language"] == "en"
        pre = L.check(c, E["store"], E["ws"], vid)
        assert not pre["failed"], pre["failed"]
    pid, out = finish_child(E, vid)
    assert not [f for f in out["failed"] if f["severity"] != "minor"], out["failed"]
    with T(E):
        from creatoros.review import common as RC
        v = VC.get(c, vid)
        par_plan = RC.plan(c, E["store"], E["ws"], parent)
        child_plan = RC.plan(c, E["store"], E["ws"], pid)
        assert [b["beat"] for b in v["source_beats"]] == [b["id"] for b in par_plan["beats"]]
        assert [b["id"] for b in child_plan["beats"]] == [b["id"] for b in par_plan["beats"]]   # one to one, same ids
        tr = L.current(c, vid)
        for b in v["source_beats"]:
            assert tr[b["beat"]]["source_text"] == b["source_text"] and b["text"] == tr[b["beat"]]["text"]
            child = next(x for x in child_plan["beats"] if x["id"] == b["beat"])
            assert child["text"] == tr[b["beat"]]["text"] or b["kind"] == "C"
        assert "Primera luz" in v["script"] and "Fechas" in v["script"]            # on-screen chart text, localised
        assert c.execute("select params from production where id = %s", (pid,)).fetchone()["params"]["voice"] == "es"
        assert "Fresnel propuso anillos de vidrio en 1822." in RC.captions(c, E["store"], E["ws"], pid)


# -- Test 6: translation defects --------------------------------------------------------------------------------------

def test_06_planted_translation_defects_are_found(E):
    c = E["conn"]
    parent = approved_parent(E, voice=True)
    bad = dict(ES)
    bad.pop("b03")                                                                      # missing translation
    bad["b02"] = {"text": "Lighthouses once burned open fires and candles."}             # left untranslated
    bad["b05"] = {"text": "Fresno propuso anillos de vidrio en 1832."}                 # wrong name, altered number
    bad["b06"] = {"text": "Ningún anillo devolvía la luz perdida hacia el mar."}        # negation added: fact reversed
    bad["b07"] = {"text": "Se instaló al año siguiente en Cordouan.", "on_screen": {"title": "Dates", "label0": "Idea",
                                                                                     "label1": "First light"}}
    vid = spanish_variant(E, parent, beats=bad)
    with T(E):
        out = L.check(c, E["store"], E["ws"], vid)
        got = {(r["check_id"], r["beat_id"]) for r in D.latest_checks(c, vid) if r["result"] in ("fail", "warn")}
        assert ("translation_complete", None) in got
        assert ("untranslated_text", "b02") in got
        assert ("names_and_terms", "b05") in got and ("numbers", "b05") in got
        assert ("meaning_negation", "b06") in got
        assert ("on_screen_text", "b07") in got
        assert VC.get(c, vid)["script"] == ""                    # incomplete: nothing can be rendered
        with pytest.raises(VC.VariantError, match="not complete"):
            VC.start_child(c, E["store"], E["ws"], vid, actor=OWNER(E))
        # a correction is a new revision, kept with the first; the fixed translation passes
        L.translate(c, E["store"], E["ws"], vid, {k: ES[k] for k in ("b02", "b03", "b05", "b06", "b07")}, actor=OWNER(E))
        assert L.current(c, vid)["b05"]["revision"] == 2
        assert c.execute("select count(*) as n from translation_beat where variant_id = %s and beat_id = 'b05'",
                         (vid,)).fetchone()["n"] == 2
        assert not [f for f in L.check(c, E["store"], E["ws"], vid)["failed"] if f["severity"] != "minor"]
        assert out["failed"]
        L.translate(c, E["store"], E["ws"], vid, {"b05": {"text": "Fresnel propuso anillos de vidrio en 1832."}}, actor=OWNER(E))
        assert VC.get(c, vid)["script"]                                     # complete, but wrong
        with pytest.raises(VC.VariantError, match="fails its checks: numbers at b05"):
            VC.start_child(c, E["store"], E["ws"], vid, actor=OWNER(E))
        L.translate(c, E["store"], E["ws"], vid, {"b05": ES["b05"]}, actor=OWNER(E))
        with pytest.raises(VC.VariantError, match="evaluation gate"):          # no evaluated translation model exists
            L.translate(c, E["store"], E["ws"], vid, {"b02": "x"}, actor=OWNER(E), source="model")
        # inconsistent terminology across beats, against a glossary rule
        L.add_term(c, actor=OWNER(E), source_language="en", language="es", term="rings", rule="translate_as", target="anillos")
        L.translate(c, E["store"], E["ws"], vid, {"b05": {"text": "Fresnel propuso aros de vidrio en 1822."}}, actor=OWNER(E))
        fails = {f["check"] for f in L.check(c, E["store"], E["ws"], vid)["failed"]}
        assert "names_and_terms" in fails


# -- Test 7: language variant approval --------------------------------------------------------------------------------

def test_07_an_approved_source_does_not_approve_its_translation(E):
    c = E["conn"]
    parent = approved_parent(E, voice=True)
    vid = spanish_variant(E, parent)
    pid, out = finish_child(E, vid, title_ok=False)
    with T(E):
        assert "the variant's own title is not approved" in readiness.compute(c, pid, E["store"], E["ws"])["reasons"]
        VC.approve_title(c, vid, person=E["owner"])
        assert readiness.compute(c, parent, E["store"], E["ws"])["state"] == "approved"
        st = readiness.compute(c, pid, E["store"], E["ws"])
        assert st["state"] != "approved" and VC.sync(c, E["store"], E["ws"], vid)["status"] == "in_review"
        with pytest.raises(policy.PolicyDenied):
            decisions.decide_video(c, E["store"], E["ws"], pid, "approve", person=E["owner"])
        settle(E, pid)                                              # the video review is done ...
        st = readiness.compute(c, pid, E["store"], E["ws"])
        assert st["state"] == "in_review" and any("fluent person" in r for r in st["pending"])   # ... the language is not
        L.language_review(c, vid, person=E["owner"], competence="test fixture: reviewer reads Spanish",
                          note="wording checked line by line against the English")
        assert readiness.compute(c, pid, E["store"], E["ws"])["state"] == "ready_for_approval"
        assert VC.get(c, vid)["status"] != "approved"               # still a person's decision
        decisions.decide_video(c, E["store"], E["ws"], pid, "approve", person=E["owner"])
        assert VC.sync(c, E["store"], E["ws"], vid)["status"] == "approved"


# -- Test 8: voice and licensing -------------------------------------------------------------------------------------

def test_08_a_voice_without_licence_provenance_is_refused(E):
    c = E["conn"]
    parent = approved_parent(E, voice=True)
    with T(E):
        glossary(E)
        none = spanish_voice(E, verified=False, licence="", licence_ref="", commercial_use="unknown")
        unverified = spanish_voice(E, verified=False)
        rejected = spanish_voice(E, verified=False)
        L.decide_voice(c, rejected, "rejected", actor=OWNER(E), note="licence text does not allow commercial use")
        paid = spanish_voice(E, provider="elevenlabs", voice="some-voice")
        noncom = spanish_voice(E, commercial_use="not_permitted")
        for vp, why in ((none, "no licence on record"), (unverified, "no person has checked"), (rejected, "was rejected"),
                        (paid, "paid service"), (noncom, "not shown to permit commercial use")):
            vid = L.plan(c, E["store"], E["ws"], parent, "es", actor=OWNER(E), title="La lente", voice_profile_id=vp)
            L.translate(c, E["store"], E["ws"], vid, ES, actor=OWNER(E))
            assert any(why in p for p in L.voice_problems(c, VC.get(c, vid))), (why, L.voice_problems(c, VC.get(c, vid)))
            with pytest.raises(VC.VariantError, match="voice cannot be used|paid steps"):
                VC.start_child(c, E["store"], E["ws"], vid, actor=OWNER(E))
            assert VC.get(c, vid)["child_production_id"] is None
            c.execute("update variant set status = 'cancelled' where id = %s", (vid,))
    with pytest.raises(Exception, match="voice_profile_check"):        # the database refuses a licence claim with no source
        with T(E):
            c.execute("insert into voice_profile (workspace_id, provider, voice, language, commercial_use, author_kind,"
                      " author_ref) values (app_workspace(), 'x', 'y', 'es', 'permitted', 'person', %s)", (E["owner"],))
    with T(E):                                                        # a pipeline version without a voice parameter
        old = render(E, script=PARENT)
        assert old
    with pytest.raises(VC.VariantError, match="no 'voice' parameter|not approved"):
        with T(E):
            L.plan(c, E["store"], E["ws"], old, "es", actor=OWNER(E), title="x", voice_profile_id=none)


# -- supervised autonomy helpers --------------------------------------------------------------------------------------

def supervised(E, channel="ch", per_day=20):
    c = E["conn"]
    with T(E):
        risk.set_mode(c, E[channel], "supervised", person=E["owner"])
        for a in ("production.start", "autonomy.run.start"):
            risk.authorise(c, E[channel], a, person=E["owner"], max_per_day=per_day)


def planned_derivative(E, parent, beats=("b05", "b06"), title="Rings of glass", keep=False):
    c = E["conn"]
    with T(E):
        cid = D.propose(c, E["store"], E["ws"], parent, list(beats), fmt="short", actor=OWNER(E), limits=SHORT)
        return D.accept(c, E["store"], E["ws"], cid, actor=OWNER(E), title=title, keep_context_problem=keep)


def consent_for(E, vids, channel="ch", **kw):
    with T(E):
        return BC.give(E["conn"], person=E["owner"], channel_id=E[channel], actions=["production.start", "autonomy.run.start"],
                       variant_ids=vids, statement="Make these variants for review; nothing is to be published", **kw)


def run_for(E, vids, consent=None, actor=None, channel="ch"):
    with T(E):
        return R.start(E["conn"], channel_id=E[channel], variant_ids=vids, actor=actor or OWNER(E), consent_id=consent)


def advance(E, rid, **kw):
    return R.advance(E["conn"], E["store"], E["ws"], rid, E["wid"], **kw)


# -- Test 9: supervised workflow ----------------------------------------------------------------------------------------

def test_09_a_supervised_run_does_every_step_and_records_it(E):
    c = E["conn"]
    parent = approved_parent(E)
    supervised(E)
    vid = planned_derivative(E, parent)
    cid = consent_for(E, [vid])
    rid = run_for(E, [vid], consent=cid, actor=("step", "schedule"))       # the system itself starts it, under consent
    out = advance(E, rid)
    assert out["status"] == "completed", out
    with T(E):
        h = R.history(c, rid)
        names = [s["step_key"].split(":")[1] for s in h["steps"]]
        assert names == list(R.STEPS_FULL) and all(s["status"] == "done" for s in h["steps"])
        by = {s["step_key"].split(":")[1]: s for s in h["steps"]}
        assert by["permissions"]["permissions"][0]["outcome"] == "allow" and by["permissions"]["consent"]["checked"]
        assert by["start"]["consent"]["recorded_use"] and by["start"]["inputs"]["pipeline"].startswith("narrated_documentary@")
        assert by["start"]["permissions"][0]["decision"]
        assert by["render"]["resources"]["step_runs"] > 0 and by["render"]["resources"]["cost_micros"] == 0
        assert by["resources"]["resources"]["workload"]["cost_micros"] == 0
        assert by["validate"]["validation"]["checks"] and by["review"]["models"]["reviewer"]
        assert by["approval_request"]["external"] and by["approval_request"]["outputs"]["notification"]
        v = VC.get(c, vid)
        assert v["status"] == "in_review"                                     # never approved by the run
        assert readiness.compute(c, v["child_production_id"], E["store"], E["ws"])["state"] != "approved"
        uses = BC.state(c, cid)["uses"]
        assert {u["action"] for u in uses} == {"production.start", "autonomy.run.start"}
        assert c.execute("select count(*) as n from notification where kind = 'autonomy' and dedupe_key like %s",
                         (f"autonomy:{rid}%",)).fetchone()["n"] == 1
        acts = {r["action"] for r in c.execute("select action from audit_log where subject in (%s, %s, %s)",
                                               (str(rid), str(vid), str(v["child_production_id"])))}
        assert {"autonomy.run_started", "autonomy.run_status", "variant.production_started", "variant.validated",
                "production.started"} <= acts
        assert audit.verify(c) == (True, None)
    assert advance(E, rid)["status"] == "completed"                           # again: nothing is repeated
    with T(E):
        assert len(R.steps(c, rid)) == len(R.STEPS_FULL)
        with pytest.raises(Exception, match="never redone"), c.transaction():
            c.execute("update autonomy_step set status = 'started' where run_id = %s and step_key like '%%:start'", (rid,))


# -- Test 10: human intervention ---------------------------------------------------------------------------------------

def test_10_uncertain_and_failed_steps_pause_with_actionable_requests(E):
    c = E["conn"]
    parent = approved_parent(E, voice=True)
    supervised(E)
    vid = planned_derivative(E, parent, beats=("b07",), title="Installed", keep=True)    # needs context it lacks
    cid = consent_for(E, [vid])
    rid = run_for(E, [vid], consent=cid)
    out = advance(E, rid)
    assert out["status"] == "waiting_human", out
    with T(E):
        (i,) = INT.open_for(c, run_id=rid)
        assert i["kind"] == "low_confidence"
        for f in ("what_happened", "why", "decision_needed", "if_no_action"):
            assert len(i[f]) >= 10
        assert i["evidence"]["problems"] and set(i["options"]) >= {"retry", "accept", "skip"}
        assert VC.get(c, vid)["status"] == "blocked"
    assert advance(E, rid)["status"] == "waiting_human"             # nothing moves while a person is needed
    with T(E):
        assert [x["id"] for x in INT.open_for(c, run_id=rid)] == [i["id"]]
        assert {s["step_key"].split(":")[1]: s["attempts"] for s in R.steps(c, rid)}["preflight"] == 1
        with pytest.raises(INT.InterventionError, match="choose one of"):
            INT.resolve(c, i["id"], "publish", person=E["owner"], note="publish it anyway")
        INT.resolve(c, i["id"], "accept", person=E["editor"], note="go on; its own checks will decide")
    out = advance(E, rid)                                    # renders, then its own checks fail: paused again
    assert out["status"] == "waiting_human", out
    with T(E):
        (j,) = INT.open_for(c, run_id=rid)
        assert j["kind"] == "failed_validation" and "coherent_opening" in j["why"]
        assert any(x["check"] == "coherent_opening" for x in j["evidence"]["checks"])
        steps = {s["step_key"].split(":")[1]: s["status"] for s in R.steps(c, rid)}
        assert steps["decide"] == "waiting_human" and "approval_request" not in steps
        INT.resolve(c, j["id"], "skip", person=E["editor"], note="drop it: the opening needs the date")
    assert advance(E, rid)["status"] == "cancelled"                         # its only variant was skipped
    with T(E):
        assert VC.get(c, vid)["status"] == "cancelled"
        assert VC.get(c, vid)["child_production_id"] is not None             # finished work is kept
    # a localisation with a wrong number stops before anything is voiced
    bad = dict(ES, b05={"text": "Fresnel propuso anillos de vidrio en 1832."})
    lv = spanish_variant(E, parent, beats=bad)
    cid2 = consent_for(E, [lv])
    rid2 = run_for(E, [lv], consent=cid2)
    assert advance(E, rid2)["status"] == "waiting_human"
    with T(E):
        (k,) = INT.open_for(c, run_id=rid2)
        assert k["kind"] == "uncertain_fact" and "numbers" in k["why"]
        assert VC.get(c, lv)["child_production_id"] is None


# -- Test 11: batch consent ---------------------------------------------------------------------------------------------

def test_11_only_a_valid_batch_consent_is_accepted(E, two_workspaces):
    c = E["conn"]
    parent = approved_parent(E)
    supervised(E)
    supervised(E, channel="ch2")
    vid = planned_derivative(E, parent)
    other = planned_derivative(E, parent, beats=("b02", "b03"), title="Fire and candles")

    def decide(consent, variant=vid, channel="ch", action="production.start"):
        with T(E):
            return policy.decide(c, action=action, actor_kind="step", actor_ref="autonomy", context={
                "channel_id": E[channel], "autonomy_run_id": "r", "consent_id": consent, "variant_id": variant})

    assert decide(None).outcome == "deny" and "no batch consent" in decide(None).reasons[0]          # missing
    good = consent_for(E, [vid])
    assert decide(good).outcome == "allow"                                                              # valid
    assert "not covered" in decide(good, variant=other).reasons[0]                                      # another subject
    assert "another channel" in decide(good, channel="ch2").reasons[0]                                 # another channel
    with T(E):
        risk.authorise(c, E["ch"], "repair.apply", person=E["owner"], max_per_day=5)
    assert "does not cover repair.apply" in decide(good, action="repair.apply").reasons[0]             # another action
    with T(E):                                                                                           # expired
        d = c.execute("select policy_decision_id from batch_consent where id = %s", (good,)).fetchone()["policy_decision_id"]
        old = c.execute("insert into batch_consent (workspace_id, channel_id, actions, pipelines, subjects, max_uses, statement,"
                        " scope_hash, expires_at, policy_decision_id, created_at, author_kind, author_ref) select workspace_id,"
                        " channel_id, actions, pipelines, subjects, max_uses, statement, scope_hash, now() - interval '1 hour',"
                        " policy_decision_id, now() - interval '2 hours', 'person', author_ref from batch_consent where id = %s"
                        " returning id", (good,)).fetchone()["id"]
    assert "expired" in decide(str(old)).reasons[0]
    with T(E):                                                                                           # spent
        one = BC.give(c, person=E["owner"], channel_id=E["ch"], actions=["production.start"], variant_ids=[vid, other],
                      statement="Only one of these, whichever comes first", max_uses=1)
        BC.record_use(c, one, "production.start", other, run_id=None, decision_id=d)
    assert "spent" in decide(one).reasons[0]
    with T(E):                                                                                           # revoked
        BC.revoke(c, good, person=E["owner"], reason="changed my mind")
        with pytest.raises(Exception, match="stays withdrawn"):
            with c.transaction():
                c.execute("update batch_consent set revoked_at = null, revoked_by = null where id = %s", (good,))
    assert "withdrawn" in decide(good).reasons[0]
    with T(E):                                                                                           # cannot widen
        fresh = consent_for(E, [vid])
        with pytest.raises(Exception, match="cannot be changed"):
            with c.transaction():
                c.execute("update batch_consent set actions = array['production.start', 'publish.execute'] where id = %s",
                          (fresh,))
        with pytest.raises(BC.ConsentError, match="publishing has its own"):
            BC.give(c, person=E["owner"], channel_id=E["ch"], actions=["publish.execute"], variant_ids=[vid],
                    statement="publish them all for me please")
        with pytest.raises(policy.PolicyDenied, match="owner"):
            BC.give(c, person=E["editor"], channel_id=E["ch"], actions=["production.start"], variant_ids=[vid],
                    statement="editor trying to consent")
        with pytest.raises(Exception, match="batch_consent_author_kind_check"):
            with c.transaction():
                c.execute("insert into batch_consent (workspace_id, channel_id, actions, pipelines, subjects, max_uses,"
                          " statement, scope_hash, expires_at, policy_decision_id, author_kind, author_ref) select"
                          " workspace_id, channel_id, actions, pipelines, subjects, max_uses, statement, scope_hash, expires_at,"
                          " policy_decision_id, 'step', 'autonomy' from batch_consent where id = %s", (fresh,))
    assert decide(fresh).outcome == "allow"
    # forged: another workspace's consent id is not a consent here
    b = two_workspaces[1]
    with db.tenant(c, b["ws"]):
        assert policy.decide(c, action="production.start", actor_kind="step", actor_ref="autonomy", context={
            "channel_id": b["channels"][0], "autonomy_run_id": "r", "consent_id": fresh, "variant_id": vid}
        ).reasons[0].startswith("batch consent: the batch consent does not exist")
    with T(E):
        assert c.execute("select count(*) as n from audit_log where action like 'batch_consent.%%'").fetchone()["n"] >= 4


# -- Test 12: consent invalidation ---------------------------------------------------------------------------------------

from tests.test_publishing import P, YT, approved_video, make_package, sim, token_key  # noqa: E402,F401  fixtures


def test_12_a_material_change_voids_the_consent(P):
    c = P["conn"]
    pid = approved_video(P)
    pkg = make_package(P, pid)
    with db.tenant(c, P["ws"]):
        PK.approve(c, pkg, person=P["owner"])
        controls.give_consent(c, [pkg], person=P["owner"], statement="Publish exactly this one, as shown")
        item, why = controls.consent_for(c, PK.get(c, pkg))
        assert item is not None and not why                          # valid: covers the exact package
        scope = item["scope"]
        assert {"render", "channel", "title", "visibility", "publish_at_utc", "thumbnail", "localizations", "disclosure"} <= set(scope)
    # each material detail, changed: a different title, visibility or schedule is a new package version
    for change in ({"title": "A Different Title for the Same Video"}, {"visibility": "private", "publish_at": None},
                   {"publish_at": (__import__("datetime").datetime.now(__import__("datetime").timezone.utc)
                                   + __import__("datetime").timedelta(days=5)).isoformat()},
                   {"description": "Another description entirely."}):
        newer = make_package(P, pid, **change)
        with db.tenant(c, P["ws"]):
            _, why = controls.consent_for(c, PK.get(c, pkg))
            assert why and "newer version" in why[0], (change, why)
            _, why2 = controls.consent_for(c, PK.get(c, newer))
            assert why2 == ["no consent covers this video's publishing details"]
    # a different localisation: the translation the package carried loses its approval
    with db.tenant(c, P["ws"]):
        tid = PK.add_translation(c, pid, "es", "Por qué los anillos de Fresnel", "Cómo una lente cambió las costas.",
                                 actor=OWNER(P))
        PK.approve_translation(c, tid, person=P["owner"])
    loc = make_package(P, pid, translations=[tid])
    with db.tenant(c, P["ws"]):
        PK.approve(c, loc, person=P["owner"])
        controls.give_consent(c, [loc], person=P["owner"], statement="Publish with the Spanish title, as shown")
        assert controls.consent_for(c, PK.get(c, loc))[0] is not None
        c.execute("insert into approval (workspace_id, subject_type, subject_id, decision, note, author_kind, author_ref,"
                  " policy_decision_id) values (app_workspace(), 'translation', %s, 'revoked', 'wrong word', 'person', %s, %s)",
                  (tid, P["owner"], policy.decide(c, action="publish.translation.approve", actor_kind="person",
                                                   actor_ref=P["owner"], context={"subject_id": str(tid)}).id))
        _, why = controls.consent_for(c, PK.get(c, loc))
        assert why and "es translation" in why[0]
        # a different disclosure decision, and a material change to the approved content (a repair render)
        from creatoros.review.common import ReviewError
        with pytest.raises(ReviewError, match="es translation"):        # nor can it be consented to again as it is
            controls.give_consent(c, [loc], person=P["owner"], statement="consent again to the changed details")
    with db.tenant(c, P["ws"]):
        repair = engine.revise(c, P["store"], P["ws"], pid, script=None, params={"fps": 12}, actor=OWNER(P))
    with db.tenant(c, P["ws"]):
        assert c.execute("select count(*) as n from publish_consent_item where package_id in (select id from publish_package"
                         " where production_id = %s)", (repair,)).fetchone()["n"] == 0     # a new render has no consent
    # and a supervised run's batch consent: a variant whose title changes is no longer covered
    parent = pid
    with db.tenant(c, P["ws"]):
        cid = D.propose(c, P["store"], P["ws"], parent, _first_two(c, P, parent), fmt="short",
                        actor=OWNER(P), limits=SHORT)
        vid = D.accept(c, P["store"], P["ws"], cid, actor=OWNER(P), title="A short", keep_context_problem=True)
        bc = BC.give(c, person=P["owner"], channel_id=P["ch"], actions=["production.start"], variant_ids=[vid],
                     statement="Make this one short for review")
        assert BC.problems(c, "production.start", {"consent_id": bc, "channel_id": P["ch"], "variant_id": vid}) == []
        c.execute("update variant set title = 'A different short' where id = %s", (vid,))
        assert any("changed after consent" in x for x in
                   BC.problems(c, "production.start", {"consent_id": bc, "channel_id": P["ch"], "variant_id": vid}))


def _first_two(c, P, parent):
    from creatoros.review import common as RC
    beats = [b["id"] for b in RC.plan(c, P["store"], P["ws"], parent)["beats"] if b["kind"] == "N"]
    return beats[:2]


# -- Test 13: global stop switch ---------------------------------------------------------------------------------------

def test_13_the_stop_switch_halts_a_run_and_keeps_finished_work(E, dsn, monkeypatch):
    c = E["conn"]
    parent = approved_parent(E)
    supervised(E)
    vid = planned_derivative(E, parent)
    cid = consent_for(E, [vid])
    rid = run_for(E, [vid], consent=cid)
    real, n = local.work_one, {"k": 0}

    def work_then_stop(*a, **kw):                  # a person engages the stop switch while the render is under way
        out = real(*a, **kw)
        n["k"] += 1
        if n["k"] == 3:
            with db.connect(dsn) as other, db.tenant(other, E["ws"]):
                risk.engage_stop(other, person=E["editor"], reason="something looks wrong on the channel", channel_id=E["ch"])
        return out
    monkeypatch.setattr(local, "work_one", work_then_stop)
    out = advance(E, rid)
    monkeypatch.setattr(local, "work_one", real)
    assert out["status"] == "stopped" and "something looks wrong" in out["reason"]
    with T(E):
        v = VC.get(c, vid)
        p = c.execute("select * from production where id = %s", (v["child_production_id"],)).fetchone()
        assert p["status"] == "held"                                          # in-progress work is paused, not lost
        done_runs = c.execute("select count(*) as n from step_run where production_id = %s and status = 'done'",
                              (p["id"],)).fetchone()["n"]
        assert done_runs >= 1
        st = {s["step_key"].split(":")[1]: s["status"] for s in R.steps(c, rid)}
        assert st["start"] == "done" and st["render"] == "held"
        (i,) = [x for x in INT.open_for(c, run_id=rid) if x["kind"] == "stop_switch"]
        assert "something looks wrong" in i["why"]
        for a in ("production.start", "autonomy.run.start", "repair.apply"):            # new restricted actions stop
            d = policy.decide(c, action=a, actor_kind="step", actor_ref="autonomy",
                              context={"channel_id": E["ch"], "autonomy_run_id": str(rid), "consent_id": cid, "variant_id": vid})
            assert d.outcome == "deny" and "stop switch" in d.reasons[0]
    with pytest.raises((R.RunError, policy.PolicyDenied), match="engaged"):
        with T(E):
            R.resume(c, rid, person=E["editor"], note="carry on")
    assert advance(E, rid)["status"] == "stopped"                            # nothing moves while it is on
    with pytest.raises(policy.PolicyDenied, match="owner"):
        with T(E):
            risk.release_stop(c, person=E["editor"], reason="looks fine", channel_id=E["ch"])
    with T(E):
        risk.release_stop(c, person=E["owner"], reason="checked: false alarm", channel_id=E["ch"])
        R.resume(c, rid, person=E["editor"], note="released by the owner")
    with pytest.raises(policy.PolicyDenied, match="owner"):
        with T(E):
            INT.resolve(c, i["id"], "retry", person=E["editor"], note="editor closing the stop switch request")
    with T(E):
        INT.resolve(c, i["id"], "retry", person=E["owner"], note="released and resumed")
    out = advance(E, rid)
    assert out["status"] == "completed", out
    with T(E):
        after = c.execute("select count(*) as n from step_run where production_id = %s", (p["id"],)).fetchone()["n"]
        assert c.execute("select count(*) as n from step_run where production_id = %s and status = 'done'",
                         (p["id"],)).fetchone()["n"] >= done_runs                  # the finished steps were kept, not redone
        assert after == c.execute("select count(distinct (node_id, item)) as n from step_run where production_id = %s",
                                  (p["id"],)).fetchone()["n"]
        assert c.execute("select count(*) as n from production where id in (select child_production_id from variant where"
                         " id = %s)", (vid,)).fetchone()["n"] == 1
        reasons = c.execute("select reason, state from stop_switch order by created_at").fetchall()
        assert [r["state"] for r in reasons][-2:] == ["engaged", "released"] and all(r["reason"] for r in reasons)


# -- Test 14: worker failure recovery -----------------------------------------------------------------------------------

def _advance_in_process(E, dsn, rid, crash):
    env = {**os.environ, "CREATOROS_DSN": dsn, "CREATOROS_FILES_SECRET": "s" * 32, "CREATOROS_AUTONOMY_CRASH": crash}
    return subprocess.run([sys.executable, "-m", "creatoros.autonomy.cli", "advance", str(E["ws"]), str(rid), str(E["wid"]),
                           "--store", str(E["tmp"] / "files")], env=env, capture_output=True, text=True, timeout=600)


def test_14_a_killed_run_resumes_without_repeating_work_or_outside_actions(E, dsn):
    c = E["conn"]
    parent = approved_parent(E)
    supervised(E)
    vid = planned_derivative(E, parent)
    cid = consent_for(E, [vid])
    rid = run_for(E, [vid], consent=cid)
    p1 = _advance_in_process(E, dsn, rid, "render:mid")                   # killed in the middle of the render
    assert p1.returncode == 137, p1.stderr[-2000:]
    with T(E):
        st = {s["step_key"].split(":")[1]: s for s in R.steps(c, rid)}
        assert st["start"]["status"] == "done" and st["render"]["status"] == "started"
        prod = VC.get(c, vid)["child_production_id"]
        before = c.execute("select count(*) as n from step_run where production_id = %s and status = 'done'", (prod,)).fetchone()["n"]
        assert before >= 1
        c.execute("update task set lease_until = now() - interval '1 second' where status = 'leased'")   # the dead lease ends
    p2 = _advance_in_process(E, dsn, rid, "approval_request:after_begin")  # restarted; killed again after the outside step began
    assert p2.returncode == 137, p2.stderr[-2000:]
    with T(E):
        st = {s["step_key"].split(":")[1]: s for s in R.steps(c, rid)}
        assert st["render"]["status"] == "done" and st["approval_request"]["status"] == "started"
    p3 = _advance_in_process(E, dsn, rid, "")                             # restarted again: reconciled, finished
    assert p3.returncode == 0, p3.stderr[-2000:]
    with T(E):
        st = {s["step_key"].split(":")[1]: s for s in R.steps(c, rid)}
        assert all(s["status"] == "done" for s in st.values()) and len(st) == len(R.STEPS_FULL)
        assert st["start"]["attempts"] == 1                                # the production was started once
        assert c.execute("select count(*) as n from policy_decision where action = 'production.start' and outcome = 'allow'"
                         " and inputs->>'variant_id' = %s and coalesce(inputs->>'dry_run', '') <> 'true'",
                         (str(vid),)).fetchone()["n"] == 1
        assert c.execute("select count(*) as n from variant where child_production_id is not null and id = %s",
                         (vid,)).fetchone()["n"] == 1
        assert c.execute("select count(*) as n from production where title = %s and created_at > (select created_at from"
                         " variant where id = %s)", ("Rings of glass", vid)).fetchone()["n"] == 1
        assert c.execute("select count(*) as n from step_run where production_id = %s", (prod,)).fetchone()["n"] == \
            c.execute("select count(distinct (node_id, item)) as n from step_run where production_id = %s", (prod,)).fetchone()["n"]
        assert c.execute("select count(*) as n from notification where dedupe_key = %s",
                         (st["approval_request"]["idempotency_key"],)).fetchone()["n"] == 1       # the outside action: once
        assert st["approval_request"]["attempts"] == 1 and st["approval_request"]["outputs"]["reconciled"] in (True, False)
        assert c.execute("select status from production where id = %s", (prod,)).fetchone()["status"] == "done"
        assert BC.state(c, cid)["uses"] and len({(u["action"], u["subject_id"]) for u in BC.state(c, cid)["uses"]}) == \
            len(BC.state(c, cid)["uses"])


# -- Test 15: resource controls -----------------------------------------------------------------------------------------

def test_15_over_capacity_or_paid_work_is_queued_blocked_or_sent_to_a_person(E):
    c = E["conn"]
    parent = approved_parent(E)
    supervised(E)
    vid = planned_derivative(E, parent)
    cid = consent_for(E, [vid])
    with T(E):
        R.set_limits(c, E["ch"], person=E["owner"], max_active_runs=1, max_jobs_per_day=0, failure_budget_per_day=3,
                     max_render_minutes_per_job=30, reason="no new productions today")
        with pytest.raises(policy.PolicyDenied, match="owner"):
            R.set_limits(c, E["ch"], person=E["editor"], max_active_runs=9, max_jobs_per_day=99, failure_budget_per_day=9,
                         max_render_minutes_per_job=999, reason="editor raising limits")
    rid = run_for(E, [vid], consent=cid)
    assert advance(E, rid)["status"] == "waiting_human"
    with T(E):
        (i,) = INT.open_for(c, run_id=rid)
        assert i["kind"] == "capacity" and "limit is 0" in i["why"] and VC.get(c, vid)["status"] == "queued"
        assert VC.get(c, vid)["child_production_id"] is None                 # nothing started
        R.cancel(c, rid, person=E["editor"], reason="try again with other limits")
        R.set_limits(c, E["ch"], person=E["owner"], max_active_runs=1, max_jobs_per_day=5, failure_budget_per_day=3,
                     max_render_minutes_per_job=30, reason="back to normal")
        # paid work: a variant whose voice would be a paid service
        c.execute("update variant set params = params || '{\"voice_provider\": \"elevenlabs\"}' where id = %s", (vid,))
        cid2 = BC.give(c, person=E["owner"], channel_id=E["ch"], actions=["production.start"], variant_ids=[vid],
                       statement="Try this one again for review")
        c.execute("update worker set revoked_at = now() where id = %s", (E["wid"],))     # and no worker is available
    rid2 = run_for(E, [vid], consent=cid2)
    assert advance(E, rid2)["status"] == "waiting_human"
    with T(E):
        (j,) = INT.open_for(c, run_id=rid2)
        assert j["kind"] == "unusual_cost" and "paid steps" in j["why"] and "no worker is available" in j["why"]
        assert "retry" in j["options"] and "accept" not in j["options"]      # money is never just accepted here
        with pytest.raises(VC.VariantError, match="paid steps"):
            VC.start_child(c, E["store"], E["ws"], vid, actor=OWNER(E))
        with pytest.raises(policy.PolicyDenied, match="no monthly budget|exceeds"):  # and any spend is refused centrally
            policy.commit_spend(c, provider="elevenlabs", item="voice", amount_micros=20_000, currency="USD",
                                basis="test", actor_kind="step", actor_ref="autonomy", channel_id=E["ch"])
        assert c.execute("select coalesce(sum(amount_micros), 0) as s from cost_entry").fetchone()["s"] == 0
        # review capacity and the weekly upload target are planning limits too
        c.execute("update capacity_setting set review_hours_per_week = 0")
        pf = R.portfolio(c, E["ch"])
        assert pf["review_hours_needed"] > pf["review_hours_available"] and "not permission to publish" in pf["upload_target_note"]
        c.execute("update worker set revoked_at = null where id = %s", (E["wid"],))


# -- Test 16: publishing lock -------------------------------------------------------------------------------------------

def test_16_publishing_stays_locked_through_every_route(P, dsn):
    from creatoros.publishing import jobs
    c = P["conn"]
    pid = approved_video(P)
    with db.tenant(c, P["ws"]):
        assert controls.locked(c)
        for who in (("step", "autonomy"), ("person", P["owner"])):
            for a in ("publish.execute", "publish.video", "publish.schedule", "publish.unlock"):
                assert policy.decide(c, action=a, actor_kind=who[0], actor_ref=who[1],
                                     context={"channel_id": P["ch"], "autonomy_run_id": "r"}).outcome == "deny"
        with pytest.raises(Exception, match="only"):
            risk.authorise(c, P["ch"], "publish.execute", person=P["owner"], max_per_day=5)   # never authorisable
        with pytest.raises(BC.ConsentError):
            BC.give(c, person=P["owner"], channel_id=P["ch"], actions=["publish.execute"], variant_ids=[uuid.uuid4()],
                    statement="publish everything in the batch")
        with pytest.raises(policy.PolicyDenied, match="no real publishing connection"):
            controls.unlock(c, person=P["owner"], reason="supervised runs want it", phrase=controls.UNLOCK_PHRASE)
        risk.set_mode(c, P["ch"], "restricted", person=P["owner"])
        assert policy.decide(c, action="publish.execute", actor_kind="step", actor_ref="autonomy",
                             context={"channel_id": P["ch"]}).outcome == "deny"
    pkg = make_package(P, pid)
    with db.tenant(c, P["ws"]):
        PK.approve(c, pkg, person=P["owner"])
        controls.give_consent(c, [pkg], person=P["owner"], statement="Publish this exactly as shown")
        jid = jobs.create(c, pkg, target="youtube", actor=OWNER(P))
        with pytest.raises(policy.PolicyDenied, match="publishing is locked"):
            jobs.queue(c, jid, actor=OWNER(P))
        out = jobs.run_job(c, P["store"], P["ws"], jid, http_for=P["http_for"], app_for=P["app_for"])
        assert out["refused"] and "locked" in out["reason"]
        assert R.STEPS_FULL[-1] == "approval_request" and not any("publish" in s for s in R.STEPS_FULL)
        assert c.execute("select count(*) as n from quota_call where target = 'youtube'").fetchone()["n"] == 0
        assert c.execute("select count(*) as n from upload_job where target = 'youtube' and yt_video_id is not null"
                         ).fetchone()["n"] == 0
        assert controls.locked(c)


# -- Test 17: permissions -----------------------------------------------------------------------------------------------

def test_17_other_workspaces_channels_and_roles_are_refused(E, two_workspaces):
    c = E["conn"]
    parent = approved_parent(E)
    vid = planned_derivative(E, parent)
    cid = consent_for(E, [vid])
    rid = run_for(E, [vid], consent=None)
    b = two_workspaces[1]
    with db.tenant(c, b["ws"]):                                       # another workspace sees none of it
        for tbl in ("variant", "derivative_candidate", "batch_consent", "autonomy_run", "autonomy_step", "intervention",
                    "voice_profile", "translation_beat", "variant_check"):
            assert c.execute(f"select count(*) as n from {tbl}").fetchone()["n"] == 0, tbl
        with pytest.raises(VC.VariantError):
            VC.get(c, vid)
        with pytest.raises(R.RunError):
            R.get(c, rid)
    with T(E):                                                           # the editor has no access to the second channel
        assert not __import__("creatoros.auth", fromlist=["x"]).may_reach_channel(c, E["editor"], E["ch2"])
        with pytest.raises(R.RunError, match="another channel"):
            R.start(c, channel_id=E["ch2"], variant_ids=[vid], actor=("person", E["editor"]))
        with pytest.raises(policy.PolicyDenied, match="no access to that channel"):
            policy.enforce(c, action="autonomy.run.start", actor_kind="person", actor_ref=E["editor"],
                           context={"channel_id": E["ch2"]})
        with pytest.raises(policy.PolicyDenied, match="no access to that channel"):
            policy.enforce(c, action="derivative.decide", actor_kind="person", actor_ref=E["editor"],
                           context={"channel_id": E["ch2"]})
        reviewer = c.execute("insert into user_account (workspace_id, email, display_name, author_kind, author_ref) values"
                             " (app_workspace(), %s, 'Rev', 'step', 't') returning id",
                             (f"rev-{uuid.uuid4().hex[:6]}@example.test",)).fetchone()["id"]
        c.execute("insert into membership (workspace_id, user_id, role, author_kind, author_ref) values (app_workspace(), %s,"
                  " 'reviewer', 'step', 't')", (reviewer,))
        __import__("creatoros.auth", fromlist=["x"]).grant_channel(c, by_user=E["owner"], user_id=reviewer, channel_id=E["ch"])
        with pytest.raises(policy.PolicyDenied, match="editor"):
            R.start(c, channel_id=E["ch"], variant_ids=[vid], actor=("person", str(reviewer)))
        with pytest.raises(policy.PolicyDenied, match="editor"):
            policy.enforce(c, action="derivative.decide", actor_kind="person", actor_ref=str(reviewer),
                           context={"channel_id": E["ch"]})
        with pytest.raises(policy.PolicyDenied, match="owner"):
            BC.revoke(c, cid, person=E["editor"], reason="editor withdrawing")
        with pytest.raises(policy.PolicyDenied):                     # the system cannot make a person's decisions
            policy.enforce(c, action="variant.title.approve", actor_kind="step", actor_ref="autonomy",
                           context={"subject_id": vid})
        # a revoked membership is respected: the consent of a former owner stops working
        assert BC.problems(c, "production.start", {"consent_id": cid, "channel_id": E["ch"], "variant_id": vid}) == []
        c.execute("update membership set revoked_at = now() where user_id = %s", (E["owner"],))
        assert any("no longer the owner" in x for x in
                   BC.problems(c, "production.start", {"consent_id": cid, "channel_id": E["ch"], "variant_id": vid}))
        c.execute("update membership set revoked_at = null where user_id = %s", (E["owner"],))
    # workers never hold the database: the render goes through the broker; burst workers get no database address
    import inspect
    from creatoros.worker import runtime
    assert "CREATOROS_DSN" not in inspect.getsource(runtime) and "psycopg" not in inspect.getsource(runtime)


# -- Test 18: audit trail ----------------------------------------------------------------------------------------------

def test_18_a_derivative_and_a_localisation_leave_a_complete_audit_trail(E):
    c = E["conn"]
    parent = approved_parent(E, voice=True)
    supervised(E)
    dv = planned_derivative(E, parent)
    lv = spanish_variant(E, parent)
    for vids in ([dv], [lv]):
        cid = consent_for(E, vids)
        rid = run_for(E, vids, consent=cid)
        assert advance(E, rid)["status"] == "completed"
    with T(E):
        acts = [r["action"] for r in c.execute("select action from audit_log order by seq")]
        for need in ("derivative.candidate", "variant.planned", "voice.registered", "voice.verified", "glossary.term_added",
                     "variant.translated", "batch_consent.given", "autonomy.run_started", "variant.production_started",
                     "production.started", "review.similarity", "variant.validated", "readiness.changed", "autonomy.run_status"):
            assert need in acts, need
        for vid in (dv, lv):
            child = VC.get(c, vid)["child_production_id"]
            d = c.execute("select * from policy_decision where action = 'production.start' and outcome = 'allow' and"
                          " inputs->>'variant_id' = %s and author_kind = 'step' and coalesce(inputs->>'dry_run', '') <> 'true'",
                          (str(vid),)).fetchone()
            assert d is not None and d["inputs"]["consent_id"] and d["inputs"]["autonomy_run_id"]   # who, under what
            steps = c.execute("select * from autonomy_step where subject_id = %s order by seq", (vid,)).fetchall()
            for s in steps:
                assert s["author_kind"] == "step" and s["status"] == "done" and s["finished_at"]
            by = {s["step_key"].split(":")[1]: s for s in steps}
            assert by["start"]["inputs"]["parent"] == str(parent) and by["start"]["outputs"]["production"] == str(child)
            assert by["render"]["resources"] and by["validate"]["validation"] and by["permissions"]["permissions"]
        assert audit.verify(c) == (True, None)


# -- supporting tests (beyond the 19 required) -------------------------------------------------------------------------

def test_s1_subtitles_localisation_is_timed_to_the_parent_and_approved_on_its_own(E):
    c = E["conn"]
    parent = approved_parent(E)
    with T(E):
        glossary(E)
        vid = L.plan(c, E["store"], E["ws"], parent, "es", actor=OWNER(E), title="La lente (subtítulos)", kind="subtitles")
        L.translate(c, E["store"], E["ws"], vid, ES, actor=OWNER(E))
        out = L.validate(c, E["store"], E["ws"], vid)
        assert not [f for f in out["failed"] if f["severity"] != "minor"], out["failed"]
        with pytest.raises(VC.VariantError, match="fluent person"):
            L.approve_subtitles(c, E["store"], E["ws"], vid, person=E["owner"])
        L.language_review(c, vid, person=E["owner"], competence="test fixture: reads Spanish", note="checked every cue")
        with pytest.raises(policy.PolicyDenied, match="owner"):
            L.approve_subtitles(c, E["store"], E["ws"], vid, person=E["editor"])
        assert L.approve_subtitles(c, E["store"], E["ws"], vid, person=E["owner"])["status"] == "approved"
        # a later correction would need a new variant: the approved one is fixed
        with pytest.raises(Exception, match="finished variant"):
            with c.transaction():
                c.execute("update variant set status = 'planned' where id = %s", (vid,))


def test_s2_restricted_mode_refuses_rather_than_queues(E):
    c = E["conn"]
    parent = approved_parent(E)
    vid = planned_derivative(E, parent)
    with T(E):
        risk.set_mode(c, E["ch"], "restricted", person=E["owner"])
        d = policy.decide(c, action="production.start", actor_kind="step", actor_ref="autonomy", context={"channel_id": E["ch"]})
        assert d.outcome == "deny" and "only inside a supervised run" in d.reasons[0]
        cid = BC.give(c, person=E["owner"], channel_id=E["ch"], actions=["production.start"], variant_ids=[vid],
                      statement="Make this one for review, please")
        ctx = {"channel_id": E["ch"], "autonomy_run_id": "r", "consent_id": cid, "variant_id": vid}
        d = policy.decide(c, action="production.start", actor_kind="step", actor_ref="autonomy", context=ctx)
        assert d.outcome == "deny" and "not on this channel's authorised list" in d.reasons[0]   # refused, not queued
        risk.authorise(c, E["ch"], "production.start", person=E["owner"], max_per_day=1)
        assert policy.decide(c, action="production.start", actor_kind="step", actor_ref="autonomy", context=ctx).outcome == "allow"
        assert policy.decide(c, action="review.run", actor_kind="step", actor_ref="autonomy",
                             context={"channel_id": E["ch"]}).outcome == "allow"                     # preparing is fine
        risk.set_mode(c, E["ch"], "assisted", person=E["owner"])
        d = policy.decide(c, action="production.start", actor_kind="step", actor_ref="autonomy", context=ctx)
        assert d.outcome == "needs_approval"                                                       # assisted: a person runs it


def test_s3_retryable_failures_are_retried_then_escalated_and_partial_runs_finish(E, monkeypatch):
    c = E["conn"]
    parent = approved_parent(E)
    supervised(E)
    a = planned_derivative(E, parent)
    b = planned_derivative(E, parent, beats=("b02", "b03"), title="Fire and candles")
    cid = consent_for(E, [a, b])
    rid = run_for(E, [a, b], consent=cid)
    real, calls = R.STEP_FUNCS["review"], {"n": 0}

    def flaky(conn, store, ws, run, vid, s):
        if str(vid) == str(b):
            calls["n"] += 1
            raise TimeoutError("the analyser timed out")
        return real(conn, store, ws, run, vid, s)
    monkeypatch.setitem(R.STEP_FUNCS, "review", flaky)
    for _ in range(R.MAX_ATTEMPTS + 1):
        out = advance(E, rid)
    assert calls["n"] == R.MAX_ATTEMPTS and out["status"] == "waiting_human", out
    with T(E):
        (i,) = INT.open_for(c, run_id=rid)
        assert i["kind"] == "failed_validation" and "TimeoutError" in i["why"]
        assert {s["step_key"].split(":")[1]: s["status"] for s in R.steps(c, rid) if str(s["subject_id"]) == str(a)}[
            "approval_request"] == "done"                                     # the other variant carried on
        INT.resolve(c, i["id"], "skip", person=E["editor"], note="drop the flaky one for now")
    monkeypatch.setitem(R.STEP_FUNCS, "review", real)
    assert advance(E, rid)["status"] == "partially_completed"
    with T(E):
        m = __import__("creatoros.autonomy.metrics", fromlist=["x"]).report(c)
        assert m["derivative"]["variants"] == 2 and m["supervised"]["runs"]["partially_completed"] == 1
        assert m["derivative"]["approval_rate"]["note"] == "insufficient evidence"
        assert m["derivative"]["cost_micros"] == 0 and "no first-party audience" in m["performance"]["note"]


def test_s4_pages_show_what_is_happening_and_respect_channels(E, dsn):
    import httpx as _h
    from fastapi.testclient import TestClient
    from creatoros import api, auth
    from tests.test_signin import CLIENT, ISSUER, SECRET, FakeIdP, sign_in
    c = E["conn"]
    parent = approved_parent(E)
    supervised(E)
    vid = planned_derivative(E, parent)
    cid = consent_for(E, [vid])
    rid = run_for(E, [vid], consent=cid)
    advance(E, rid)
    with T(E):
        other = planned_derivative(E, parent, beats=("b02", "b03"), title="Fire and candles")
        c.execute("update variant set status = 'cancelled' where id = %s", (other,))
        email = c.execute("select email from user_account where id = %s", (E["editor"],)).fetchone()["email"]
    for who, mail in (("owner", E["email"]), ("editor", email)):
        idp = FakeIdP()
        idp.email = mail
        prov = auth.Provider(ISSUER, CLIENT, "x", "http://testserver/auth/callback",
                             http=_h.Client(transport=_h.MockTransport(idp.handler)))
        app = api.create_app(dsn, store=E["store"], provider=prov, session_secret=SECRET, cookie_secure=False)
        H = {"X-Requested-With": "CreatorOS"}
        with TestClient(app, follow_redirects=False) as cl:
            assert cl.get("/autonomy").status_code in (302, 303, 401)
            sign_in(cl, idp)
            for path in ("/variants", f"/variants/{vid}", f"/variants/parent/{parent}", "/localisation", "/autonomy",
                         f"/autonomy/runs/{rid}", "/interventions"):
                r = cl.get(path)
                assert r.status_code == 200, (who, path, r.status_code)
            page = cl.get(f"/variants/{vid}").text
            assert "Source beats" in page and "Its own checks" in page and "Rights snapshot" in page
            run = cl.get(f"/autonomy/runs/{rid}").text
            assert "approval_request" in run and "outside action" in run
            auto = cl.get("/autonomy").text
            assert "LOCKED" in auto and "Batch consents" in auto and "not permission to publish" in auto
            if os.environ.get("PHASE9_PAGES") and who == "owner":
                for name, path in (("variant", f"/variants/{vid}"), ("run", f"/autonomy/runs/{rid}"), ("autonomy", "/autonomy")):
                    open(f"{os.environ['PHASE9_PAGES']}/{name}.html", "w").write(cl.get(path).text)
            assert cl.post("/api/v1/phase9/run.cancel", json={"run_id": rid, "reason": "x"}).status_code == 403   # no header
            r = cl.post("/api/v1/phase9/consent.give", headers=H, json={"channel_id": str(E["ch"]),
                        "actions": ["production.start"], "variant_ids": [vid], "statement": "please make it for review"})
            assert r.status_code == (200 if who == "owner" else 403), r.text
            r = cl.post("/api/v1/phase9/consent.give", headers=H, json={"channel_id": str(E["ch"]),
                        "actions": ["publish.execute"], "variant_ids": [vid], "statement": "publish all of them now"})
            assert r.status_code in (403, 422)
            assert cl.get(f"/api/v1/variants/{vid}").json()["variant"]["id"] == vid


def test_s5_a_run_that_stops_moving_is_reported_once(E):
    c = E["conn"]
    parent = approved_parent(E)
    vid = planned_derivative(E, parent)
    rid = run_for(E, [vid])
    with T(E):
        assert [r["id"] for r in R.stuck(c, max_age_s=0)] == [__import__("uuid").UUID(rid)]
        assert R.report_stuck(c, max_age_s=0) == 1 and R.report_stuck(c, max_age_s=0) == 0      # deduplicated
        assert R.stuck(c, max_age_s=3600) == []


def test_s6_the_schedule_orchestrates_while_workers_render(E, dsn, monkeypatch):
    from creatoros import jobs
    c = E["conn"]
    parent = approved_parent(E)
    supervised(E)
    vid = planned_derivative(E, parent)
    cid = consent_for(E, [vid])
    rid = run_for(E, [vid], consent=cid)
    monkeypatch.setenv("CREATOROS_FILES_DIR", str(E["tmp"] / "files"))
    monkeypatch.setenv("CREATOROS_FILES_SECRET", "s" * 32)
    out = jobs.run_autonomy(dsn)                                      # the 10-minute tick: no worker inside it
    assert out[str(rid)] == "running"
    with T(E):
        st = {s["step_key"].split(":")[1]: s for s in R.steps(c, rid)}
        assert st["start"]["status"] == "done" and st["render"]["status"] == "started"
    for _ in range(200):                                              # a worker does the rendering, through the broker
        while local.work_one(c, E["store"], E["ws"], E["wid"]):
            pass
        if jobs.run_autonomy(dsn).get(str(rid)) == "completed":
            break
    with T(E):
        st = {s["step_key"].split(":")[1]: s for s in R.steps(c, rid)}
        assert R.get(c, rid)["status"] == "completed" and st["render"]["attempts"] == 1


def test_s7_a_clip_commentary_derivative_is_reframed_vertically(E):
    from tests.test_review import CLIP
    c = E["conn"]
    long_clip = CLIP + "N[footage from=film shots=5,6]: Someone trimmed the wick tonight.\n"
    pid = render(E, script=long_clip, kind="clip")
    with T(E):
        package(E, pid, title="The Keeper Trimmed the Lamp Tonight", colour=(40, 120, 200))
        review_all(E, pid)
        settle(E, pid)
        st = readiness.compute(c, pid, E["store"], E["ws"])
        assert st["state"] == "ready_for_approval", st["reasons"]
        decisions.decide_video(c, E["store"], E["ws"], pid, "approve", person=E["owner"])
        cid = D.propose(c, E["store"], E["ws"], pid, ["b03", "b04"], fmt="short", actor=OWNER(E), limits=SHORT)
        cand = c.execute("select * from derivative_candidate where id = %s", (cid,)).fetchone()
        assert cand["evidence"]["format"]["reframe"] == "footage is centre-cropped"
        vid = D.accept(c, E["store"], E["ws"], cid, actor=OWNER(E), title="The wick", keep_context_problem=True)
    child, out = finish_child(E, vid)
    shape = next(f for f in out["checks"].items() if f[0] == "aspect_ratio")
    assert shape[1] == "pass", out
