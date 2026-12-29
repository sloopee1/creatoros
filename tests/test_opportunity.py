"""Phase 8 acceptance tests: opportunity intelligence and experiments (Tests 1-14; Test 15 is the full suite)."""
import datetime as dt
import uuid

import psycopg
import pytest

from creatoros import auth, clock, db, finance, policy, retention
from creatoros.opportunity import comparer, intel, lessons, proposals, rules, trials
from creatoros.opportunity.common import OpportunityError
from creatoros.planning import compare as P4
from creatoros.planning import ideas as I
from creatoros.production import engine, pipeline

NOW = dt.datetime.now(dt.timezone.utc)
TODAY = dt.date.today()


@pytest.fixture()
def O(conn, two_workspaces):
    w = two_workspaces[0]
    ws, owner = w["ws"], str(w["owner"])
    ch, ch2 = w["channels"]
    with db.tenant(conn, ws):
        ed = conn.execute("insert into user_account (workspace_id, email, display_name, author_kind, author_ref) values"
                          " (app_workspace(), %s, 'Ed', 'step', 't') returning id", (f"ed-{uuid.uuid4().hex[:6]}@example.test",)).fetchone()["id"]
        conn.execute("insert into membership (workspace_id, user_id, role, author_kind, author_ref) values (app_workspace(), %s,"
                     " 'editor', 'step', 't')", (ed,))
        auth.grant_channel(conn, by_user=w["owner"], user_id=ed, channel_id=ch)          # the editor reaches channel 1 only
        engine.save_pipeline(conn, pipeline.load_builtin("coded_explainer"), actor=("person", owner))
        engine.save_pipeline(conn, pipeline.load_builtin("generated_hybrid"), actor=("person", owner))
        rules.seed_default(conn, actor=("person", owner))
    return {"c": conn, "ws": ws, "owner": ("person", owner), "editor": ("person", str(ed)), "ch": ch, "ch2": ch2,
            "other": two_workspaces[1]}


def T(O):
    return db.tenant(O["c"], O["ws"])


def metric(O, value, *, metric="views", day=10, channel=None, video=None, provisional=False):
    video = video or "v" + uuid.uuid4().hex[:8]
    return O["c"].execute(
        "insert into metric_value (workspace_id, channel_id, yt_video_id, grain, period_start, period_end, metric, value,"
        " provisional, source, author_kind, author_ref) values (app_workspace(), %s, %s, 'day', %s, %s, %s, %s, %s,"
        " 'youtube_analytics', 'step', 'ingest') returning id",
        (channel or O["ch"], video, TODAY - dt.timedelta(days=day), TODAY - dt.timedelta(days=day), metric, value,
         provisional)).fetchone()["id"]


def told(**kw):
    """What every new lesson must also say (phase 17)."""
    return {"format": "coded explainer", "sample": "2 videos, 9,000 views", "alternatives": ["the season helped both", "both were on the same famous lighthouse"],
            "use": "pick the next lighthouse topic first", "recheck_by": (clock.today() + dt.timedelta(days=60)).isoformat(), "recheck_how": "two lighthouse videos that miss the bar", **kw}


def opp(O, actor=None, channel=True, **kw):
    args = dict(kind="niche", name="Lighthouse history explainers", description="Short explainers on how lighthouses work",
                target_audience="curious adults who watch history explainers", direction="engineering history, coded visuals",
                assumptions=["people search for how lighthouses work"], risks=["narrow topic"], pipelines=["coded_explainer"],
                next_validation="one test video measured over two weeks", channel_id=O["ch"] if channel else None)
    args.update(kw)
    return intel.create(O["c"], actor=actor or O["editor"], **args)


def strong(O, oid, actor=None):
    """Two verified supporting items from two sources: first-party analytics and a public source."""
    a = actor or O["editor"]
    m = [metric(O, 1200, day=12), metric(O, 1500, day=11)]
    e1 = intel.add_evidence(O["c"], oid, actor=a, type="first_party_analytics", component="audience_interest",
                            statement="Our two lighthouse videos each passed a thousand views in their first day",
                            source="YouTube Analytics (our channel)", source_ref="metric_value", observed_at=NOW,
                            verification="verified", provenance={"metric_value_ids": [str(x) for x in m]})
    e2 = intel.add_evidence(O["c"], oid, actor=a, type="public_info", component="audience_needs",
                            statement="Forum threads keep asking how Fresnel lenses focus light",
                            source="r/AskEngineers search", source_ref="https://example.test/thread", observed_at=NOW,
                            verification="verified")
    return [e1, e2], m


# -- Test 1: evidence provenance ------------------------------------------------------------------------------------

def test_01_every_evidence_item_has_source_timestamp_classification_and_provenance(O):
    c = O["c"]
    with T(O):
        oid = opp(O)
        (e1, e2), m = strong(O, oid)
        comp = c.execute("insert into competitor (workspace_id, yt_channel_id, label, author_kind, author_ref) values"
                         " (app_workspace(), %s, 'Big Lens Channel', 'person', %s) returning id",
                         ("UC" + "c" * 22, O["owner"][1])).fetchone()["id"]
        st = c.execute("insert into competitor_stat (workspace_id, competitor_id, fetched_at, expires_at, payload, author_kind,"
                       " author_ref) values (app_workspace(), %s, now(), now() + interval '29 days', '{\"views\": 50000}',"
                       " 'step', 'fetch') returning id", (comp,)).fetchone()["id"]
        intel.add_evidence(c, oid, actor=O["editor"], type="competitor_current", component="competition",
                           statement="Big Lens Channel's latest video shows 50,000 views today", source="YouTube Data API"
                           " (fetched on demand)", source_ref=f"competitor_stat:{st}", observed_at=NOW,
                           provenance={"competitor_stat_id": str(st)})
        intel.add_evidence(c, oid, actor=O["editor"], type="competitor_observation", component="competition",
                           statement="Their thumbnails all use the same close-up lens shot", source="our notes",
                           observed_at=NOW, provenance={"competitor": str(comp)})
        intel.add_evidence(c, oid, actor=O["editor"], type="calculated", component="channel_performance",
                           statement="Our lighthouse videos averaged 1350 views on day one", source="CreatorOS calculation",
                           source_ref="metric_value", observed_at=NOW, verification="verified",
                           provenance={"calculation": {"formula": "mean(views day 1)", "inputs": [str(x) for x in m],
                                                       "metric_value_ids": [str(x) for x in m]}})
        intel.add_evidence(c, oid, actor=O["editor"], type="ai_hypothesis", component="repeatability",
                           statement="Other coastal engineering topics could become a series", source="rules suggest@1",
                           observed_at=NOW, confidence="low", provenance={"rules": "suggest@1"})
        intel.add_evidence(c, oid, actor=O["editor"], type="prediction", component="durability",
                           statement="Interest should hold through the year", source="our judgement", observed_at=NOW,
                           confidence="low", provenance={"basis": "searches look steady in our own notes"})
        rows = intel.evidence(c, oid)
        assert len(rows) == 7
        for r in rows:
            assert r["source"] and r["observed_at"] and r["classification"] and r["provenance"], r
        cls = {r["type"]: r["classification"] for r in rows}
        assert cls == {"first_party_analytics": "observed", "public_info": "observed", "competitor_current": "observed",
                       "competitor_observation": "qualitative", "calculated": "calculated", "ai_hypothesis": "hypothesis",
                       "prediction": "prediction"}
        cur = [r for r in rows if r["type"] == "competitor_current"][0]
        assert cur["retention"] == "competitor_stat_29d" and cur["expires_at"] <= cur["observed_at"] + dt.timedelta(days=29)
        assert all(r["provenance"]["recorded_by"] == f"person:{O['editor'][1]}" for r in rows)
        assert intel.get(c, oid)["status"] == "evidence_backed"
        ev = intel.evaluate(c, oid, actor=O["editor"])
        comps = {x["component"]: x for x in ev["components"]}
        assert comps["audience_interest"]["assessment"] == "supported"
        assert comps["repeatability"]["assessment"] == "unproven" and comps["repeatability"]["evidence_kinds"] == ["inferred"]
        assert comps["durability"]["evidence_kinds"] == ["predicted"]
        assert comps["feasibility"]["calculated"][0]["fact"] == "saved and runnable"
        assert "50,000" not in str(ev["components"]) and "competitor figure (expires" in str(comps["competition"])
        assert all(x["missing"] or x["assessment"] == "supported" for x in ev["components"])
        assert ev["summary"]["note"].endswith("no overall score") and "score" not in ev["summary"]["tally"]


