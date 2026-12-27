"""Phase 5: review, compliance and gates. Every gate is tested by trying to get past it."""
import json
import subprocess
import sys
import uuid

import httpx
import psycopg
import pytest
from PIL import Image, ImageDraw

from creatoros import audit, broker, db, policy, storage
from creatoros.planning import ideas as I, packaging as P
from creatoros.production import engine, local, pipeline, registry
from creatoros.review import (decisions, disclosure, evals, findings, frames, inbox, readiness, repairs, rights, risk,
                              similarity)
from tests.test_production import DOC, FIX, SMALL, research

registry.load_all()
CLIP = """TITLE: Keeper
C[title_card label="KEEPER"]: THE KEEPER
N[footage from=film shots=1]: Everyone trusts the keeper of the lighthouse.
N[footage from=film shots=3]: Yet the lamp is lit every single night.
"""


@pytest.fixture(scope="session")
def films(tmp_path_factory):
    d = tmp_path_factory.mktemp("films")
    film = d / "keeper.mp4"
    subprocess.run([sys.executable, str(FIX / "make_source_film.py"), str(film)], check=True, capture_output=True)
    dark = d / "dark.mp4"            # planted defect 1: the first shot is black
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(film), "-vf", "drawbox=enable='lt(t,6)':color=black:t=fill",
                    "-c:a", "copy", str(dark)], check=True)
    return {"film": str(film), "dark": str(dark)}


@pytest.fixture()
def E(conn, two_workspaces, tmp_path, films):
    w = two_workspaces[0]
    ws, owner = w["ws"], str(w["owner"])
    store = storage.LocalStore(tmp_path / "files", b"s" * 32)
    with db.tenant(conn, ws):
        for n in ("clip_commentary", "narrated_documentary"):
            engine.save_pipeline(conn, pipeline.load_builtin(n), actor=("person", owner))
        film = engine.register_asset(conn, store, ws, films["film"], kind="video", title="The Keeper", source="own_work",
                                     rights_basis="own_work", verified_by="owner", verified_note="made by our script")
        editor = conn.execute("insert into user_account (workspace_id, email, display_name, author_kind, author_ref) values"
                              " (app_workspace(), %s, 'Ed', 'step', 't') returning id",
                              (f"ed-{uuid.uuid4().hex[:6]}@example.test",)).fetchone()["id"]
        conn.execute("insert into membership (workspace_id, user_id, role, author_kind, author_ref) values"
                     " (app_workspace(), %s, 'editor', 'step', 't')", (editor,))
        from creatoros import auth
        auth.grant_channel(conn, by_user=w["owner"], user_id=editor, channel_id=w["channels"][0])
    wid = local.local_worker(conn, ws)
    return {"ws": ws, "owner": owner, "editor": str(editor), "ch": w["channels"][0], "ch2": w["channels"][1], "store": store,
            "film": film, "wid": wid, "conn": conn, "tmp": tmp_path, "films": films, "two": two_workspaces, "email": w["email"]}


OWNER = lambda E: ("person", E["owner"])          # noqa: E731


def render(E, script=DOC, kind="doc", channel="ch", params=None, assets=None, title="Lens"):
    c = E["conn"]
    with db.tenant(c, E["ws"]):
        if kind == "doc":
            pid = engine.start(c, E["store"], E["ws"], pipeline="narrated_documentary", title=title, script=script,
                               research=research(), params={**SMALL, **(params or {})}, channel_id=E[channel], actor=OWNER(E))
        else:
            pid = engine.start(c, E["store"], E["ws"], pipeline="clip_commentary", title=title, script=script,
                               assets=assets or {"film": E["film"]}, params={**SMALL, **(params or {})},
                               channel_id=E[channel], actor=OWNER(E))
    st = local.run(c, E["store"], E["ws"], pid, E["wid"], max_seconds=600)
    assert st["status"] == "done", st
    return pid


def thumb(E, name, colour):
    im = Image.new("RGB", (1280, 720), (18, 18, 28))
    d = ImageDraw.Draw(im)
    d.ellipse((640, 120, 1180, 640), fill=colour)
    d.rectangle((60, 500, 620, 680), fill=(250, 250, 250))
    d.text((90, 570), "RINGS", fill=(0, 0, 0))
    p = E["tmp"] / f"{name}.png"
    im.save(p)
    return str(p)


def package(E, pid, title="Why Fresnel Rings of Glass Changed Lighthouses", colour=(230, 60, 40), channel="ch"):
    """Link a render to an approved idea with an approved title and thumbnail and a context test (Phase 4)."""
    c, o = E["conn"], E["owner"]
    i = I.create(c, actor=OWNER(E), working_title=title, format="explainer", channel_id=E[channel],
                 description="How rings of glass changed lighthouses", topic="lighthouse lens")
    I.set_status(c, i, "ready", actor=OWNER(E))
    I.approve(c, "idea", i, person=o)
    c.execute("update idea set production_id = %s where id = %s", (pid, i))
    t = P.add_title(c, i, title, actor=OWNER(E))
    th = P.add_thumbnail(c, E["store"], E["ws"], i, thumb(E, f"t{uuid.uuid4().hex[:6]}", colour), actor=OWNER(E),
                         subject="lens rings", overlay_text="RINGS", overlay_box=[0.05, 0.69, 0.44, 0.25])
    P.approve_variant(c, "title", t, person=o)
    P.approve_variant(c, "thumbnail", th, person=o)
    P.context_test(c, t, th, actor=OWNER(E))
    return i


def review_all(E, pid, actor=("step", "review")):
    c = E["conn"]
    findings.analyse(c, E["store"], E["ws"], pid, actor=actor)
    similarity.run(c, E["store"], E["ws"], pid, actor=actor)
    disclosure.assess(c, E["store"], E["ws"], pid, actor=actor)


