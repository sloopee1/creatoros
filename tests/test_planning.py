"""Phase 4: ideas and evidence, pairwise ranking, capacity, pipeline choice, treatment plans, packaging,
experiments, approvals and retention. Every rule is tested by trying to break it."""
import datetime as dt
import uuid

import psycopg
import pytest
from PIL import Image, ImageDraw

from creatoros import db, retention, storage
from creatoros.planning import capacity, compare, experiments, ideas as I, packaging as P, treatments as T
from creatoros.production import engine, local, pipeline, recommend, registry

registry.load_all()
SCRIPT = """TITLE: Keeper
C[title_card label="THE KEEPER"]: THE KEEPER
N[footage from=film shots=1 effect=curiosity]: Everyone trusts the keeper of the lighthouse.
B[bite from=film at=11.7-15.4]: Nobody has climbed these stairs in forty years.
N[footage from=film shots=3]: Yet the lamp is lit every night.
"""


@pytest.fixture(scope="session")
def film(tmp_path_factory):
    import pathlib, subprocess, sys
    p = tmp_path_factory.mktemp("film") / "film.mp4"
    subprocess.run([sys.executable, str(pathlib.Path(__file__).parent.parent / "phase3/fixtures/make_source_film.py"),
                    str(p)], check=True, capture_output=True)
    return p


@pytest.fixture()
def env(conn, two_workspaces, tmp_path, film):
    w = two_workspaces[0]
    ws, ch = w["ws"], w["channels"][0]
    store = storage.LocalStore(tmp_path / "files", b"s" * 32)
    with db.tenant(conn, ws):
        fid = engine.register_asset(conn, store, ws, str(film), kind="video", title="The Keeper", source="own_work",
                                    rights_basis="own_work", verified_by="owner", verified_note="made by our script")
        for n in ("clip_commentary", "narrated_documentary", "still_image_story", "generated_hybrid"):
            engine.save_pipeline(conn, pipeline.load_builtin(n), actor=("person", "t"))
    return {"ws": ws, "ch": ch, "ch2": w["channels"][1], "owner": str(w["owner"]), "email": w["email"], "store": store, "film": fid,
            "other": two_workspaces[1], "tmp": tmp_path, "conn": conn}


P_ = ("person", "tester")


def idea(conn, title="Why the keeper lied", **kw):
    kw.setdefault("format", "commentary")
    return I.create(conn, actor=P_, working_title=title, **kw)


def ready(conn, title, ch=None, **kw):
    i = idea(conn, title, channel_id=ch, **kw)
    I.set_status(conn, i, "ready", actor=P_)
    return i


# -- ideas and evidence ----------------------------------------------------------------------------

def test_idea_edits_are_recorded_with_before_and_after(env):
    c = env["conn"]
    with db.tenant(c, env["ws"]):
        i = idea(c)
        I.edit(c, i, actor=P_, working_title="Why the keeper really lied", audience="mystery fans")
        h = I.history(c, i)
        ed = [e for e in h if e["kind"] == "edited"][0]
        assert ed["before"]["working_title"] == "Why the keeper lied"
        assert ed["after"]["working_title"] == "Why the keeper really lied"
        with pytest.raises(I.PlanningError):
            I.edit(c, i, actor=P_, status="approved")            # status is not an editable field
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("update idea_event set note = 'x'")          # append-only


def test_status_flow_refuses_skips_and_approval_without_a_person(env):
    c = env["conn"]
    with db.tenant(c, env["ws"]):
        i = idea(c)
        with pytest.raises(I.PlanningError):
            I.set_status(c, i, "approved", actor=P_)               # only approve() reaches approved
        with pytest.raises(I.PlanningError):
            I.set_status(c, i, "published", actor=P_)
        with pytest.raises(I.PlanningError):
            I.approve(c, "idea", i, person="hamdan")               # still in inbox
        I.set_status(c, i, "ready", actor=P_)
        I.approve(c, "idea", i, person="hamdan", note="good")
        assert I.get(c, i)["status"] == "approved"
        with pytest.raises(psycopg.errors.CheckViolation):
            c.execute("insert into approval (workspace_id, subject_type, subject_id, decision, author_kind, author_ref)"
                      " values (app_workspace(), 'idea', %s, 'approved', 'step', 'assistant')", (i,))