# -- Test 2: unsupported claims ------------------------------------------------------------------------------------

def test_02_unsupported_claims_are_refused_or_kept_as_hypotheses(O):
    c = O["c"]
    with T(O):
        oid = opp(O)
        cases = [
            dict(type="ai_hypothesis", statement="This niche is huge", verification="verified", confidence="high",
                 provenance={"model": "x"}),
            dict(type="observed_fact", statement="Lighthouse videos get lots of views", verification="verified"),
            dict(type="observed_fact", statement="Lighthouse videos average 40,000 views"),
            dict(type="human_judgement", statement="It could reach 100,000 subscribers", confidence="medium"),
            dict(type="first_party_analytics", statement="Our videos do well", verification="verified", source_ref="x",
                 provenance={"metric_value_ids": [str(uuid.uuid4())]}),
            dict(type="ai_hypothesis", statement="Viewers want deeper dives", confidence="low"),     # no model named
            dict(type="estimate", statement="About 3 videos a week are feasible", confidence="low"),  # no basis
            dict(type="experiment_result", statement="We tested it and it worked", provenance={"trial_id": str(uuid.uuid4())}),
        ]
        for k, case in enumerate(cases):
            with pytest.raises(OpportunityError):
                intel.add_evidence(c, oid, actor=O["editor"], source="somewhere", observed_at=NOW, **case)
        with pytest.raises(OpportunityError, match="source"):
            intel.add_evidence(c, oid, actor=O["editor"], type="public_info", statement="x" * 10, source="", observed_at=NOW)
        with pytest.raises(OpportunityError, match="timestamp"):
            intel.add_evidence(c, oid, actor=O["editor"], type="public_info", statement="x" * 10, source="s", observed_at=None)
        # the same claim, honestly labelled, is kept as a hypothesis, never verified
        h = intel.add_evidence(c, oid, actor=O["editor"], type="ai_hypothesis", statement="This niche may be large",
                               source="rules suggest@1", observed_at=NOW, confidence="low", provenance={"rules": "suggest@1"})
        row = c.execute("select * from opportunity_evidence where id = %s", (h,)).fetchone()
        assert row["classification"] == "hypothesis" and row["verification"] == "not_verifiable"
        assert intel.get(c, oid)["status"] == "hypothesis"
        with pytest.raises(OpportunityError, match="not enough verified evidence"):
            intel.set_status(c, oid, "evidence_backed", actor=O["editor"])
        with pytest.raises(psycopg.errors.CheckViolation), c.transaction():       # the database refuses it too
            c.execute("update opportunity_evidence set verification = 'verified', source_ref = 'x' where id = %s", (h,))
        with pytest.raises(OpportunityError, match="launch-rule"):
            intel.set_status(c, oid, "recommended", actor=O["editor"])


# -- Test 3: competitor retention ---------------------------------------------------------------------------------