def settle(E, pid):
    """What a person does on a clean video: decide disclosures, waive the known placeholder voice, finish the review."""
    c, o = E["conn"], E["owner"]
    for d in disclosure.latest(c, pid):
        if d["assessment"] == "required":
            disclosure.decide(c, d["id"], "disclose", person=o, note="credit as required")
        elif d["assessment"] == "uncertain":
            disclosure.decide(c, d["id"], "do_not_disclose", person=o, note="no sponsor and nothing realistic")
    decisions.waive_check(c, pid, "placeholder_content", person=o, reason="voice choice waits for the blind test (Phase 0)")
    decisions.set_status(c, pid, "complete", person=o, summary="watched in full")
    readiness.record(c, E["store"], E["ws"], pid, actor=("person", o))


def ready_video(E):
    pid = render(E)
    with db.tenant(E["conn"], E["ws"]):
        package(E, pid)
        review_all(E, pid)
        settle(E, pid)
    return pid


def state(E, pid):
    with db.tenant(E["conn"], E["ws"]):
        return readiness.compute(E["conn"], pid, E["store"], E["ws"])


# -- readiness: the clean path, then every way to fall off it -----------------------------------------------------

def test_a_clean_video_reaches_ready_only_after_every_step(E):
    c = E["conn"]
    pid = render(E)
    s = state(E, pid)
    assert s["state"] == "blocked" and any("targeted review has not run" in r for r in s["reasons"])
    assert any("similarity check has not run" in r for r in s["reasons"])
    assert any("disclosure has not been assessed" in r for r in s["reasons"])
    assert any("not linked to an idea" in r for r in s["reasons"])
    with db.tenant(c, E["ws"]):
        package(E, pid)
        review_all(E, pid)
    s = state(E, pid)
    assert s["state"] == "changes_required" and any("placeholder_content" in r for r in s["reasons"])
    assert "disclosure decision needed: paid promotion (uncertain)" in s["pending"]     # never assumed absent
    with db.tenant(c, E["ws"]):
        settle(E, pid)
    s = state(E, pid)
    assert s["state"] == "ready_for_approval", s["reasons"]
    with db.tenant(c, E["ws"]):
        r = decisions.decide_video(c, E["store"], E["ws"], pid, "approve", person=E["owner"])
        assert r["state"] == "approved"
        states = [x["state"] for x in c.execute("select state from readiness_record where production_id = %s order by created_at",
                                                 (pid,))]
        assert states[-1] == "approved"
        assert audit.verify(c) == (True, None)


def test_missing_mandatory_validation_blocks(E, monkeypatch):
    pid = ready_video(E)
    assert state(E, pid)["state"] == "ready_for_approval"
    monkeypatch.setattr(readiness, "MANDATORY_CHECKS", readiness.MANDATORY_CHECKS + ("speech_check",))
    s = state(E, pid)
    assert s["state"] == "blocked" and "mandatory check 'speech_check' has not run" in s["reasons"]
    monkeypatch.setattr(findings, "MANDATORY", findings.MANDATORY + ("visual_relevance",))
    monkeypatch.setattr(readiness, "MANDATORY", findings.MANDATORY)
    assert any("visual_relevance did not run" in r for r in state(E, pid)["reasons"])


def test_a_failed_audio_check_blocks_and_ai_cannot_clear_it(E):
    c = E["conn"]
    pid = ready_video(E)
    with db.tenant(c, E["ws"]):
        c.execute("insert into check_result (workspace_id, production_id, check_id, source, result, severity, location, evidence,"
                  " repair, author_kind, author_ref) values (app_workspace(), %s, 'audio_clipping', 'signal', 'fail', 'critical',"
                  " '[]', '{\"clipped_samples\": 412}', 'Lower the mix gain', 'step', 'qc')", (pid,))
        findings.analyse(c, E["store"], E["ws"], pid, actor=("step", "review"))
        f = c.execute("select * from review_finding where production_id = %s and category = 'audio_quality' order by created_at"
                      " desc limit 1", (pid,)).fetchone()
        assert f["severity"] == "critical" and f["evidence"]["measured"]["clipped_samples"] == 412
        decisions.set_status(c, pid, "complete", person=E["owner"])
        with pytest.raises(psycopg.errors.CheckViolation), c.transaction():     # a person cannot "reject" a measurement into
            c.execute("insert into review_finding (workspace_id, production_id, category, severity, source, model, finding,"
                      " evidence, confidence, certainty, author_kind, author_ref) values (app_workspace(), %s, 'audio_quality',"
                      " 'minor', 'model', 'x', 'audio is fine actually', '{\"x\":1}', 'measured', 'measured', 'step', 'm')", (pid,))
    s = state(E, pid)
    assert s["state"] == "blocked" and any("audio_clipping failed (critical)" in r for r in s["reasons"])
    with db.tenant(c, E["ws"]):
        with pytest.raises(policy.PolicyDenied, match="critical failure cannot be waived"):
            decisions.waive_check(c, pid, "audio_clipping", person=E["owner"], reason="sounds fine to me honestly")


def test_missing_captions_block_a_narrated_video(E):
    pid = render(E, params={"captions": False})
    with db.tenant(E["conn"], E["ws"]):
        package(E, pid)
        review_all(E, pid)
        settle(E, pid)
    s = state(E, pid)
    assert s["state"] == "blocked" and any("captions missing" in r and "CreatorOS rule" in r for r in s["reasons"])