def test_judgements_and_hypotheses_are_never_verified_facts(env):
    c = env["conn"]
    with db.tenant(c, env["ws"]):
        i = idea(c)
        with pytest.raises(I.PlanningError, match="not a verified fact"):
            I.add_evidence(c, i, actor=P_, type="ai_hypothesis", statement="Fans want this", verification="verified",
                           confidence="low")
        with pytest.raises(I.PlanningError, match="unsupported numerical claim"):
            I.add_evidence(c, i, actor=P_, type="human_judgement", statement="This gets 500k views", confidence="high")
        with pytest.raises(I.PlanningError, match="basis"):
            I.add_evidence(c, i, actor=P_, type="estimate", statement="About 8 minutes long")
        with pytest.raises(I.PlanningError, match="confident"):
            I.add_evidence(c, i, actor=P_, type="human_judgement", statement="Strong hook")
        with pytest.raises(I.PlanningError, match="source reference"):
            I.add_evidence(c, i, actor=P_, type="public_info", statement="Aired in 2010", source="wiki",
                           verification="verified")
        e = I.add_evidence(c, i, actor=P_, type="human_judgement", statement="Strong hook", confidence="medium")
        assert c.execute("select verification from evidence where id = %s", (e,)).fetchone()["verification"] == "not_verifiable"
        with pytest.raises(psycopg.errors.CheckViolation):                       # the database agrees
            c.execute("insert into evidence (workspace_id, idea_id, type, statement, verification, author_kind, author_ref)"
                      " values (app_workspace(), %s, 'ai_hypothesis', 'x', 'verified', 'step', 'a')", (i,))


def test_first_party_evidence_must_point_at_stored_figures(env):
    c = env["conn"]
    with db.tenant(c, env["ws"]):
        i = idea(c)
        with pytest.raises(I.PlanningError, match="stored YouTube figures"):
            I.add_evidence(c, i, actor=P_, type="first_party_analytics", statement="EP01 had 100 views on day one",
                           source="YouTube Analytics", source_ref="x", verification="verified",
                           provenance={"metric_value_ids": [str(uuid.uuid4())]})


def test_evidence_backed_only_when_every_important_claim_is_verified(env):
    c = env["conn"]
    with db.tenant(c, env["ws"]):
        i = idea(c)
        a = I.add_claim(c, i, "The keeper lied in the finale", actor=P_)
        b = I.add_claim(c, i, "Fans still argue about it", actor=P_)
        I.add_claim(c, i, "It would look nice", actor=P_, important=False)
        I.add_evidence(c, i, actor=P_, type="observed_fact", statement="Finale shows the lie", source="episode 10",
                       source_ref="S1E10 14:02", verification="verified", claim_id=a)
        s = I.evidence_status(c, i)
        assert not s["evidence_backed"] and s["unsupported_important_claims"] == ["Fans still argue about it"]
        I.add_evidence(c, i, actor=P_, type="ai_hypothesis", statement="Fans probably argue", confidence="low", claim_id=b)
        assert not I.evidence_status(c, i)["evidence_backed"]               # a hypothesis does not support a claim
        I.add_evidence(c, i, actor=P_, type="public_info", statement="Thread with arguments", source="forum",
                       source_ref="https://example.test/t/1", verification="verified", claim_id=b)
        assert I.evidence_status(c, i)["evidence_backed"]
        I.set_status(c, i, "ready", actor=P_)
        I.approve(c, "idea", i, person="hamdan")
        ev = [e for e in I.history(c, i) if e["kind"] == "approval"][0]
        assert ev["after"]["evidence_backed"] is True