def test_03_competitor_figures_expire_and_nothing_derived_from_them_is_kept(O):
    c = O["c"]
    with T(O):
        oid = opp(O)
        comp = c.execute("insert into competitor (workspace_id, yt_channel_id, label, author_kind, author_ref) values"
                         " (app_workspace(), %s, 'Rival', 'person', %s) returning id", ("UC" + "r" * 22, O["owner"][1])).fetchone()["id"]
        stats = {}
        for age in (2, 20, 31, 45):
            fetched = NOW - dt.timedelta(days=age)
            stats[age] = c.execute("insert into competitor_stat (workspace_id, competitor_id, fetched_at, expires_at, payload,"
                                   " author_kind, author_ref) values (app_workspace(), %s, %s, %s, '{\"views\": 900}', 'step',"
                                   " 'fetch') returning id", (comp, fetched, fetched + dt.timedelta(days=29))).fetchone()["id"]
            c.execute("insert into competitor_derived (workspace_id, competitor_stat_id, kind, value, author_kind, author_ref)"
                      " values (app_workspace(), %s, 'views_per_day', 30, 'step', 'calc')", (stats[age],))
        for age in (2, 20):
            intel.add_evidence(c, oid, actor=O["editor"], type="competitor_current", statement=f"Rival shows 900 views ({age}d)",
                               source="YouTube Data API", source_ref=f"competitor_stat:{stats[age]}", observed_at=NOW,
                               provenance={"competitor_stat_id": str(stats[age])})
        # evidence for an already-expired figure cannot even be added (stat 31 is past its expiry but not purged yet)
        ev31 = c.execute("select expires_at from competitor_stat where id = %s", (stats[31],)).fetchone()["expires_at"]
        assert ev31 < NOW
        # nothing derived may be stored: as evidence, as a calculation, or as revenue
        for bad in (dict(type="competitor_current", statement="Rival averages 30 views a day", provenance={
                        "competitor_stat_id": str(stats[2]), "derived": True}),
                    dict(type="calculated", statement="Rival grows 3 percent a week", source_ref="x", provenance={
                        "calculation": {"formula": "growth", "inputs": [f"competitor_stat:{stats[2]}"],
                                        "competitor_stat_ids": [str(stats[2])]}}),
                    dict(type="public_info", statement="Rival 900 views", source_ref="x", provenance={"competitor_stat_id": str(stats[2])})):
            with pytest.raises(OpportunityError, match="(not stored|only be shown)"):
                intel.add_evidence(c, oid, actor=O["editor"], source="YouTube Data API", observed_at=NOW, **bad)
        with pytest.raises(OpportunityError, match="must cite the competitor_stat"):
            intel.add_evidence(c, oid, actor=O["editor"], type="competitor_current", statement="Rival shows lots today",
                               source="their page", source_ref="https://example.test", observed_at=NOW)
        with pytest.raises(psycopg.errors.CheckViolation), c.transaction():
            c.execute("insert into opportunity_evidence (workspace_id, opportunity_id, type, classification, statement, source,"
                      " observed_at, verification, provenance, author_kind, author_ref) values (app_workspace(), %s,"
                      " 'competitor_current', 'observed', 'Rival shows 900 views', 'api', now(), 'unverified', '{\"x\": 1}',"
                      " 'step', 't')", (oid,))
        with pytest.raises(OpportunityError, match="other channels"):
            intel.record_revenue(c, actor=O["editor"], subject_type="competitor", amount_usd="1000", period_start=TODAY,
                                 period_end=TODAY, scope="rival's ad revenue", classification="estimate", source="views x RPM",
                                 basis="900 views times a typical RPM", evidence_date=TODAY,
                                 provenance={"competitor_stat_id": str(stats[2])})
    # a 20-day-old figure is still held; fast-forward its expiry to show it leaves with its figure
    with T(O):
        c.execute("update competitor_stat set expires_at = now() - interval '1 minute' where id = %s", (stats[20],))
        c.execute("update competitor_derived set expires_at = now() - interval '1 minute' where competitor_stat_id = %s", (stats[20],))
        c.execute("update opportunity_evidence set expires_at = now() - interval '1 minute' where provenance->>'competitor_stat_id' = %s",
                  (str(stats[20]),))
    out = retention.run(c, O["ws"])
    assert out["verified"]["ok"] and out["counts"]["opportunity_evidence_competitor_stat"] == 1
    with T(O):
        left = {r["id"] for r in c.execute("select id from competitor_stat")}
        assert left == {stats[2]}                                        # 20 (forced), 31 and 45 days gone; 2 days kept
        assert c.execute("select count(*) as n from competitor_derived").fetchone()["n"] == 1
        ev = intel.evidence(c, oid)
        assert len(ev) == 1 and str(stats[2]) in str(ev[0]["provenance"])
        assert c.execute("select count(*) as n from competitor_derived where expires_at <= now()").fetchone()["n"] == 0


# -- Test 4: revenue ---------------------------------------------------------------------------------------------

def test_04_unsourced_revenue_cannot_be_saved_and_sourced_revenue_can(O):
    c = O["c"]
    base = dict(subject_type="channel", amount_usd="412.50", period_start=TODAY - dt.timedelta(days=30), period_end=TODAY,
                scope="AdSense revenue, channel 1, last 30 days", evidence_date=TODAY)
    with T(O):
        for bad, why in ((dict(classification="actual", source=""), "needs a source"),
                         (dict(classification="actual", source="YouTube Studio"), "source reference"),
                         (dict(classification="externally_reported", source="an interview"), "source reference"),
                         (dict(classification="estimate", source="my guess"), "basis"),
                         (dict(classification="fact", source="xyz", source_ref="y"), "classify"),
                         (dict(classification="actual", source="YouTube Studio", source_ref="screenshot", scope=""), "scope")):
            args = {**base, **bad}
            with pytest.raises(OpportunityError, match=why):
                intel.record_revenue(c, actor=O["editor"], **args)
        with pytest.raises(OpportunityError, match="cannot verify"):
            intel.record_revenue(c, actor=O["editor"], **{**base, "subject_type": "competitor"}, classification="actual",
                                 source="Social Blade", source_ref="https://example.test")
        # the database refuses unsourced figures even without the code
        for sql in ("insert into revenue_figure (workspace_id, subject_type, amount_micros, currency, period_start, period_end,"
                    " scope, classification, source, evidence_date, author_kind, author_ref) values (app_workspace(), 'channel',"
                    " 1, 'USD', current_date, current_date, 'ad revenue', 'actual', '', current_date, 'step', 't')",
                    "insert into revenue_figure (workspace_id, subject_type, amount_micros, currency, period_start, period_end,"
                    " scope, classification, source, evidence_date, author_kind, author_ref) values (app_workspace(), 'channel',"
                    " 1, 'USD', current_date, current_date, 'ad revenue', 'actual', 'Studio', current_date, 'step', 't')"):
            with pytest.raises(psycopg.errors.CheckViolation), c.transaction():
                c.execute(sql)
        ok = intel.record_revenue(c, actor=O["editor"], **base, classification="actual", source="YouTube Studio revenue report",
                                  source_ref="studio export 2026-12-20.csv")
        est = intel.record_revenue(c, actor=O["editor"], **{**base, "subject_type": "niche", "subject_label": "lighthouses"},
                                   classification="hypothetical", source="planning scenario",
                                   basis="if a channel like ours reached our current monthly views; a scenario, not a forecast")
        rows = {r["id"]: r for r in c.execute("select * from revenue_figure")}
        assert rows[ok]["classification"] == "actual" and rows[ok]["amount_micros"] == 412_500_000
        assert rows[est]["classification"] == "hypothetical" and rows[est]["basis"].startswith("if a channel")


# -- Test 5: channel proposal ---------------------------------------------------------------------------------------