def test_an_unresolved_repair_holds_the_video_and_a_repair_rerenders_only_its_segments(E):
    c = E["conn"]
    pid = ready_video(E)
    with db.tenant(c, E["ws"]):
        rid = repairs.request(c, pid, target="script_beat", beat_id="b04", problem="The chart line is too vague",
                              severity="minor", requested_change="Say which year", actor=OWNER(E))
    s = state(E, pid)
    assert s["state"] == "changes_required" and any("open repair" in r for r in s["reasons"])
    with db.tenant(c, E["ws"]):
        new = repairs.apply(c, E["store"], E["ws"], [rid], actor=OWNER(E),
                            script=DOC.replace("It was installed the next year.", "It was installed in 1823."))
    local.run(c, E["store"], E["ws"], new, E["wid"], max_seconds=600)
    with db.tenant(c, E["ws"]):
        assert repairs.sync(c) == 1
        r = repairs.get(c, rid)
        assert r["status"] == "awaiting_review" and str(r["fixed_in"]) == new
        st = repairs.history(c, rid)[-1]["detail"]
        assert st["segments_rendered"] >= 1 and st["segments_reused"] >= 3     # only the changed beat re-rendered
        assert [x["to_status"] for x in repairs.history(c, rid)] == ["open", "in_progress", "awaiting_review"]
        old = state(E, pid)
        assert any("superseded" in x for x in old["reasons"])
        with pytest.raises(psycopg.errors.RaiseException, match="cannot be rewritten"), c.transaction():
            c.execute("update repair_request set problem = 'something else' where id = %s", (rid,))
        with pytest.raises(psycopg.errors.InsufficientPrivilege), c.transaction():
            c.execute("delete from repair_request where id = %s", (rid,))
        repairs.update(c, rid, "resolved", person=E["owner"], note="checked the new render")
        assert repairs.get(c, rid)["status"] == "resolved"
        assert len(C_lineage(c, new)) == 2                                      # both versions kept


def C_lineage(c, pid):
    from creatoros.review import common
    return common.lineage(c, pid)


# -- the five planted defects -----------------------------------------------------------------------------------

def test_planted_1_black_frame_is_found_with_frames_from_that_render(E):
    c = E["conn"]
    with db.tenant(c, E["ws"]):
        dark = engine.register_asset(c, E["store"], E["ws"], E["films"]["dark"], kind="video", title="Keeper (dark open)",
                                     source="own_work", rights_basis="own_work", verified_by="owner", verified_note="ours")
    pid = render(E, CLIP, kind="clip", assets={"film": dark})
    with db.tenant(c, E["ws"]):
        findings.analyse(c, E["store"], E["ws"], pid, actor=("step", "review"))
        f = c.execute("select * from review_finding where production_id = %s and evidence->>'check' = 'black_frames'",
                      (pid,)).fetchone()
        assert f and f["severity"] == "critical" and f["at_seconds"] is not None and f["segment_id"] and f["frame_ids"]
        fr = frames.get(c, f["frame_ids"][0])
        video = c.execute("select * from artefact where production_id = %s and node_id = 'assemble'", (pid,)).fetchone()
        assert fr["artefact_id"] == video["id"] and fr["video_sha256"] == video["sha256"]     # tied to this render
        assert fr["measurements"]["near_black"] is True
        img = Image.open(E["store"]._path(E["ws"], fr["sha256"]))
        assert img.width > 400                                                  # a real strip of frames, stored
    assert state(E, pid)["state"] == "blocked"


def test_planted_2_repeated_shot_is_found_inside_a_video_and_across_videos(E):
    c = E["conn"]
    with db.tenant(c, E["ws"]):
        p = engine.start(c, E["store"], E["ws"], pipeline="clip_commentary", title="rep", script=CLIP + "B[bite from=film"
                         " at=11.7-15.4]: Nobody has climbed.\nB[bite from=film at=12.0-13.0]: Again.\n", assets={"film": E["film"]},
                         params=SMALL,
                         channel_id=E["ch"], actor=OWNER(E))
    local.run(c, E["store"], E["ws"], p, E["wid"], max_seconds=600)
    with db.tenant(c, E["ws"]):
        row = c.execute("select status, status_reason from production where id = %s", (p,)).fetchone()
    assert row["status"] == "failed" and "already used" in row["status_reason"]          # refused at planning, with the beat
    a = render(E, CLIP, kind="clip", title="A")
    b = render(E, CLIP.replace("Everyone trusts", "Every visitor trusts").replace("Yet the lamp", "Still, the lamp"),
               kind="clip", title="B", channel="ch2")
    with db.tenant(c, E["ws"]):
        similarity.run(c, E["store"], E["ws"], b, actor=("step", "review"))
        rs = [s for s in similarity.for_render(c, b) if s["kind"] == "repeated_sequence"]
        assert rs and rs[0]["scope"] == "other_channel" and str(rs[0]["other_production_id"]) == str(a)
        assert rs[0]["evidence"]["seconds"] >= 1 and len(rs[0]["evidence"]["source_range"]) == 2


def test_planted_3_incorrect_fact_is_found_against_the_cited_source(E):
    pid = render(E, DOC.replace("in 1822", "in 1832"))
    c = E["conn"]
    with db.tenant(c, E["ws"]):
        findings.analyse(c, E["store"], E["ws"], pid, actor=("step", "review"))
        f = c.execute("select * from review_finding where production_id = %s and category = 'factual_accuracy'"
                      " and severity = 'critical'", (pid,)).fetchone()
    assert f["beat_id"] == "b03" and "'1832' is not supported" in f["finding"] and "they say 1822" in f["finding"]
    assert "1822" in f["evidence"]["numbers_in_sources"] and f["evidence"]["cited"] == ["r2"]
    assert "1832" in f["evidence"]["line"] and f["at_seconds"] is not None
    assert any("factual_accuracy" in r for r in state(E, pid)["reasons"])


def test_planted_4_near_duplicate_script_is_found_and_template_cards_are_not(E):
    a = render(E, title="first")
    b = render(E, DOC.replace("Lighthouses once burned fires.", "Long ago, lighthouses once burned fires."), title="second")
    c = E["conn"]
    with db.tenant(c, E["ws"]):
        similarity.run(c, E["store"], E["ws"], b, actor=("step", "review"))
        s = [x for x in similarity.for_render(c, b) if x["kind"] in ("near_duplicate_script", "reused_script")]
        assert s and str(s[0]["other_production_id"]) == str(a) and s[0]["evidence"]["overlap"] >= similarity.NEAR
        assert s[0]["scope"] == "same_channel"
        assert similarity.jaccard(similarity.shingles("THE LENS"), similarity.shingles("THE LENS")) == 0.0   # too short to count
        # a recurring title card alone is not a duplicate
        assert similarity._narration({"beats": [{"id": "b1", "treatment": "title_card", "text": "SERIES INTRO CARD TEXT HERE OK"}]},
                                     "") == ""
    assert any("script" in r for r in state(E, b)["reasons"])