def test_competitor_evidence_follows_the_29_day_rule_and_is_purged(env):
    c = env["conn"]
    with db.tenant(c, env["ws"]):
        i = idea(c)
        with pytest.raises(psycopg.errors.CheckViolation), c.transaction():     # observations hold no figures
            c.execute("insert into evidence (workspace_id, idea_id, type, statement, verification, author_kind, author_ref) values"
                      " (app_workspace(), %s, 'competitor_observation', 'Their video got 2M views', 'unverified', 'person', 'x')", (i,))
        with pytest.raises(I.PlanningError, match="derived"):
            I.add_evidence(c, i, actor=P_, type="public_info", statement="Their average is 40k", source="api",
                           provenance={"competitor_stat_id": str(uuid.uuid4()), "derived": True})
        comp = c.execute("insert into competitor (workspace_id, label, yt_channel_id, author_kind, author_ref) values"
                         " (app_workspace(), 'Rival', 'UCabcdefghijklmnopqrstuv', 'person', 'x') returning id").fetchone()["id"]
        st = c.execute("insert into competitor_stat (workspace_id, competitor_id, fetched_at, expires_at, payload, author_kind,"
                       " author_ref) values (app_workspace(), %s, now() - interval '28 days', now() + interval '1 day',"
                       " '{}', 'step', 'x') returning id", (comp,)).fetchone()["id"]
        e = I.add_evidence(c, i, actor=P_, type="public_info", statement="Their latest video has 12000 views",
                           source="YouTube Data API", provenance={"competitor_stat_id": str(st)})
        row = c.execute("select retention, expires_at from evidence where id = %s", (e,)).fetchone()
        assert row["retention"] == "competitor_stat_29d" and row["expires_at"] is not None
        kept = I.add_evidence(c, i, actor=P_, type="competitor_observation", statement="Their thumbnails use red arrows",
                              source="viewed on YouTube")
        c.execute("update evidence set expires_at = now() - interval '1 minute' where id = %s", (e,))   # a day passes
    retention.run(c, env["ws"])
    with db.tenant(c, env["ws"]):
        assert c.execute("select 1 from evidence where id = %s", (e,)).fetchone() is None
        assert c.execute("select 1 from evidence where id = %s", (kept,)).fetchone() is not None   # written notes stay
    assert retention.verify(c, env["ws"])["stale_evidence"] == 0


# -- comparison and ranking -------------------------------------------------------------------------

def test_ranking_uses_only_person_comparisons_and_shows_uncertainty(env):
    c = env["conn"]
    with db.tenant(c, env["ws"]):
        a, b, d, e = (ready(c, t) for t in ("Alpha", "Bravo", "Charlie", "Delta"))
        s = compare.suggest(c, a, b)
        assert compare.ranking(c)["ranked"] == []                            # a suggestion alone counts for nothing
        for x, y in ((a, b), (a, d), (b, d), (a, e)):
            compare.record(c, x, y, "a", "The first has the clearer mystery hook.", person="hamdan")
        r = compare.ranking(c)
        assert [x["title"] for x in r["ranked"]][0] == "Alpha"
        top = r["ranked"][0]
        assert len(top["plausible_positions"]) == 2 and top["vs_next"] in ("clearly above", "probably above", "too close to call")
        assert any(x["under_compared"] for x in r["ranked"])
        assert "not a measurement" in r["method"]
        compare.adopt(c, s["suggestion_id"], person="hamdan")
        assert c.execute("select count(*) as n from comparison where accepted_from = %s", (s["suggestion_id"],)).fetchone()["n"] == 1
        with pytest.raises(psycopg.errors.CheckViolation):            # reasoning is required
            c.execute("insert into comparison (workspace_id, idea_a, idea_b, outcome, judge_kind, judge_ref, reasoning,"
                      " evidence_snapshot, author_kind, author_ref) values (app_workspace(), %s, %s, 'a', 'person', 'h', 'ok',"
                      " '{}', 'person', 'h')", (a, b))


def test_suggestion_reports_each_factor_once(env):
    c = env["conn"]
    with db.tenant(c, env["ws"]):
        a, b = ready(c, "Alpha"), ready(c, "Bravo", needs_show_footage=True)
        I.add_claim(c, b, "Viewers care", actor=P_)
        s = compare.suggest(c, a, b)
        assert set(s["factors"]) == {"claim_support", "rights_risk"} and s["outcome"] == "a"
        assert "cannot judge audience interest" in s["reasoning"]