def test_05_a_channel_proposal_is_saved_reviewed_and_no_channel_appears(O):
    c = O["c"]
    with T(O):
        channels = c.execute("select count(*) as n from channel").fetchone()["n"]
        grants = c.execute("select count(*) as n from youtube_grant").fetchone()["n"]
        oid = opp(O, kind="new_channel", channel=False, actor=O["owner"])
        (e1, e2), _ = strong(O, oid, actor=O["owner"])
        hyp = intel.add_evidence(c, oid, actor=O["owner"], type="human_judgement", statement="A coastal-engineering channel"
                                 " could stand on its own", source="owner", observed_at=NOW, confidence="medium",
                                 provenance={"note": "owner's view"})
        args = dict(concept="Coastal Engineering Explained: how sea structures work", target_audience="curious adults",
                    positioning="Calm, precise explainers of lighthouses, breakwaters and harbours",
                    differentiation="Coded diagrams of the mechanism, not stock footage; one structure per video",
                    formats=["8-minute explainer", "60-second short"], pipelines=["coded_explainer"],
                    example_concepts=["How a Fresnel lens bends light", "Why breakwaters are shaped like that"],
                    uploads_per_week=2, risks=["narrow audience"], uncertainties=["no data beyond two videos"],
                    launch_conditions=["two successful trials on the existing channel"],
                    reasons_not_to_launch=["evidence comes from two videos on one channel"])
        with pytest.raises(OpportunityError, match="verified"):
            proposals.create(c, oid, actor=O["owner"], demand_evidence=[hyp], **args)
        with pytest.raises(OpportunityError, match="reason not to launch"):
            proposals.create(c, oid, actor=O["owner"], demand_evidence=[e1], **{**args, "reasons_not_to_launch": []})
        pid = proposals.create(c, oid, actor=O["owner"], demand_evidence=[e1, e2], **args)
        p = proposals.get(c, pid)
        assert p["status"] == "draft" and p["workload"]["label"] == "estimate" and p["workload"]["uploads_per_week"] == 2
        assert p["workload"]["person_hours_per_week"] == 0.5 and p["workload"]["paid_steps"] == []
        proposals.submit(c, pid, actor=O["owner"])
        with pytest.raises(policy.PolicyDenied, match="owner"):
            proposals.review(c, pid, "approved_for_validation", actor=O["editor"], note="looks good")
    with T(O):
        proposals.review(c, pid, "approved_for_validation", actor=O["owner"], note="run the two trials first")
        assert proposals.get(c, pid)["status"] == "approved_for_validation"
        assert [h["kind"] for h in proposals.history(c, pid)] == ["created", "in_review", "approved_for_validation"]
        assert c.execute("select count(*) as n from channel").fetchone()["n"] == channels
        assert c.execute("select count(*) as n from youtube_grant").fetchone()["n"] == grants
        cols = {r["column_name"] for r in c.execute("select column_name from information_schema.columns where table_name ="
                                                    " 'channel_proposal'")}
        assert not any("channel_id" == x or "youtube" in x for x in cols)            # it has nowhere to put a channel


# -- Test 6: launch rules -----------------------------------------------------------------------------------------

def test_06_launch_rules_explain_themselves_and_never_launch(O):
    c = O["c"]
    with T(O):
        weak = opp(O, name="Untested idea", actor=O["owner"])
        r = rules.evaluate(c, "opportunity", weak, actor=O["owner"])
        assert r["recommendation"] == "insufficient_evidence"
        assert {x["rule"]: x["result"] for x in r["results"]}["evidence"] == "fail" and "at least 2 from 2" in r["explanation"]
        paid = opp(O, name="Needs paid pictures", pipelines=["generated_hybrid"], actor=O["owner"])
        strong(O, paid, actor=O["owner"])
        intel.evaluate(c, paid, actor=O["owner"])
        r = rules.evaluate(c, "opportunity", paid, actor=O["owner"])
        assert r["recommendation"] == "pause" and "generated_hybrid" in r["explanation"]
        good = opp(O, name="Tested lighthouse series", actor=O["owner"])
        strong(O, good, actor=O["owner"])
        intel.evaluate(c, good, actor=O["owner"])
        for comp, text in (("durability", "Search interest in lighthouse topics has held for years"),
                           ("competition", "Few channels explain the optics; most show scenery")):
            intel.add_evidence(c, good, actor=O["owner"], type="research_finding", component=comp, statement=text,
                               source=f"desk research ({comp})", source_ref="https://example.test/" + comp, observed_at=NOW,
                               verification="verified")
        intel.evaluate(c, good, actor=O["owner"])
        mid = rules.evaluate(c, "opportunity", good, actor=O["owner"])
        assert mid["recommendation"] == "continue" and "tested" in mid["explanation"]
        tid = _run_trial(O, good, outcome_views=5000)
        assert trials.get(c, tid)["outcome"] == "success"
        intel.evaluate(c, good, actor=O["owner"])
        r = rules.evaluate(c, "opportunity", good, actor=O["owner"])
        res = {x["rule"]: x for x in r["results"]}
        assert {x["result"] for x in r["results"]} == {"pass"}, [(x["rule"], x["result"], x["why"]) for x in r["results"]]
        assert r["recommendation"] == "launch_candidate" and "not an authorisation" in r["explanation"]
        assert all(x["rule_reason"] for x in r["results"]) and "capacity" in res and "videos/week" in res["capacity"]["why"]
        before = {t: c.execute(f"select count(*) as n from {t}").fetchone()["n"] for t in ("channel", "youtube_grant", "task",
                                                                                         "upload_job", "burst_request")}
        with pytest.raises(policy.PolicyDenied, match="owner"):
            rules.decide(c, r["id"], "accepted", actor=O["editor"], note="go")
    with T(O):
        rules.decide(c, r["id"], "accepted", actor=O["owner"], note="worth more planning time")
        assert intel.get(c, good)["status"] == "recommended"
        after = {t: c.execute(f"select count(*) as n from {t}").fetchone()["n"] for t in before}
        assert after == before                                             # nothing launched, created or queued
        with pytest.raises(psycopg.errors.RaiseException), c.transaction():
            c.execute("update rule_decision set recommendation = 'stop' where id = %s", (r["id"],))
        # stop rule: two failed trials and no success; stopping deletes nothing
        bad = opp(O, name="Fading idea", actor=O["owner"])
        strong(O, bad, actor=O["owner"])
        for _ in range(2):
            _run_trial(O, bad, outcome_views=10)
        r2 = rules.evaluate(c, "opportunity", bad, actor=O["owner"])
        assert r2["recommendation"] == "stop" and "2 failed" in r2["explanation"]
        rules.decide(c, r2["id"], "accepted", actor=O["owner"], note="stop spending time here")
        assert intel.get(c, bad)["status"] == "stopped" and len(intel.evidence(c, bad)) == 4     # 2 + both trial results
        assert c.execute("select count(*) as n from trial where opportunity_id = %s", (bad,)).fetchone()["n"] == 2
        with pytest.raises(OpportunityError, match="why it exists"):
            rules.set_rules(c, "strict", [{"id": "x", "kind": "min_evidence", "min_items": 9, "why": "because"}], actor=O["owner"])
        with pytest.raises(OpportunityError, match="justifies"):
            rules.set_rules(c, "strict", [{"id": "p", "kind": "performance", "metric": "views", "op": ">=", "value": 10000,
                                           "why": "a big number we would like to see"}], actor=O["owner"])