def test_planted_5_no_rights_basis_blocks_and_has_no_exception_route(E):
    c = E["conn"]
    with db.tenant(c, E["ws"]):
        bad = engine.register_asset(c, E["store"], E["ws"], E["films"]["film"], kind="video", title="Found online",
                                    source="other", rights_basis="unknown", source_ref="downloaded somewhere")
    pid = render(E, CLIP, kind="clip", assets={"film": bad})
    with db.tenant(c, E["ws"]):
        comp = rights.compliance(c, E["store"], E["ws"], pid)
        codes = {x["code"] for x in comp["blocking"]}
        assert "basis_insufficient" in codes and "conflicting_records" in codes     # same file, two different stories
        with pytest.raises(policy.PolicyDenied, match="no exception exists"):
            rights.grant_exception(c, E["store"], E["ws"], pid, bad, "basis_insufficient", person=E["owner"], note="please",
                                   detail={"legal_basis": "I think it is fine", "credit_text": "credit the uploader",
                                           "analysis_note": "we talk over it a bit"})
    s = state(E, pid)
    assert s["state"] == "blocked" and any("Found online" in r for r in s["reasons"])


def test_a_commentary_clip_needs_a_documented_exception_and_its_credit_disclosure(E):
    c = E["conn"]
    with db.tenant(c, E["ws"]):
        show = engine.register_asset(c, E["store"], E["ws"], E["films"]["film"], kind="video", title="Show S1E1",
                                     source="show_footage", rights_basis="commentary_claim", source_ref="episode file S1E1",
                                     creator="Studio X")
    pid = render(E, CLIP, kind="clip", assets={"film": show})
    with db.tenant(c, E["ws"]):
        disclosure.assess(c, E["store"], E["ws"], pid, actor=("step", "review"))
        third = next(d for d in disclosure.latest(c, pid) if d["category"] == "third_party_content")
        assert third["assessment"] == "required"
        with pytest.raises(psycopg.errors.RaiseException, match="cannot be decided away"), c.transaction():
            c.execute("insert into disclosure_decision (workspace_id, assessment_id, decision, platform_setting, note, author_kind,"
                      " author_ref) values (app_workspace(), %s, 'do_not_disclose', 'none', 'skip it', 'person', %s)",
                      (third["id"], E["owner"]))
        prob = next(x for x in rights.compliance(c, E["store"], E["ws"], pid)["blocking"] if x["code"] ==
                    "commentary_claim_unverified")
        with pytest.raises(Exception, match="legal_basis"):
            rights.grant_exception(c, E["store"], E["ws"], pid, show, prob["code"], person=E["owner"], note="ok", detail={})
        with pytest.raises(policy.PolicyDenied, match="owner"):
            rights.grant_exception(c, E["store"], E["ws"], pid, show, prob["code"], person=E["editor"], note="ok",
                                   detail={"legal_basis": "fair dealing for criticism or review (Copyright Act s41)",
                                           "credit_text": "Show S1E1, Studio X", "analysis_note": "each clip is followed by analysis"})
    with db.tenant(c, E["ws"]):
        rights.grant_exception(c, E["store"], E["ws"], pid, show, prob["code"], person=E["owner"], note="documented",
                               detail={"legal_basis": "fair dealing for criticism or review (Copyright Act s41)",
                                       "credit_text": "Show S1E1, Studio X", "analysis_note": "each clip is followed by analysis"})
        comp = rights.compliance(c, E["store"], E["ws"], pid)
        assert not any(x["code"] == "commentary_claim_unverified" for x in comp["blocking"])
        assert any(o["credit"] == "Show S1E1, Studio X" for o in comp["obligations"])


# -- model review, frame confirmation and evaluation gates -------------------------------------------------------

def _model(findings_for):
    """A recorded local model: answers with whatever `findings_for(sent_frame_ids, payload)` returns."""
    def handler(request):
        body = json.loads(request.content)
        data = json.loads(body["messages"][1]["content"][0]["text"].split("\n", 1)[1])
        sent = [f["frame_id"] for f in data.get("frames", [])]
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({"findings": findings_for(sent, data)})}}]})
    return httpx.Client(transport=httpx.MockTransport(handler))


GOOD_CASE = {"id": "clean", "label": "good", "input": {"beats": [{"id": "b1"}], "segments": [], "frames": [], "duration": 10}}
BAD_CASE = {"id": "offtopic", "label": "bad", "input": {"beats": [{"id": "b2"}], "segments": [], "frames": [], "duration": 10},
            "expect": {"must_find": [{"category": "visual_relevance", "beat_id": "b2"}]}}


def _good_model(prompt, model, inp):
    if inp["beats"][0]["id"] == "b2":
        return {"findings": [{"category": "visual_relevance", "severity": "major", "beat_id": "b2", "at_seconds": 1,
                              "finding": "picture does not match the line"}]}
    return {"findings": []}


def _bad_model(prompt, model, inp):
    return {"findings": [{"category": "visual_relevance", "severity": "critical", "beat_id": inp["beats"][0]["id"],
                          "at_seconds": 1, "finding": "everything looks wrong to me"}]}


def promote_reviewer(E):
    c, o = E["conn"], E["owner"]
    evals.create_set(c, "review.visual", [GOOD_CASE, BAD_CASE], person=o)
    pv = evals.create_prompt(c, "review.visual", "local-vision-1", "Find visual problems. Reply in JSON.", person=o)
    assert evals.run(c, pv, caller=_good_model)["passed"]
    evals.promote(c, pv, person=o, note="passes the set")
    return pv