def test_contradictions_and_cycles_are_flagged_and_stale_comparisons_weigh_less(env):
    c = env["conn"]
    with db.tenant(c, env["ws"]):
        a, b, d = ready(c, "Alpha"), ready(c, "Bravo"), ready(c, "Charlie")
        compare.record(c, a, b, "a", "Alpha has the better hook here.", person="h")
        compare.record(c, b, d, "a", "Bravo has the better hook here.", person="h")
        compare.record(c, d, a, "a", "Charlie has the better hook here.", person="h")
        compare.record(c, a, b, "b", "On reflection Bravo is stronger.", person="h")
        kinds = {x["kind"] for x in compare.ranking(c)["conflicts"]}
        assert "contradiction" in kinds
        I.add_evidence(c, a, actor=P_, type="human_judgement", statement="New angle found", confidence="low")
        w = {x["reasoning"]: x["w"] for x in compare._weighted(c)}
        assert w["Alpha has the better hook here."] < w["Bravo has the better hook here."]   # new evidence since then
        ex = compare.explain(c, a, b)
        assert len(ex["direct"]) == 2


def _figure(c, ch, provisional):
    return c.execute("insert into metric_value (workspace_id, channel_id, yt_video_id, grain, period_start, period_end, metric,"
                     " value, provisional, source, author_kind, author_ref) values (app_workspace(), %s, 'vid', 'window',"
                     " '2026-12-01', '2026-12-14', %s, 120, %s, 'youtube_analytics', 'step', 'test') returning id",
                     (ch, "views" if provisional else "estimatedMinutesWatched", provisional)).fetchone()["id"]


def test_genuine_published_results_change_comparison_confidence(env):
    c = env["conn"]
    with db.tenant(c, env["ws"]):
        a, b, d = ready(c, "Alpha"), ready(c, "Bravo"), ready(c, "Charlie")
        cid = compare.record(c, a, b, "a", "Alpha has the better hook here.", person="h")
        cid2 = compare.record(c, b, d, "a", "Bravo has the better hook here.", person="h")
        with pytest.raises(I.PlanningError, match="cite"):
            experiments.published_outcome(c, cid, "agrees", basis={}, person="h")
        with pytest.raises(I.PlanningError, match="do not exist"):
            experiments.published_outcome(c, cid, "agrees", basis={"metric_value_ids": [str(uuid.uuid4())]}, person="h")
        early = _figure(c, env["ch"], True)
        with pytest.raises(I.PlanningError, match="provisional"):
            experiments.published_outcome(c, cid, "agrees", basis={"metric_value_ids": [str(early)]}, person="h")
        final = str(_figure(c, env["ch"], False))
        experiments.published_outcome(c, cid, "agrees", basis={"metric_value_ids": [final]}, person="h")
        experiments.published_outcome(c, cid2, "disagrees", basis={"metric_value_ids": [final]}, person="h")
        w = {x["id"]: x for x in compare._weighted(c)}
        assert w[str(cid)]["w"] == 1.5 and "later results agreed" in w[str(cid)]["notes"]
        assert w[str(cid2)]["w"] == 0.5 and "later results disagreed" in w[str(cid2)]["notes"]
        o = c.execute("select * from comparison_outcome where comparison_id = %s", (cid,)).fetchone()
        assert o["source"] == "published_results" and o["basis"]["metric_value_ids"] == [final]
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("delete from comparison_outcome")


# -- pipelines, capacity, calendar -------------------------------------------------------------------

def test_recommender_compares_every_saved_pipeline_and_blocks_paid_and_unrighted_ones(env):
    c = env["conn"]
    with db.tenant(c, env["ws"]):
        i = idea(c, needs_show_footage=True)
        r = recommend.for_idea(c, I.get(c, i))
        names = {o["pipeline"].split(" v")[0] for o in r["options"]}
        assert {"clip_commentary", "narrated_documentary", "still_image_story", "generated_hybrid"} <= names
        hy = next(o for o in r["options"] if o["pipeline"].startswith("generated_hybrid"))
        assert hy["blocked_by"] and any("paid" in x or "budget" in x for x in hy["blocked_by"])
        for o in r["options"]:
            assert o["time"]["basis"] and o["cost"]
        assert not r["recommended"].startswith("generated_hybrid")