def _run_trial(O, oid, *, outcome_views, rule_key=None, predicted="success", informed_by=(), channel=None, actor=None):
    c, a = O["c"], actor or O["owner"]
    tid = trials.create(c, actor=a, name="Lighthouse test video", hypothesis="A lighthouse explainer finds an audience here",
                        reason="cheap check before a series", changing="topic: lighthouses", held_constant=["format", "length"],
                        success={"metric": "views", "op": ">=", "value": 1000, "aggregate": "sum", "basis": "our median video"},
                        failure={"metric": "views", "op": "<", "value": 300, "aggregate": "sum", "basis": "bottom quarter"},
                        min_observations=2, observation_days=2, start_condition="video goes out", end_condition="two days of"
                        " final figures", predicted_outcome=predicted, prediction_basis="two earlier videos did well",
                        opportunity_id=oid, rule_key=rule_key, informed_by=informed_by, channel_id=channel)
    trials.submit(c, tid, actor=a)
    trials.approve(c, tid, actor=O["owner"])
    trials.start(c, tid, actor=a)
    ch = channel or c.execute("select channel_id from trial where id = %s", (tid,)).fetchone()["channel_id"] or O["ch"]
    ms = [metric(O, outcome_views / 2, day=d, channel=ch, video=f"t{tid}") for d in (4, 3)]
    trials.complete(c, tid, actor=a, interpretation="Measured over two final days; one video, so the result is narrow",
                    metric_value_ids=ms)
    return tid


# -- Test 7: experiment lifecycle -----------------------------------------------------------------------------------

def test_07_an_experiment_runs_its_whole_lifecycle_with_audit_history(O):
    c = O["c"]
    with T(O):
        oid = opp(O)
        tid = trials.create(c, actor=O["editor"], name="Short vs long", hypothesis="Shorter explainers keep viewers longer",
                            reason="our long videos drop off early", changing="length 8 min -> 5 min", held_constant=["topic", "style"],
                            success={"metric": "averageViewPercentage", "op": ">=", "value": 50, "aggregate": "mean",
                                     "basis": "our current average is about 40"},
                            failure={"metric": "averageViewPercentage", "op": "<", "value": 40, "aggregate": "mean",
                                     "basis": "no better than today"},
                            min_observations=3, observation_days=3, start_condition="the shorter video is published by a person",
                            end_condition="three days of final figures", predicted_outcome="success",
                            prediction_basis="retention curves drop at minute five", opportunity_id=oid)
        assert trials.get(c, tid)["status"] == "proposed"
        with pytest.raises(OpportunityError, match="approved"):
            trials.start(c, tid, actor=O["editor"])
        trials.submit(c, tid, actor=O["editor"])
        with pytest.raises(policy.PolicyDenied, match="owner"):
            trials.approve(c, tid, actor=O["editor"])
    with T(O):
        trials.approve(c, tid, actor=O["owner"], note="go")
        trials.start(c, tid, actor=O["editor"])
        ms = [metric(O, v, metric="averageViewPercentage", day=d, video="short1") for v, d in ((55, 5), (58, 4), (52, 3))]
        out = trials.complete(c, tid, actor=O["editor"], metric_value_ids=ms,
                              interpretation="Shorter kept more of each view on this one video; not yet a rule")
        assert out["outcome"] == "success" and out["status"] == "completed" and out["observed"]["success_value"] == pytest.approx(55)
        t = trials.get(c, tid)
        assert t["actual"]["metric_value_ids"] == [str(x) for x in ms] and t["ended_at"] and t["started_at"]
        hist = [(h["from_status"], h["to_status"]) for h in trials.history(c, tid)]
        assert hist == [(None, "proposed"), ("proposed", "awaiting_approval"), ("awaiting_approval", "approved"),
                        ("approved", "running"), ("running", "completed")]
        acts = [r["action"] for r in c.execute("select action from audit_log where subject = %s order by seq", (str(tid),))]
        assert acts == ["trial.proposed", "trial.awaiting_approval", "trial.approved", "trial.running", "trial.completed"]
        for sql in ("update trial set status = 'running' where id = %s", "update trial set actual = '{}' where id = %s"):
            with pytest.raises(psycopg.errors.RaiseException), c.transaction():
                c.execute(sql, (tid,))
        # too little data is inconclusive, never a success or failure
        t2 = trials.create(c, actor=O["editor"], name="Thin test", hypothesis="Another video like that works as well",
                           reason="repeat the check", changing="topic", success={"metric": "views", "op": ">=", "value": 10,
                                                                                  "basis": "tiny bar on purpose"},
                           failure={"metric": "views", "op": "<", "value": 1, "basis": "nothing at all"},
                           min_observations=5, observation_days=7, start_condition="published", end_condition="a week",
                           predicted_outcome="success", prediction_basis="first one worked", opportunity_id=oid)
        for f in (trials.submit, ):
            f(c, t2, actor=O["editor"])
        trials.approve(c, t2, actor=O["owner"])
        trials.start(c, t2, actor=O["editor"])
        out2 = trials.complete(c, t2, actor=O["editor"], metric_value_ids=[metric(O, 500, day=1, video="thin")],
                               interpretation="Only one day of one figure so far")
        assert out2["outcome"] == "inconclusive" and len(out2["observed"]["inconclusive_because"]) == 2
        t3 = trials.create(c, actor=O["editor"], name="Early read", hypothesis="The video does well in its first days",
                           reason="quick read", changing="nothing", success={"metric": "views", "op": ">=", "value": 10,
                                                                               "basis": "tiny bar on purpose"},
                           failure={"metric": "views", "op": "<", "value": 1, "basis": "nothing at all"},
                           min_observations=1, observation_days=1, start_condition="published", end_condition="a day",
                           predicted_outcome="success", prediction_basis="first one worked", opportunity_id=oid)
        trials.submit(c, t3, actor=O["editor"])
        trials.approve(c, t3, actor=O["owner"])
        trials.start(c, t3, actor=O["editor"])
        out3 = trials.complete(c, t3, actor=O["editor"], interpretation="Figures are still inside YouTube's window",
                               metric_value_ids=[metric(O, 500, day=3, provisional=True), metric(O, 500, day=2, provisional=True)])
        assert out3["outcome"] == "inconclusive" and "provisional" in out3["observed"]["inconclusive_because"][0]


# -- Test 8: an experiment changes rule confidence ------------------------------------------------------------------