def test_failed_evaluations_cannot_be_promoted_and_old_versions_are_kept(E):
    c, o = E["conn"], E["owner"]
    with db.tenant(c, E["ws"]):
        with pytest.raises(Exception, match="known-good and one known-bad"):
            evals.create_set(c, "review.visual", [GOOD_CASE, {**GOOD_CASE, "id": "x"}], person=o)
        good = promote_reviewer(E)
        bad = evals.create_prompt(c, "review.visual", "local-vision-1", "Find every problem, be strict.", person=o)
        r = evals.run(c, bad, caller=_bad_model)
        assert not r["passed"] and {x["case"] for x in r["results"] if not x["pass"]} == {"clean"}
        assert r["comparison"]["newly_failing"] == ["clean"]
        with pytest.raises(policy.PolicyDenied, match="no passing evaluation"):
            evals.promote(c, bad, person=o)
    with db.tenant(c, E["ws"]):                                                # straight to the table: refused too
        with pytest.raises(psycopg.errors.RaiseException, match="no passing evaluation"), c.transaction():
            c.execute("update prompt_version set status = 'production' where id = %s", (bad,))
        with pytest.raises(psycopg.errors.RaiseException, match="never edited"), c.transaction():
            c.execute("update prompt_version set prompt_text = 'changed quietly' where id = %s", (good,))
        assert c.execute("select status from prompt_version where id = %s", (good,)).fetchone()["status"] == "production"
        newer = evals.create_prompt(c, "review.visual", "local-vision-2", "Find visual problems. Reply in JSON.", person=o)
        evals.run(c, newer, caller=_good_model)
        with pytest.raises(policy.PolicyDenied, match="person"):
            policy.enforce(c, action="prompt.promote", actor_kind="step", actor_ref="auto", context={"subject_id": newer})
        evals.promote(c, newer, person=o)
        st = {r["id"]: r["status"] for r in c.execute("select id, status from prompt_version")}
        assert st[uuid.UUID(good)] == "retired" and st[uuid.UUID(newer)] == "production"   # previous one kept


def test_model_findings_are_uncertain_refused_without_evidence_and_confirmed_only_on_frames(E):
    c = E["conn"]
    pid = ready_video(E)
    with db.tenant(c, E["ws"]):
        with pytest.raises(Exception, match="passed its evaluation"):
            findings.model_review(c, E["store"], E["ws"], pid, http=_model(lambda s, d: []), url="http://model.local/v1")
        promote_reviewer(E)
        http = _model(lambda sent, data: [
            {"category": "visual_relevance", "severity": "major", "beat_id": "b02", "at_seconds": 1.0,
             "finding": "the picture shows the sea, not a fire", "evidence": {"frame_ids": [sent[0]]}, "confidence": "high"},
            {"category": "editing_quality", "severity": "critical", "at_seconds": 2.0, "finding": "a flash frame",
             "evidence": {"frame_ids": [str(uuid.uuid4())]}},
            {"category": "visual_relevance", "severity": "critical", "beat_id": "b99", "finding": "made-up beat"},
            {"category": "continuity", "severity": "major", "finding": "something is off somewhere"}])
        out = findings.model_review(c, E["store"], E["ws"], pid, http=http, url="http://model.local/v1")
        assert len(out["findings"]) == 1 and len(out["rejected"]) == 3
        assert {r["why"].split(":")[0].split(" ")[0] for r in out["rejected"]} >= {"cites", "beat", "a"}
        f = c.execute("select * from review_finding where id = %s", (out["findings"][0],)).fetchone()
        assert f["source"] == "model" and f["certainty"] == "uncertain" and f["prompt_version_id"] is not None
        assert len(f["frame_ids"]) == 2                                   # the cited frame plus a strip at its time
    s = state(E, pid)
    assert s["state"] == "in_review" and any("unconfirmed model finding" in r for r in s["reasons"])
    with db.tenant(c, E["ws"]):
        lone = c.execute("insert into review_finding (workspace_id, production_id, category, severity, source, model, finding,"
                         " evidence, confidence, certainty, author_kind, author_ref) values (app_workspace(), %s,"
                         " 'visual_relevance', 'major', 'model', 'm', 'a claim with no frame', '{\"said\":1}', 'low',"
                         " 'uncertain', 'step', 'm') returning id", (pid,)).fetchone()["id"]
        with pytest.raises(psycopg.errors.RaiseException, match="without frames"), c.transaction():
            findings.decide(c, lone, "confirmed", person=E["owner"])
        findings.decide(c, lone, "rejected", person=E["owner"], note="no evidence")
        with pytest.raises(policy.PolicyDenied, match="only a person"):
            policy.enforce(c, action="finding.decide", actor_kind="step", actor_ref="model", context={})
        findings.decide(c, out["findings"][0], "confirmed", person=E["owner"], note="checked the frame: it shows the sea")
    s = state(E, pid)
    assert s["state"] == "changes_required" and any("visual_relevance at b02" in r for r in s["reasons"])


# -- approvals, policy, modes and channels ---------------------------------------------------------------------

def test_unauthorised_approvals_are_refused_and_recorded(E):
    c = E["conn"]
    pid = ready_video(E)
    with db.tenant(c, E["ws"]):
        with pytest.raises(policy.PolicyDenied, match="only a person"):
            policy.enforce(c, action="video.approve", actor_kind="step", actor_ref="ai.reviewer",
                           context={"subject_id": str(pid), "channel_id": E["ch"]})
    with db.tenant(c, E["ws"]):
        with pytest.raises(policy.PolicyDenied, match="owner role"):
            decisions.decide_video(c, E["store"], E["ws"], pid, "approve", person=E["editor"])
    with db.tenant(c, E["ws"]):
        with pytest.raises(psycopg.errors.RaiseException, match="allowed policy decision"), c.transaction():
            c.execute("insert into approval (workspace_id, subject_type, subject_id, decision, author_kind, author_ref) values"
                      " (app_workspace(), 'video', %s, 'approved', 'person', %s)", (pid, E["owner"]))
        denied = c.execute("select count(*) as n from policy_decision where action = 'video.approve' and outcome = 'deny'"
                           ).fetchone()["n"]
        assert denied == 2
        assert c.execute("select count(*) as n from audit_log where action = 'policy.deny' and subject = 'video.approve'"
                         ).fetchone()["n"] == 2
        assert audit.verify(c) == (True, None)
        assert readiness.compute(c, pid, E["store"], E["ws"])["state"] == "ready_for_approval"    # nothing slipped through