def test_scheduling_needs_approval_a_pipeline_workers_and_capacity(env):
    c = env["conn"]
    with db.tenant(c, env["ws"]):
        i = ready(c, "Alpha", env["ch"], target_minutes=8)
        day = dt.date.today() + dt.timedelta(days=14)
        with pytest.raises(capacity.CapacityError, match="approved"):
            capacity.schedule(c, i, day, actor=P_)
        I.approve(c, "idea", i, person="h")
        with pytest.raises(capacity.CapacityError, match="pipeline"):
            capacity.schedule(c, i, day, actor=P_)
        I.approve(c, "pipeline_choice", i, person="h", detail={"pipeline": "clip_commentary v1"})
        with pytest.raises(capacity.CapacityError, match="worker"):
            capacity.schedule(c, i, day, actor=P_)
    local.local_worker(c, env["ws"])
    with db.tenant(c, env["ws"]):
        out = capacity.schedule(c, i, day, actor=P_)
        assert I.get(c, i)["status"] == "planned" and out["week"]["videos"] == 1
        assert capacity.workload(c, i)["script_h"] == 0                      # Claude writes; only approvals take his time
        c.execute("update capacity_setting set review_hours_per_week = 0.4")
        j = ready(c, "Bravo", env["ch"])
        I.approve(c, "idea", j, person="h")
        I.approve(c, "pipeline_choice", j, person="h", detail={"pipeline": "clip_commentary v1"})
        with pytest.raises(capacity.CapacityError, match="over capacity.*first week with room"):
            capacity.schedule(c, j, day, actor=P_)
        c.execute("update capacity_setting set review_hours_per_week = 40")
        capacity.set_target(c, env["ch"], 1, actor=P_)
        out2 = capacity.schedule(c, j, day, actor=P_)                     # fits capacity, but over the channel target
        assert out2["warnings"] and "above its target of 1" in out2["warnings"][0]


def test_calendar_shows_each_channel_against_its_target(env):
    c = env["conn"]
    with db.tenant(c, env["ws"]):
        capacity.set_target(c, env["ch"], 3, actor=P_)
        cal = capacity.calendar(c, dt.date.today(), 2)
        rows = {r["channel"]: r for r in cal[0]["channels"]}
        assert rows["first"]["target"] == 3 and rows["first"]["status"] == "short"
        assert capacity.settings(c)["basis"]                 # capacity figures say they are estimates


# -- treatment plans ----------------------------------------------------------------------------------

def test_plan_records_each_beat_and_blocks_missing_rights(env):
    c = env["conn"]
    with db.tenant(c, env["ws"]):
        i = idea(c)
        bad = T.plan(c, T.build(c, i, SCRIPT, "clip_commentary", actor=P_))      # no asset given
        assert bad["problems"] and any("registered asset" in x for x in bad["problems"])
        with pytest.raises(I.PlanningError, match="problems"):
            T.approve(c, bad["id"], person="h")
        ok = T.plan(c, T.build(c, i, SCRIPT, "clip_commentary", assets={"film": env["film"]}, actor=P_))
        assert ok["version"] == 2 and not ok["problems"]
        b = {x["beat_id"]: x for x in ok["beats"]}
        first = ok["beats"][1]
        assert first["viewer_effect"] == "curiosity" and first["rights"]["basis"] == "own_work"
        assert any(x["treatment"] == "bite" and float(x["timing_s"]) == pytest.approx(3.7) for x in b.values())
        assert T.plan(c, bad["id"])["status"] == "superseded"


def test_changing_a_treatment_makes_a_new_validated_version(env):
    c = env["conn"]
    with db.tenant(c, env["ws"]):
        i = idea(c)
        p1 = T.plan(c, T.build(c, i, SCRIPT, "clip_commentary", assets={"film": env["film"]}, actor=P_))
        beat = p1["beats"][3]["beat_id"]
        p2 = T.plan(c, T.change_treatment(c, p1["id"], beat, "generated_image", actor=P_, params={"scene": "lens"}))
        assert p2["version"] == 2
        assert any("does not offer" in x for x in p2["problems"])            # clip pipeline has no generated images
        with pytest.raises(I.PlanningError, match="not a registered"):
            T.change_treatment(c, p2["id"], beat, "character_animation", actor=P_)
        cat = T.CATALOGUE
        assert cat["character animation"][0] is None and cat["generated video"][0] is None