def test_08_finished_experiments_move_rule_confidence_traceably(O):
    c = O["c"]
    key = "launch_default:evidence"
    with T(O):
        oid = opp(O)
        assert trials.rule_confidence(c, key)["label"] == "insufficient evidence"
        ids = [_run_trial(O, oid, outcome_views=v, rule_key=key, actor=O["editor"]) for v in (5000, 4000)]
        assert trials.rule_confidence(c, key)["label"] == "insufficient evidence"      # two cases are too few for any label
        mid = _run_trial(O, oid, outcome_views=500, rule_key=key, actor=O["editor"])     # between the criteria: inconclusive
        ev_mid = c.execute("select * from rule_confidence_event where source_id = %s", (mid,)).fetchone()
        assert ev_mid["effect"] == "no_change" and ev_mid["after"]["n"] == 2
        ids.append(_run_trial(O, oid, outcome_views=6000, rule_key=key, actor=O["editor"]))
        conf = trials.rule_confidence(c, key)
        assert conf["supports"] == 3 and conf["contradicts"] == 0 and conf["label"] in ("medium", "high")
        evs = c.execute("select * from rule_confidence_event where rule_key = %s and effect <> 'no_change' order by created_at",
                        (key,)).fetchall()
        assert [str(e["source_id"]) for e in evs] == [str(i) for i in ids] and all(e["effect"] == "supports" for e in evs)
        assert evs[0]["before"]["label"] == "insufficient evidence" and evs[2]["after"]["n"] == 3
        bad = _run_trial(O, oid, outcome_views=10, rule_key=key, actor=O["editor"])                # predicted success, failed
        last = c.execute("select * from rule_confidence_event where source_id = %s", (bad,)).fetchone()
        assert last["effect"] == "contradicts" and last["after"]["contradicts"] == 1 and "predicted success" in last["reason"]
        assert trials.rule_confidence(c, key)["rate"] == 0.75
        assert c.execute("select count(*) as n from audit_log where action = 'rule.confidence' and subject = %s",
                         (key,)).fetchone()["n"] == 5


# -- Test 9: lessons -------------------------------------------------------------------------------------------------

def test_09_a_lesson_from_experiments_is_reviewed_approved_adopted_and_used(O):
    c = O["c"]
    with T(O):
        oid = opp(O)
        t1 = _run_trial(O, oid, outcome_views=5000, actor=O["editor"])
        with pytest.raises(OpportunityError, match="at most tentative"):
            lessons.propose(c, actor=O["editor"], statement="Lighthouse topics work on this channel", factor="topic",
                            kind="confirmed", scope="this_channel", trial_ids=[t1])
        with pytest.raises(OpportunityError, match="workspace-wide"):
            lessons.propose(c, actor=O["editor"], statement="Lighthouse topics work everywhere", factor="topic",
                            kind="tentative", scope="workspace", trial_ids=[t1])
        t2 = _run_trial(O, oid, outcome_views=4000, actor=O["editor"])
        lid = lessons.propose(c, actor=O["editor"], statement="Lighthouse topics find an audience on this channel",
                              factor="topic", kind="confirmed", scope="this_channel", trial_ids=[t1, t2], detail=told())
        x = lessons.get(c, lid)
        assert x["confidence"] == "medium" and x["channel_id"] == O["ch"] and len(x["evidence"]) == 2
        assert x["evidence"][0]["observed"]["metric_value_ids"]                      # its evidence keeps its provenance
        lessons.submit(c, lid, actor=O["editor"])
        with pytest.raises(OpportunityError, match="reviewed"):
            lessons.decide(c, lid, "approved", actor=O["owner"])
        lessons.review(c, lid, actor=O["editor"], note="checked both trials' cited figures; both final, same channel")
        with pytest.raises(policy.PolicyDenied, match="owner"):
            lessons.decide(c, lid, "approved", actor=O["editor"])
    with T(O):
        lessons.decide(c, lid, "approved", actor=O["owner"], note="two agreeing trials")
        lessons.adopt(c, lid, actor=O["owner"])
        assert lessons.get(c, lid)["status"] == "adopted"
        new = opp(O, name="Harbour engineering explainers")
        ev = intel.evaluate(c, new, actor=O["editor"])
        ai = {x["component"]: x for x in ev["components"]}["audience_interest"]
        assert ai["lessons"] and ai["lessons"][0]["lesson"] == str(lid) and ai["assessment"] == "supported"
        assert c.execute("select count(*) as n from lesson_use where lesson_id = %s and used_in like 'opportunity_evaluation:%%'",
                         (lid,)).fetchone()["n"] == 1
        # a later trial built on the lesson that fails flags it; nothing is retired automatically
        t3 = _run_trial(O, new, outcome_views=10, informed_by=[lid], actor=O["editor"])
        assert lessons.lesson_record(c, lid) == (0, 1)
        assert [h["kind"] for h in lessons.history(c, lid)][-1] == "contradicted"
        assert lessons.get(c, lid)["status"] == "adopted"
        sug = intel.suggest(c)
        assert len(sug) == 1 and intel.get(c, sug[0])["status"] == "hypothesis" and intel.get(c, sug[0])["origin"]["rules"] == "suggest@1"
        rev = lessons.revise(c, lid, actor=O["owner"], statement="Lighthouse topics found an audience twice, then failed once",
                             kind="context_observation", scope="this_channel", trial_ids=[t1, t2, t3],
                             note="third trial failed")
        assert lessons.get(c, lid)["status"] == "retired" and lessons.get(c, rev)["supersedes"] == lid


# -- Test 10: comparer accuracy -----------------------------------------------------------------------------------

def test_10_comparer_accuracy_counts_right_wrong_and_inconclusive_correctly(O):
    c = O["c"]
    p = O["owner"][1]
    with T(O):
        ideas = [I.create(c, actor=O["owner"], working_title=f"Idea {k}", channel_id=O["ch"]) for k in range(8)]
        final = [str(metric(O, 100 + k, day=20 + k, video=f"cmp{k}")) for k in range(3)]
        prov = [str(metric(O, 5, day=0, video="fresh", provisional=True))]
        plan = [((0, 1), "a", "agrees", "high"), ((2, 3), "a", "disagrees", "high"), ((4, 5), "b", "agrees", "low"),
                ((6, 7), "a", "inconclusive", "medium"), ((0, 2), "tie", "agrees", None)]
        cids = []
        for (i, j), out, verdict, conf in plan:
            cid = P4.record(c, ideas[i], ideas[j], out, "a person's call from the evidence", person=p, confidence=conf)
            cids.append(cid)
            comparer.record_outcome(c, cid, verdict, actor=O["owner"],
                                    basis={"metric_value_ids": final if verdict != "inconclusive" else [],
                                           "why": "final first-party views after 28 days"})
        sug = P4.suggest(c, ideas[0], ideas[1])            # the assistant's rule-based pick on a resolved pair
        with pytest.raises(OpportunityError, match="provisional"):
            comparer.record_outcome(c, cids[0], "agrees", actor=O["owner"], basis={"metric_value_ids": prov, "why": "too early to say"})
        with pytest.raises(OpportunityError, match="cite"):
            comparer.record_outcome(c, cids[0], "agrees", actor=O["owner"], basis={"why": "I just know it won"})
        r = comparer.report(c, actor=O["owner"])
        rows = {x["comparison"]: x for x in r["rows"]}
        assert rows[str(cids[0])]["correct"] is True and rows[str(cids[1])]["correct"] is False
        assert rows[str(cids[2])]["correct"] is True and rows[str(cids[3])]["correct"] is None and rows[str(cids[3])]["inconclusive"]
        assert rows[str(cids[3])]["note"] == "real results were inconclusive"
        assert rows[str(cids[4])]["correct"] is None and "tie" in rows[str(cids[4])]["note"]
        pers = r["by_judge"]["person"]
        assert (pers["scored"], pers["correct"], pers["wrong"], pers["inconclusive"]) == (3, 2, 1, 1)
        assert pers["verdict"] == "insufficient evidence" and pers["accuracy"] == pytest.approx(0.667, abs=0.001)
        assert r["by_confidence"]["high"]["scored"] == 2 and r["by_confidence"]["not recorded"]["comparisons"] >= 1
        assert rows[sug["suggestion_id"]]["judge"] == "assistant"
        assert all(x["action"] == "keep" for x in r["recommendations"])               # too few to change any weight
        with pytest.raises(OpportunityError, match="did not recommend"):
            comparer.change_weight(c, "evidence_strength", 0.5, calibration_id=r["id"], reason="I think it is weak", actor=O["owner"])
        assert "correlation" in r["note"] and len(r["incorrect"]) == 1