def test_cross_channel_access_is_refused(E):
    c = E["conn"]
    pid = render(E, channel="ch2")
    with db.tenant(c, E["ws"]):
        with pytest.raises(policy.PolicyDenied, match="no access to that channel"):
            decisions.comment(c, pid, "looks fine", person=E["editor"])
        with pytest.raises(policy.PolicyDenied, match="no access to that channel"):
            repairs.request(c, pid, target="segment", segment_id="s001", problem="too dark here", severity="minor",
                            requested_change="brighten it", actor=("person", E["editor"]))
    other = E["two"][1]
    with db.tenant(c, other["ws"]):
        for t in ("review_finding", "review_comment", "repair_request", "readiness_record", "frame_evidence", "approval"):
            assert c.execute(f"select count(*) as n from {t}").fetchone()["n"] == 0, t
        with pytest.raises(Exception, match="no such render"):
            readiness.compute(c, pid)


def test_operating_modes_are_decided_by_the_policy_engine(E):
    c, ch, o = E["conn"], E["ch"], E["owner"]
    pid = render(E)
    step = ("step", "auto")
    with db.tenant(c, E["ws"]):
        assert policy.decide(c, action="review.run", actor_kind="step", actor_ref="auto", context={"channel_id": ch}).outcome == "allow"
        d = policy.decide(c, action="repair.apply", actor_kind="step", actor_ref="auto", context={"channel_id": ch})
        assert d.outcome == "needs_approval" and d.requires == "a person" and "assisted mode" in d.reasons[0]
        risk.set_mode(c, ch, "manual", person=o)
        with pytest.raises(policy.PolicyDenied, match="manual mode"):
            findings.analyse(c, E["store"], E["ws"], pid, actor=step)
    with db.tenant(c, E["ws"]):
        findings.analyse(c, E["store"], E["ws"], pid, actor=("person", o))                 # a person still can
        with pytest.raises(policy.PolicyDenied, match="owner"):
            risk.set_mode(c, ch, "supervised", person=E["editor"])
    with db.tenant(c, E["ws"]):
        risk.set_mode(c, ch, "supervised", person=o)
        assert policy.decide(c, action="repair.apply", actor_kind="step", actor_ref="auto",
                             context={"channel_id": ch}).outcome == "needs_approval"           # not authorised yet
        with pytest.raises(Exception, match="approvals stay with a person"):
            risk.authorise(c, ch, "video.approve", person=o, max_per_day=5)
        risk.authorise(c, ch, "repair.apply", person=o, max_per_day=1, max_severity="minor")
        assert policy.decide(c, action="repair.apply", actor_kind="step", actor_ref="auto",
                             context={"channel_id": ch, "severity": "major"}).outcome == "needs_approval"
        assert policy.decide(c, action="repair.apply", actor_kind="step", actor_ref="auto",
                             context={"channel_id": ch, "severity": "minor"}).outcome == "allow"
        d = policy.decide(c, action="repair.apply", actor_kind="step", actor_ref="auto", context={"channel_id": ch})
        assert d.outcome == "needs_approval" and "limit of 1" in d.reasons[0]
        assert policy.decide(c, action="video.approve", actor_kind="step", actor_ref="auto",
                             context={"channel_id": ch, "subject_id": str(pid)}).outcome == "deny"   # never, in any mode
        assert c.execute("select count(*) as n from audit_log where action = 'mode.changed'").fetchone()["n"] == 2


def test_publishing_stays_locked(E):
    c = E["conn"]
    with db.tenant(c, E["ws"]):
        for a in ("publish.video", "publish.schedule"):
            for kind in ("person", "step"):
                assert policy.decide(c, action=a, actor_kind=kind, actor_ref=E["owner"], context={}).outcome == "deny"


# -- risk controls and the stop switch ------------------------------------------------------------------------------

def test_a_platform_strike_reaches_the_risk_limit_and_restricts_the_channel(E):
    c, ch, o = E["conn"], E["ch"], E["owner"]
    with db.tenant(c, E["ws"]):
        with pytest.raises(policy.PolicyDenied, match="only a person"):
            risk.record_incident(c, origin="platform", kind="copyright_strike", severity="critical",
                                 evidence={"email": "x"}, actor=("step", "auto"), channel_id=ch)
    with db.tenant(c, E["ws"]):
        with pytest.raises(Exception, match="unknown platform action"):
            risk.record_incident(c, origin="platform", kind="shadow_ban", severity="major", evidence={"x": 1},
                                 actor=("person", o), channel_id=ch)
        risk.record_incident(c, origin="internal", kind="rights_failure", severity="major", evidence={"video": "x"},
                             actor=("step", "review"), channel_id=ch)
        assert not risk.evaluate(c, ch)["reached"]                     # one internal incident is under the limit
        iid = risk.record_incident(c, origin="platform", kind="copyright_strike", severity="critical", actor=("person", o),
                                   channel_id=ch, evidence={"studio_notice": "Copyright strike on video X, 19 Dec"})
        inc = c.execute("select * from compliance_incident where id = %s", (iid,)).fetchone()
        assert (inc["expires_at"] - inc["occurred_at"]).days == 90
        ev = risk.evaluate(c, ch)
        assert ev["reached"] and "internal CreatorOS default" in ev["summary"]
        with pytest.raises(policy.PolicyDenied, match="risk limit reached"):
            engine.start(c, E["store"], E["ws"], pipeline="narrated_documentary", title="x", script=DOC, research=research(),
                         params=SMALL, channel_id=ch, actor=OWNER(E))
    with db.tenant(c, E["ws"]):
        assert policy.decide(c, action="production.start", actor_kind="person", actor_ref=o,
                             context={"channel_id": E["ch2"]}).outcome == "allow"         # the other channel is untouched
        assert c.execute("select count(*) as n from notification where kind = 'risk.threshold'").fetchone()["n"] == 1
        with pytest.raises(Exception, match="say how"):
            risk.update_incident(c, iid, "resolved", person=o)
        risk.update_incident(c, iid, "resolved", person=o, resolution="counter-notice accepted, strike removed",
                             preventive_action="commentary clips now need a documented exception")
        assert not risk.evaluate(c, ch)["reached"]
        assert [e["kind"] for e in c.execute("select kind from risk_event order by created_at")] == ["threshold_reached",
                                                                                                    "threshold_cleared"]