def test_only_an_approved_plan_for_an_approved_idea_reaches_production(env):
    c = env["conn"]
    with db.tenant(c, env["ws"]):
        i = ready(c, "Alpha", env["ch"])
        pid = T.build(c, i, SCRIPT, "clip_commentary", assets={"film": env["film"]}, actor=P_)
        with pytest.raises(I.PlanningError, match="not approved"):
            T.produce(c, env["store"], env["ws"], pid, person="h")
        T.approve(c, pid, person="h")
        with pytest.raises(I.PlanningError, match="idea is not approved"):
            T.produce(c, env["store"], env["ws"], pid, person="h")
        I.approve(c, "idea", i, person="h")
        with pytest.raises(I.PlanningError, match="pipeline choice"):
            T.produce(c, env["store"], env["ws"], pid, person="h")
        I.approve(c, "pipeline_choice", i, person="h", detail={"pipeline": "clip_commentary v1"})
        prod = T.produce(c, env["store"], env["ws"], pid, person="h")
        assert I.get(c, i)["status"] == "in_production" and I.get(c, i)["production_id"] == prod


# -- packaging ----------------------------------------------------------------------------------------

def _thumb(env, name, colour, text_box=True, shape="circle"):
    im = Image.new("RGB", (1280, 720), (20, 20, 30))
    d = ImageDraw.Draw(im)
    if shape == "circle":
        d.ellipse((700, 150, 1150, 600), fill=colour)
    else:
        d.rectangle((100, 100, 500, 650), fill=colour)
    if text_box:
        d.rectangle((60, 520, 640, 680), fill=(255, 255, 255))
        d.text((80, 560), "HE LIED", fill=(0, 0, 0))
    p = env["tmp"] / f"{name}.png"
    im.save(p)
    return str(p)


def test_title_checks_and_distinctness(env):
    c = env["conn"]
    with db.tenant(c, env["ws"]):
        i = idea(c, description="The keeper lied about the lamp", topic="lighthouse keeper")
        t1 = P.add_title(c, i, "Why the Keeper Lied About the Lamp", actor=P_)
        P.add_title(c, i, "The Keeper Lied About the Lamp Why", actor=P_)          # reordered
        P.add_title(c, i, "Why The Keeper REALLY Lied About The Lamp", actor=P_)   # hype word only
        P.add_title(c, i, "Nobody Climbed These Stairs for Forty Years", actor=P_)
        P.add_title(c, i, "x" * 120, actor=P_)
        checks = c.execute("select checks from title_variant where id = %s", (t1,)).fetchone()["checks"]["checks"]
        assert {x["check"] for x in checks} >= {"length_limit", "relevance", "audience_fit"}
        long = c.execute("select checks from title_variant where text = %s", ("x" * 120,)).fetchone()["checks"]["checks"]
        assert next(x for x in long if x["check"] == "length_limit")["result"] == "fail"
        d = P.distinct_set(c, i)
        found = {f["check"] for f in d["titles"]}
        assert "reordered" in found and "same_promise" in found
        assert d["distinct_titles"] < d["titles_count"]
        too_long = c.execute("select id from title_variant where text = %s", ("x" * 120,)).fetchone()["id"]
        with pytest.raises(I.PlanningError, match="critical"):
            P.approve_variant(c, "title", too_long, person="h")
        P.approve_variant(c, "title", t1, person="h")
        assert c.execute("select status from title_variant where id = %s", (t1,)).fetchone()["status"] == "approved"
        assert I.latest_approval(c, "title", t1)["author_kind"] == "person"


def test_thumbnail_checks_colour_swaps_and_overrides(env):
    c = env["conn"]
    with db.tenant(c, env["ws"]):
        i = idea(c)
        a = P.add_thumbnail(c, env["store"], env["ws"], i, _thumb(env, "a", (230, 60, 40)), actor=P_, subject="keeper",
                            overlay_text="HE LIED", overlay_box=[0.05, 0.72, 0.45, 0.22])
        b = P.add_thumbnail(c, env["store"], env["ws"], i, _thumb(env, "b", (40, 90, 230)), actor=P_, subject="keeper",
                            overlay_text="HE LIED", overlay_box=[0.05, 0.72, 0.45, 0.22])
        same = P.add_thumbnail(c, env["store"], env["ws"], i, _thumb(env, "a", (230, 60, 40)), actor=P_, subject="keeper")
        P.add_thumbnail(c, env["store"], env["ws"], i, _thumb(env, "d", (240, 200, 30), text_box=False, shape="rect"),
                        actor=P_, subject="the stairs", focal_point="empty stairwell")
        d = P.distinct_set(c, i)
        checks = {(f["variant"], f["check"]) for f in d["thumbnails"]}
        assert (str(b), "colour_swap") in checks and (str(same), "identical") in checks
        with pytest.raises(I.PlanningError, match="cannot be overridden"):
            P.override(c, a, same, "identical", person="h", reason="I want both of them anyway")
        with pytest.raises(I.PlanningError, match="reason"):
            P.override(c, a, b, "colour_swap", person="h", reason="ok")
        P.override(c, a, b, "colour_swap", person="h", reason="Colour is the thing we want to test")
        d2 = P.distinct_set(c, i)
        assert any(f["check"] == "colour_swap" and f["overridden"] for f in d2["thumbnails"])
        assert c.execute("select count(*) as n from approval where subject_type = 'distinctness_override'").fetchone()["n"] == 1
        ch = c.execute("select checks from thumbnail_variant where id = %s", (a,)).fetchone()["checks"]["checks"]
        assert {x["check"] for x in ch} >= {"aspect", "contrast", "mobile_text_size", "text_contrast"}