def test_10b_a_calibration_with_enough_evidence_can_change_a_weight_on_record(O):
    c = O["c"]
    p = O["owner"][1]
    with T(O):
        a = I.create(c, actor=O["owner"], working_title="Well sourced", channel_id=O["ch"])
        b = I.create(c, actor=O["owner"], working_title="Thin", channel_id=O["ch"])
        I.add_evidence(c, a, actor=O["owner"], type="research_finding", statement="Archive record of the lens order",
                       source="archive", source_ref="https://example.test/a", verification="verified")
        fin = [str(metric(O, 10, day=30, video="w"))]
        for _ in range(12):           # the assistant keeps preferring the better-sourced idea; results keep disagreeing
            s = P4.suggest(c, a, b)
            cid = P4.adopt(c, s["suggestion_id"], person=p)
            comparer.record_outcome(c, cid, "disagrees", actor=O["owner"], basis={"metric_value_ids": fin, "why": "thin idea won"})
        r = comparer.report(c, actor=O["owner"])
        rec = {x["factor"]: x for x in r["recommendations"]}["evidence_strength"]
        assert rec["action"] == "lower" and r["by_judge"]["assistant"]["verdict"] != "insufficient evidence"
        with pytest.raises(policy.PolicyDenied):
            comparer.change_weight(c, "evidence_strength", rec["weight"], calibration_id=r["id"], reason="evidence says lower",
                                   actor=O["editor"])
    with T(O):
        comparer.change_weight(c, "evidence_strength", rec["weight"], calibration_id=r["id"],
                               reason="wrong 12 of 12 times on final figures", actor=O["owner"])
        assert comparer.weights(c)["evidence_strength"] == 0.5
        s = P4.suggest(c, a, b)
        assert "weights:" in c.execute("select judge_ref from comparison where id = %s", (s["suggestion_id"],)).fetchone()["judge_ref"]
        x = I.create(c, actor=O["owner"], working_title="Sourced but needs show footage", channel_id=O["ch"], needs_show_footage=True)
        y = I.create(c, actor=O["owner"], working_title="Unsourced, rights-clean", channel_id=O["ch"], needs_show_footage=False)
        I.add_evidence(c, x, actor=O["owner"], type="research_finding", statement="Archive record of the build",
                       source="archive", source_ref="https://example.test/x", verification="verified")
        assert P4.suggest(c, x, y)["outcome"] == "b"          # evidence (now 0.5) no longer outweighs rights (1.0)
        assert c.execute("select count(*) as n from audit_log where action = 'comparer.weight_changed'").fetchone()["n"] == 1


# -- Test 11: insufficient evidence --------------------------------------------------------------------------------

def test_11_small_or_incomplete_data_is_reported_as_insufficient(O):
    c = O["c"]
    with T(O):
        oid = opp(O, pipelines=[])
        intel.add_evidence(c, oid, actor=O["editor"], type="public_info", component="audience_interest",
                           statement="One forum post asked about lighthouse lenses", source="forum",
                           source_ref="https://example.test/p", observed_at=NOW, verification="verified")
        ev = intel.evaluate(c, oid, actor=O["editor"])
        assert ev["summary"]["verdict"] == "insufficient evidence"
        assert len(ev["summary"]["unknown"]) >= 9 and "at least 2 from 2" in ev["summary"]["why"]
        assert all(x["missing"] for x in ev["components"] if x["component"] != "audience_interest")
        r = rules.evaluate(c, "opportunity", oid, actor=O["editor"])
        assert r["recommendation"] == "insufficient_evidence"
        assert comparer.report(c, actor=O["editor"], save=False)["by_judge"]["person"]["verdict"] == "insufficient evidence"
        assert trials.rule_confidence(c, "nothing:yet")["label"] == "insufficient evidence"
        rk = intel.ranking(c, O["editor"])
        assert rk["order"] == [] and "no order" in rk["note"]


# -- Test 12: permissions ------------------------------------------------------------------------------------------

def test_12_other_workspaces_and_unreached_channels_are_refused(O):
    c = O["c"]
    with T(O):
        mine = opp(O, actor=O["owner"])
        theirs = opp(O, actor=O["owner"], name="Channel two idea", channel_id=O["ch2"])
        strong(O, mine)
    with T(O):
        with pytest.raises(policy.PolicyDenied, match="no access to that channel"):
            opp(O, name="Sneaky", channel_id=O["ch2"])                         # the editor cannot reach channel 2
    with T(O):
        with pytest.raises(OpportunityError, match="no such"):
            intel.get(c, theirs, O["editor"])
        with pytest.raises(OpportunityError):
            intel.evaluate(c, theirs, actor=O["editor"])
        names = {o["name"] for o in intel.listing(c, O["editor"])}
        assert "Channel two idea" not in names and "Lighthouse history explainers" in names
        m2 = metric(O, 999, channel=O["ch2"], video="c2")
        with pytest.raises(OpportunityError, match="cannot reach"):
            intel.add_evidence(c, mine, actor=O["editor"], type="first_party_analytics", statement="Channel two did 999 views",
                               source="YouTube Analytics", source_ref="mv", observed_at=NOW, verification="verified",
                               provenance={"metric_value_ids": [str(m2)]})
    with db.tenant(c, O["other"]["ws"]):
        for t in ("opportunity", "opportunity_evidence", "trial", "lesson_card", "channel_proposal", "rule_set",
                  "revenue_figure", "opportunity_evaluation"):
            assert c.execute(f"select count(*) as n from {t}").fetchone()["n"] == 0, t
        with pytest.raises(OpportunityError):
            intel.get(c, mine)