def test_the_stop_switch_blocks_consequential_actions_centrally(E):
    c, o = E["conn"], E["owner"]
    pid = ready_video(E)
    with db.tenant(c, E["ws"]):
        promote_reviewer(E)
        held = engine.start(c, E["store"], E["ws"], pipeline="narrated_documentary", title="running",
                            script=DOC.replace("burned fires", "burned great fires"),
                            research=research(), params=SMALL, channel_id=E["ch"], actor=OWNER(E))
        engine.advance(c, E["store"], E["ws"], held)                       # tasks queued, now stop everything
        queued = c.execute("select count(*) as n from task where status = 'queued'").fetchone()["n"]
        assert queued > 0
        with pytest.raises(policy.PolicyDenied, match="not a member"):
            risk.engage_stop(c, person=str(uuid.uuid4()), reason="not a member")
    with db.tenant(c, E["ws"]):
        risk.engage_stop(c, person=E["editor"], reason="something looks wrong")       # an editor may stop everything
    with db.tenant(c, E["ws"]):
        tests = {
            "new production": lambda: engine.start(c, E["store"], E["ws"], pipeline="narrated_documentary", title="x",
                                                   script=DOC, research=research(), params=SMALL, channel_id=E["ch"],
                                                   actor=OWNER(E)),
            "provider call": lambda: findings.model_review(c, E["store"], E["ws"], pid, http=_model(lambda s, d: []),
                                                           url="http://model.local/v1"),
            "automated review": lambda: findings.analyse(c, E["store"], E["ws"], pid, actor=("step", "auto")),
            "repair render": lambda: repairs.apply(c, E["store"], E["ws"], [repairs.request(c, pid, target="segment",
                                                   segment_id="s001", problem="x" * 6, severity="minor",
                                                   requested_change="y" * 6, actor=OWNER(E))], actor=OWNER(E)),
            "approval": lambda: decisions.decide_video(c, E["store"], E["ws"], pid, "approve", person=o),
            "paid spend": lambda: policy.commit_spend(c, provider="x", item="y", amount_micros=0, currency="USD", basis="t",
                                                      actor_kind="person", actor_ref=o),
        }
        for name, fn in tests.items():
            with pytest.raises(policy.PolicyDenied, match="stop switch"):
                with c.transaction():
                    fn()
        assert policy.decide(c, action="publish.video", actor_kind="person", actor_ref=o, context={}).outcome == "deny"
        assert broker.lease(c, worker_id=E["wid"], lease_seconds=30) is None          # queued work stays queued
        assert engine.advance(c, E["store"], E["ws"], held)["status"] == "held"        # a running job holds safely
        assert readiness.compute(c, pid, E["store"], E["ws"])["state"] == "blocked"
        with pytest.raises(policy.PolicyDenied, match="owner"):
            risk.release_stop(c, person=E["editor"], reason="all good now")
    with db.tenant(c, E["ws"]):
        risk.release_stop(c, person=o, reason="checked, carry on")
        assert broker.lease(c, worker_id=E["wid"], lease_seconds=30) is not None
        acts = [r["action"] for r in c.execute("select action from audit_log where action like 'stop_switch.%%' order by seq")]
        assert acts == ["stop_switch.engaged", "stop_switch.released"]
        assert audit.verify(c) == (True, None)


# -- audit, inbox and the routes ---------------------------------------------------------------------------------

def test_review_records_cannot_be_changed_or_removed(E):
    c = E["conn"]
    pid = ready_video(E)
    with db.tenant(c, E["ws"]):
        decisions.comment(c, pid, "the lens shot is lovely", person=E["owner"], severity="note", at_seconds=2.0)
        for t in ("review_comment", "review_finding", "finding_decision", "frame_evidence", "readiness_record", "approval",
                  "similarity_finding", "disclosure_assessment", "disclosure_decision", "review_status", "audit_log",
                  "policy_decision", "repair_event", "compliance_incident", "eval_run"):
            for sql in (f"update {t} set created_at = now()", f"delete from {t}"):
                with pytest.raises((psycopg.errors.InsufficientPrivilege, psycopg.errors.RaiseException)), c.transaction():
                    c.execute(sql)
        assert audit.verify(c) == (True, None)
        kinds = {r["action"] for r in c.execute("select distinct action from audit_log")}
        assert {"review.analysis", "review.similarity", "disclosure.assessed", "disclosure.decided", "check.waived",
                "review.complete", "review.comment", "readiness.changed"} <= kinds