def test_context_test_catches_promises_the_video_does_not_keep(env):
    c = env["conn"]
    with db.tenant(c, env["ws"]):
        i = idea(c, description="The keeper lied about the lamp", topic="lighthouse")
        T.build(c, i, SCRIPT, "clip_commentary", assets={"film": env["film"]}, actor=P_)
        th = P.add_thumbnail(c, env["store"], env["ws"], i, _thumb(env, "a", (230, 60, 40)), actor=P_, subject="keeper lamp",
                             overlay_text="HE LIED", overlay_box=[0.05, 0.72, 0.45, 0.22])
        good = P.add_title(c, i, "Why the Keeper Lied About the Lamp", actor=P_)
        bad = P.add_title(c, i, "The Keeper Died in 1987 and Everyone Was Banned", actor=P_)
        g = P.context_test(c, good, th, actor=P_)
        b = P.context_test(c, bad, th, actor=P_)
        assert not g["blocked"] and b["blocked"]
        acc = next(x for x in b["automated"] if x["check"] == "accurate_to_video")
        assert "1987" in acc["detail"] and "died" in acc["detail"]
        assert "not a prediction of click-through rate" in g["note"] and g["needs_a_person"]
        P.person_assessment(c, good, th, person="h", clear=True, compelling=False, note="clear but flat")
        assert c.execute("select count(*) as n from packaging_check where assessed_by = 'person'").fetchone()["n"] == 1


# -- experiments -------------------------------------------------------------------------------------------

def test_experiments_need_distinct_variants_and_a_person_to_run(env):
    c = env["conn"]
    with db.tenant(c, env["ws"]):
        i = idea(c, channel_id=env["ch"])
        t1 = P.add_title(c, i, "Why the Keeper Lied About the Lamp", actor=P_)
        t2 = P.add_title(c, i, "The Keeper Lied About the Lamp Why", actor=P_)
        t3 = P.add_title(c, i, "Nobody Climbed These Stairs for Forty Years", actor=P_)
        with pytest.raises(I.PlanningError, match="not genuinely different"):
            experiments.create(c, i, objective="Does a mystery title beat a fact title?", tests="title",
                               a={"title": t1}, b={"title": t2}, actor=P_)
        e = experiments.create(c, i, objective="Does a mystery title beat a fact title?", tests="title",
                               a={"title": t1}, b={"title": t3}, actor=P_)
        with pytest.raises(I.PlanningError, match="approve"):
            experiments.set_status(c, e, "running", person="h")
        experiments.approve(c, e, person="h")
        with pytest.raises(I.PlanningError, match="publishing is locked"):
            experiments.set_status(c, e, "running", person="h")