def test_12b_pages_and_api_respect_sign_in_and_channel_access(O, dsn):
    import httpx as _h
    from fastapi.testclient import TestClient
    from creatoros import api
    from tests.test_signin import CLIENT, ISSUER, SECRET, FakeIdP, sign_in
    with T(O):
        mine = opp(O, actor=O["owner"])
        strong(O, mine, actor=O["owner"])
        intel.evaluate(O["c"], mine, actor=O["owner"])
        hidden = opp(O, actor=O["owner"], name="Channel two idea", channel_id=O["ch2"])
        email = O["c"].execute("select email from user_account where id = %s", (O["editor"][1],)).fetchone()["email"]
    idp = FakeIdP()
    idp.email = email
    prov = auth.Provider(ISSUER, CLIENT, "x", "http://testserver/auth/callback", http=_h.Client(transport=_h.MockTransport(idp.handler)))
    app = api.create_app(dsn, store=None, provider=prov, session_secret=SECRET, cookie_secure=False)
    H = {"X-Requested-With": "CreatorOS"}
    with TestClient(app, follow_redirects=False) as cl:
        assert cl.get("/opportunities").status_code in (302, 401, 303)
        sign_in(cl, idp)
        for path in ("/opportunities", f"/opportunities/{mine}", "/proposals", "/rules", "/experiments", "/lessons", "/comparer",
                     f"/opportunities/compare?a={mine}&b={mine}"):
            r = cl.get(path)
            assert r.status_code == 200, (path, r.status_code)
        page = cl.get(f"/opportunities/{mine}").text
        import os
        if os.environ.get("PHASE8_PAGES"):              # evidence: the pages as served
            for name, path in (("dashboard", "/opportunities"), ("opportunity", f"/opportunities/{mine}")):
                open(f"{os.environ['PHASE8_PAGES']}/{name}.html", "w").write(cl.get(path).text)
        assert "no overall score" in page and "observed" in page and "Evidence" in page
        assert cl.get(f"/opportunities/{hidden}").status_code == 404
        assert "Channel two idea" not in cl.get("/opportunities").text
        assert cl.post("/api/v1/opportunity/opportunity.create", json={}).status_code == 403          # no same-site header
        r = cl.post("/api/v1/opportunity/revenue.record", headers=H, json={
            "subject_type": "channel", "amount_usd": "10", "period_start": str(TODAY), "period_end": str(TODAY),
            "scope": "ad revenue", "classification": "actual", "source": "", "evidence_date": str(TODAY)})
        assert r.status_code == 422 and "source" in r.json()["detail"]
        r = cl.post("/api/v1/opportunity/rules.set", headers=H, json={"name": "mine", "rules": []})
        assert r.status_code == 403
        r = cl.post("/api/v1/opportunity/opportunity.evaluate", headers=H, json={"opportunity_id": str(hidden)})
        assert r.status_code == 422


# -- Tests 13 and 14: no spending, no publishing ----------------------------------------------------------------------

def test_13_and_14_phase8_cannot_spend_or_publish(O):
    c = O["c"]
    with T(O):
        before = {t: c.execute(f"select count(*) as n from {t}").fetchone()["n"] for t in
                  ("task", "cost_entry", "burst_request", "upload_job", "publish_package", "publication", "quota_call", "worker")}
        oid = opp(O, actor=O["owner"])
        strong(O, oid, actor=O["owner"])
        intel.evaluate(c, oid, actor=O["owner"])
        tid = _run_trial(O, oid, outcome_views=5000)
        r = rules.evaluate(c, "opportunity", oid, actor=O["owner"])
        rules.decide(c, r["id"], "accepted", actor=O["owner"], note="planning only")
        intel.suggest(c)
        comparer.report(c, actor=O["owner"])
        after = {t: c.execute(f"select count(*) as n from {t}").fetchone()["n"] for t in before}
        assert after == before, (before, after)
        assert finance.headroom(c, "USD") <= 0 or c.execute("select coalesce(sum(amount_micros), 0) as s from cost_entry")\
            .fetchone()["s"] == 0
        assert c.execute("select publishing_locked() as l").fetchone()["l"] is True
        # a trial marks an observation period; it has no path to a live video
        assert trials.get(c, tid)["publication_ids"] == []
        for action in ("spend.commit", "publish.execute", "youtube.connect.publish"):
            d = policy.decide(c, action=action, actor_kind="step", actor_ref="opportunity",
                              context={"amount_micros": 1, "currency": "USD"} if action == "spend.commit" else {})
            assert d.outcome != "allow", action
        import inspect
        from creatoros import opportunity
        import pkgutil
        for m in pkgutil.iter_modules(opportunity.__path__):
            src = inspect.getsource(__import__(f"creatoros.opportunity.{m.name}", fromlist=["x"]))
            for word in ("broker.enqueue", "publishing.jobs", "httpx", "urllib.request", "create_channel", "burst.start"):
                assert word not in src, (m.name, word)


def test_07b_a_trial_can_use_a_phase4_ab_record_instead_of_duplicating_it(O):
    from creatoros.planning import experiments, packaging as PK
    c, a = O["c"], O["owner"]
    with T(O):
        i = I.create(c, actor=a, working_title="Keeper title test", channel_id=O["ch"])
        t1 = PK.add_title(c, i, "Why the Keeper Lied About the Lamp", actor=a)
        t3 = PK.add_title(c, i, "Nobody Climbed These Stairs for Forty Years", actor=a)
        e = experiments.create(c, i, objective="Does a mystery title beat a fact title?", tests="title",
                               a={"title": t1}, b={"title": t3}, actor=a)
        tid = trials.create(c, actor=a, name="Mystery title", hypothesis="The mystery title wins YouTube's test here",
                            reason="titles are our cheapest lever", changing="title only", held_constant=["thumbnail", "video"],
                            success={"metric": "ab_winner", "op": "==", "value": "a", "basis": "YouTube's own verdict"},
                            failure={"metric": "ab_winner", "op": "==", "value": "b", "basis": "YouTube's own verdict"},
                            min_observations=1, observation_days=7, start_condition="test starts in YouTube Studio (by a person)",
                            end_condition="YouTube reports a result", predicted_outcome="success",
                            prediction_basis="mystery titles won before", ab_experiment_id=e, idea_id=i, channel_id=O["ch"],
                            packaging={"a": str(t1), "b": str(t3)})
        trials.submit(c, tid, actor=a)
        trials.approve(c, tid, actor=a)
        trials.start(c, tid, actor=a)
        r = experiments.record_result(c, e, source="youtube_test_and_compare", outcome="a",
                                      metrics={"youtube_verdict": "a", "watch_time_share": [0.56, 0.44]},
                                      evidence_ref="studio screenshot 2026-12-30", limitations="One video, two weeks.", person=a[1])
        out = trials.complete(c, tid, actor=a, ab_result_id=r, interpretation="YouTube picked the mystery title on one video")
        assert out["outcome"] == "success" and out["observed"]["ab_result"] == str(r)
        assert c.execute("select count(*) as n from experiment").fetchone()["n"] == 1            # linked, not copied