def test_the_inbox_lists_what_needs_a_person_and_routes_decisions(E):
    c, o = E["conn"], E["owner"]
    pid = render(E)
    with db.tenant(c, E["ws"]):
        package(E, pid)
        review_all(E, pid)
        items = inbox.items(c, E["store"], E["ws"])
        types = {i["type"] for i in items}
        assert {"disclosure", "production_warning"} <= types
        for it in items:
            assert it["what"] and it["why"] and "evidence" in it and it["status"] and it["actions"]
        paid = next(i for i in items if i["type"] == "disclosure" and "paid" in i["what"])
        inbox.decide(c, E["store"], E["ws"], "disclosure", paid["subject"], "do_not_disclose", person=o, note="no sponsor")
        warn = next(i for i in items if i["type"] == "production_warning")
        inbox.decide(c, E["store"], E["ws"], "production_warning", warn["subject"], "waive", person=o,
                     note="voice waits for the blind test", detail={"check": warn["check"]})
        decisions.set_status(c, pid, "complete", person=o)
        items = inbox.items(c, E["store"], E["ws"])
        video = [i for i in items if i["type"] == "video"]
        assert video and video[0]["subject"] == str(pid) and video[0]["actions"] == inbox.ACTIONS
        r = inbox.decide(c, E["store"], E["ws"], "video", str(pid), "defer", person=o, note="want to watch it again")
        assert r["state"] == "ready_for_approval" and "deferred" in " ".join(r["notes"])


def test_routes_go_through_the_policy_engine(conn, dsn, E):
    from fastapi.testclient import TestClient
    from creatoros import api, auth
    from tests.test_signin import CLIENT, ISSUER, SECRET, FakeIdP, sign_in
    pid = render(E)
    with db.tenant(conn, E["ws"]):
        package(E, pid)
    idp = FakeIdP()
    idp.email = E["email"]
    prov = auth.Provider(ISSUER, CLIENT, "x", "http://testserver/auth/callback",
                         http=httpx.Client(transport=httpx.MockTransport(idp.handler)))
    app = api.create_app(dsn, store=E["store"], provider=prov, session_secret=SECRET, cookie_secure=False)
    H = {"X-Requested-With": "CreatorOS"}
    with TestClient(app, follow_redirects=False) as cl:
        sign_in(cl, idp)
        r = cl.post(f"/api/v1/review/{pid}/decision", headers=H, json={"decision": "approve"})
        assert r.status_code == 403 and "blocked" in r.json()["detail"] and r.json()["rule"] == ["person.decides@1"]
        assert cl.post(f"/api/v1/review/{pid}/decision", json={"decision": "approve"}).status_code == 403   # no header
        out = cl.post(f"/api/v1/review/{pid}/run", headers=H).json()
        assert out["analysis"]["categories"]["factual_accuracy"] == "run"
        f = cl.post(f"/api/v1/review/{pid}/frames", headers=H, json={"at_seconds": 1.0, "frames": 2, "span": 0.5}).json()
        img = cl.get(f"/api/v1/review/frames/{f['id']}")
        assert img.status_code == 200 and img.headers["content-type"] == "image/png"
        assert cl.post(f"/api/v1/review/{pid}/comments", headers=H, json={"body": "check this", "beat_id": "b99"}).status_code == 422
        assert cl.post(f"/api/v1/review/{pid}/comments", headers=H,
                       json={"body": "lovely lens shot", "beat_id": "b03", "at_seconds": 2.5, "severity": "note"}).status_code == 200
        page = cl.get(f"/review/{pid}").text
        for want in ("Readiness:", "Findings", "lovely lens shot", "Render versions", "Disclosure", "Captions", "Rights",
                     "<h3>Audio</h3>", "narration"):
            assert want in page, want
        assert "Waiting for your decision" in cl.get("/inbox").text
        assert cl.get("/api/v1/inbox").json()["items"]
        s = cl.post("/api/v1/stop-switch", headers=H, json={"engage": True, "reason": "testing the switch"})
        assert s.status_code == 200
        assert cl.post(f"/api/v1/review/{pid}/run", headers=H).status_code == 403
        assert cl.post("/api/v1/stop-switch", headers=H, json={"engage": False, "reason": "done testing"}).status_code == 200
        assert all(r.path.startswith(("/api/v1/publishing", "/publishing")) or r.path.endswith("/youtube/connect-publish")
                   for r in app.routes if "publish" in r.path)
    with db.tenant(conn, E["ws"]):
        assert conn.execute("select count(*) as n from audit_log where action = 'policy.deny'").fetchone()["n"] >= 2


def test_one_sign_off_covers_every_commentary_clip_in_one_video_only(E):
    c, D = E["conn"], {"legal_basis": "fair dealing for criticism or review", "credit_text": "Show S1, Studio X",
                       "analysis_note": "each clip is followed by analysis"}
    with db.tenant(c, E["ws"]):
        ids = [engine.register_asset(c, E["store"], E["ws"], E["films"][k], kind="video", title=f"Show {k}", source="show_footage",
                                     rights_basis="commentary_claim", source_ref=f"episode {k}", creator="Studio X") for k in list(E["films"])[:1]]
    pid = render(E, CLIP, kind="clip", assets={"film": ids[0]})
    other = render(E, CLIP, kind="clip", assets={"film": ids[0]})
    with db.tenant(c, E["ws"]):
        with pytest.raises(policy.PolicyDenied, match="owner"), c.transaction():
            rights.grant_commentary(c, E["store"], E["ws"], pid, person=E["editor"], detail=D)
        with pytest.raises(Exception, match="legal_basis"), c.transaction():
            rights.grant_commentary(c, E["store"], E["ws"], pid, person=E["owner"], detail={**D, "legal_basis": ""})
        out = rights.grant_commentary(c, E["store"], E["ws"], pid, person=E["owner"], detail=D)
        assert out["clips"] == 1
        code = "commentary_claim_unverified"
        assert not any(x["code"] == code for x in rights.compliance(c, E["store"], E["ws"], pid)["blocking"])
        assert any(x["code"] == code for x in rights.compliance(c, E["store"], E["ws"], other)["blocking"])   # not the other video
        with pytest.raises(Exception, match="no commentary clips"):
            rights.grant_commentary(c, E["store"], E["ws"], pid, person=E["owner"], detail=D)