def test_results_need_youtube_verdict_and_lessons_stay_narrow(env):
    c = env["conn"]
    with db.tenant(c, env["ws"]):
        i = idea(c, channel_id=env["ch"])
        t1 = P.add_title(c, i, "Why the Keeper Lied About the Lamp", actor=P_)
        t3 = P.add_title(c, i, "Nobody Climbed These Stairs for Forty Years", actor=P_)
        e = experiments.create(c, i, objective="Does a mystery title beat a fact title?", tests="title",
                               a={"title": t1}, b={"title": t3}, actor=P_)
        with pytest.raises(psycopg.errors.RaiseException, match="verdict"):
            with c.transaction():
                experiments.record_result(c, e, source="youtube_test_and_compare", outcome="a", metrics={},
                                          evidence_ref="studio screenshot", limitations="One week only, small sample.",
                                          person="h")
        with pytest.raises(psycopg.errors.RaiseException, match="cannot name"):
            with c.transaction():
                experiments.record_result(c, e, source="first_party_analytics", outcome="a", metrics={"views": 10},
                                          evidence_ref="metric ids", limitations="Views alone, no split.", person="h")
        inc = experiments.record_result(c, e, source="first_party_analytics", outcome="inconclusive", metrics={"views": 10},
                                        evidence_ref="metric ids", limitations="Views alone, no split.", person="h")
        assert experiments.learn(c, inc, factor="mystery_title", statement="Mystery titles do better here.", person="h") is None
        win = experiments.record_result(c, e, source="youtube_test_and_compare", outcome="a",
                                        metrics={"youtube_verdict": "a", "watch_time_share": [0.56, 0.44]},
                                        evidence_ref="studio screenshot 2026-12-30", limitations="One video, two weeks.",
                                        person="h")
        lid = experiments.learn(c, win, factor="mystery_title", statement="On this channel a mystery title won once.", person="h")
        l = c.execute("select * from lesson where id = %s", (lid,)).fetchone()
        assert l["scope"] == "this_channel" and l["strength"] == "one_experiment"
        assert [x["statement"] for x in experiments.lessons_for(c, env["ch"])] == ["On this channel a mystery title won once."]
        assert experiments.lessons_for(c, env["ch2"]) == []                    # one channel's lesson is not another's
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("update experiment_result set outcome = 'b'")


# -- workspace isolation and the web --------------------------------------------------------------------

def test_another_workspace_sees_no_planning_data(env):
    c = env["conn"]
    with db.tenant(c, env["ws"]):
        idea(c)
    with db.tenant(c, env["other"]["ws"]):
        for t in ("idea", "idea_event", "evidence", "comparison", "approval", "treatment_plan", "title_variant", "experiment"):
            assert c.execute(f"select count(*) as n from {t}").fetchone()["n"] == 0, t


def test_plan_routes_enforce_roles_and_the_page_renders(conn, dsn, env):
    import httpx
    from fastapi.testclient import TestClient
    from creatoros import api, auth
    from tests.test_signin import CLIENT, ISSUER, SECRET, FakeIdP, sign_in
    idp = FakeIdP()
    idp.email = env["email"]
    prov = auth.Provider(ISSUER, CLIENT, "x", "http://testserver/auth/callback",
                         http=httpx.Client(transport=httpx.MockTransport(idp.handler)))
    app = api.create_app(dsn, store=env["store"], provider=prov, session_secret=SECRET, cookie_secure=False)
    H = {"X-Requested-With": "CreatorOS"}
    with TestClient(app, follow_redirects=False) as cl:
        sign_in(cl, idp)
        a = cl.post("/api/v1/ideas", headers=H, json={"working_title": "Alpha", "channel_id": str(env["ch"])}).json()["id"]
        b = cl.post("/api/v1/ideas", headers=H, json={"working_title": "Bravo"}).json()["id"]
        assert cl.post("/api/v1/ideas", json={"working_title": "x"}).status_code == 403          # cross-site
        assert cl.post("/api/v1/compare", headers=H, json={"a": a, "b": b, "outcome": "a",
                                                          "reasoning": "Alpha has the clearer hook."}).status_code == 200
        assert cl.post(f"/api/v1/approvals/idea/{a}", headers=H, json={}).status_code == 422     # still in inbox
        r = cl.get("/api/v1/ranking").json()
        assert r["ranked"][0]["title"] == "Alpha"
        page = cl.get("/ideas").text                                # an idea without a channel is said to have none, never given one
        assert "Alpha" in page and "Bravo" in page.split("No channel chosen", 1)[1] and "Strongest on" not in page
        assert cl.get("/api/v1/calendar").status_code == 200
        assert cl.get(f"/api/v1/ideas/{a}").json()["pipelines"]["options"]
        paths = {r.path for r in app.routes}
        # Phase 6: publishing exists only in the gated publishing module (plus the publishing sign-in route)
        assert all(p.startswith(("/api/v1/publishing", "/publishing")) or p.endswith("/youtube/connect-publish")
                   for p in paths if "publish" in p)
