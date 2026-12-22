"""Autonomous footage sourcing and recovery: acceptance tests (brief of 22 Dec 2026). Sources are stand-ins; the engine,
database, renderer and checks are the real ones."""
import json
import re
import subprocess
import uuid

import httpx
import pytest
from psycopg.types.json import Jsonb

from creatoros import audit, db, finance, policy, storage
from creatoros.acquisition import choose, health, need, rights, runs, sources, visuals
from creatoros.production import engine, local, pipeline, registry
from tests.fake_sources import World, clip, still

registry.load_all()
SMALL = {"fps": 12, "width": 320, "height": 180}
SCRIPT = """TITLE: Night watch
C[title_card]: NIGHT WATCH
N[find="city street" scene="night rain"]: The street was empty when the call came in.
N[find="police car"]: Two cars answered it within a minute.
N: Nobody ever asked who had made that call, because everyone thought they knew.
"""


@pytest.fixture(scope="session")
def media(tmp_path_factory):
    d = tmp_path_factory.mktemp("media")
    return {"a": clip(d / "a.mp4"), "b": clip(d / "b.mp4", seed=50), "c": clip(d / "c.mp4", seed=90), "short": clip(d / "s.mp4", seconds=1.5), "still": still(d / "s.jpg"),
            "path": d}


@pytest.fixture()
def world(monkeypatch):
    w = World()
    monkeypatch.setattr(sources, "_transport", lambda: httpx.MockTransport(w.handler))
    monkeypatch.setattr(sources, "SPACING", 0)
    return w


@pytest.fixture()
def env(conn, two_workspaces, tmp_path):
    a = two_workspaces[0]
    store = storage.LocalStore(tmp_path / "files", b"s" * 32)
    return {"ws": a["ws"], "store": store, "wid": local.local_worker(conn, a["ws"]), "owner": a["owner"], "ch": a["channels"][0], "other": two_workspaces[1]}


def q(conn, env, sql, *args):
    with db.tenant(conn, env["ws"]):
        return conn.execute(sql, args).fetchall()


def begin(conn, env, script=SCRIPT, title="Night watch", **kw):
    with db.tenant(conn, env["ws"]):
        return runs.start(conn, title=title, script=script, person=env["owner"], channel_id=env["ch"], params=SMALL, **kw)


def play(conn, env, rid=None, limit=60):
    """The two background loops, by hand: sourcing ticks, and the production loop with its worker."""
    for _ in range(limit):
        n = runs.tick(conn, env["store"], env["ws"])
        live = [r["id"] for r in q(conn, env, "select id from production where status = 'running'")]
        for pid in live:
            local.run(conn, env["store"], env["ws"], pid, env["wid"], max_seconds=300)
        if not n and not live:
            break
    return run(conn, env, rid) if rid else None


def run(conn, env, rid):
    return q(conn, env, "select * from acquisition_run where id = %s", rid)[0]


def beats(conn, env, rid):
    with db.tenant(conn, env["ws"]):
        return {r["beat_id"]: r for r in runs._latest(conn, rid)}


def city(world, media):
    world.add("commons", "street1", media["a"], title="City street at night in the rain", lic="cc0")
    world.add("commons", "police1", media["b"], title="Police car passing", text="A police car on patrol")


# -- 6, 14, 15, 17: a script in, a checked video out ---------------------------------------------------------------------------------

def test_06_14_a_script_becomes_a_finished_video_with_nobody_helping(conn, env, world, media):
    city(world, media)
    rid = begin(conn, env)
    r = play(conn, env, rid)
    assert r["status"] == "done", r["reason"]
    b = beats(conn, env, rid)
    assert {k: v["status"] for k, v in b.items()} == {"b02": "ready", "b03": "ready", "b04": "alternative_generated"}
    assert b["b04"]["alternative"]["treatment"] == "kinetic_text"
    p = q(conn, env, "select * from production where id = %s", r["production_id"])[0]
    assert p["status"] == "done" and p["readiness"] == "engineering_complete"        # only the placeholder voice is outstanding
    fails = {x["check_id"] for x in q(conn, env, "select check_id from check_result where production_id = %s and result = 'fail'", p["id"])}
    assert fails == {"placeholder_content"}
    # every status the requirement passed through, in order, is on record
    seen = [x["to_status"] for x in q(conn, env, "select to_status from requirement_event where requirement_id = %s order by created_at", b["b02"]["id"])]
    assert seen == ["not_started", "searching", "candidate_found", "rights_verification", "approved", "acquiring", "acquired", "validating", "ready"]
    # nobody typed a link: the script holds none, and every address asked for came from a source's own answer
    assert "http" not in SCRIPT
    # 15: no money moved and only free, approved hosts were asked
    assert {x["amount_micros"] for x in q(conn, env, "select amount_micros from cost_entry")} == {0}
    assert {httpx.URL(u).host for u in world.asked} <= sources.HOSTS
    # 17: the whole path is in the tamper-evident log
    acts = [x["action"] for x in q(conn, env, "select action from audit_log order by seq")]
    for a in ("sourcing.started", "footage.searching", "footage.candidate_found", "footage.rights_verification", "footage.approved", "footage.acquiring", "footage.ready",
              "footage.alternative_generated", "asset.registered", "sourcing.producing", "sourcing.done"):
        assert a in acts, a
    with db.tenant(conn, env["ws"]):
        assert audit.verify(conn)[0] is True
        fig = health.figures(conn)
    assert fig["footage_found_pct"] == 67 and fig["fetch_ok"] == 2 and fig["bytes"] > 0


def test_16_sourcing_cannot_publish(conn, env, world, media):
    city(world, media)
    rid = begin(conn, env)
    play(conn, env, rid)
    assert q(conn, env, "select count(*) as n from upload_job")[0]["n"] == 0
    with db.tenant(conn, env["ws"]):
        for act in ("publish.job.create", "publish.unlock", "publish.package.approve", "video.approve", "rights.exception"):
            d = policy.decide(conn, action=act, actor_kind="step", actor_ref="acquisition", context={"channel_id": env["ch"], "acquisition_run_id": rid, "subject_id": str(uuid.uuid4())})
            assert d.outcome == "deny", act
    code = "".join((registry.__file__ and open(f).read()) for f in (runs.__file__, health.__file__, sources.__file__))
    assert not re.search(r"publishing|youtube_grant|googleapis", code)


# -- 7: rights --------------------------------------------------------------------------------------------------------------------------

GOOD = {"title": "T", "owner": "A. Maker", "licence_name": "CC BY 4.0", "licence_url": "https://creativecommons.org/licenses/by/4.0/", "source_url": "https://commons.wikimedia.org/wiki/File:T", "restrictions": ""}


@pytest.mark.parametrize("change, ok, says", [
    ({}, True, "commercial use"),
    ({"licence_name": "CC0", "licence_url": "http://creativecommons.org/publicdomain/zero/1.0/deed.en"}, True, "CC0"),
    ({"licence_name": "Public domain", "licence_url": "https://creativecommons.org/publicdomain/mark/1.0/"}, True, "Public Domain"),
    ({"licence_name": "CC BY-NC 2.0", "licence_url": "https://creativecommons.org/licenses/by-nc/2.0/"}, False, "non-commercial"),
    ({"licence_name": "CC BY-ND 4.0", "licence_url": "https://creativecommons.org/licenses/by-nd/4.0/"}, False, "no-derivatives"),
    ({"licence_name": "CC BY-SA 4.0", "licence_url": "https://creativecommons.org/licenses/by-sa/4.0/"}, False, "share-alike"),
    ({"licence_name": "CC BY-SA 4.0"}, False, "disagree"),
    ({"licence_url": ""}, False, "no licence address"),
    ({"licence_name": "Public domain", "licence_url": ""}, False, "no licence address"),
    ({"licence_name": "Standard licence", "licence_url": "https://www.youtube.com/t/terms"}, False, "not on the accepted list"),
    ({"licence_url": "https://creativecommons.org.evil.example/licenses/by/4.0/"}, False, "not on the accepted list"),
    ({"owner": ""}, False, "nobody to credit"),
    ({"restrictions": "personality"}, False, "other restrictions"),
    ({"source_url": ""}, False, "where the file came from"),
])
def test_07_rights_verdicts(change, ok, says):
    v = rights.judge({**GOOD, **change})
    assert v["allowed"] is ok and says in v["why"], v
    if ok and v["basis"] == "cc_by":
        assert "A. Maker" in v["attribution"] and v["attribution_required"]


def test_07_only_authorised_files_enter_a_production(conn, env, world, media):
    world.add("commons", "nc", media["a"], title="City street", lic="by-nc")
    world.add("commons", "sa", media["b"], title="City street scene", lic="by-sa")
    world.add("commons", "none", media["c"], title="City street view", lic_url="", lic_name="Some licence")
    rid = begin(conn, env, 'N[find="city street"]: The street was empty.\n')
    r = play(conn, env, rid)
    assert beats(conn, env, rid)["b01"]["status"] == "alternative_generated" and r["status"] == "done"
    assert world.requests("upload.wikimedia.org") == []                         # refused files are never even fetched
    assert q(conn, env, "select count(*) as n from asset where source = 'open_licence'")[0]["n"] == 0
    c = q(conn, env, "select reason from footage_candidate where source <> 'library'")
    assert len(c) == 3 and all(x["reason"].startswith("rights: ") for x in c)


def test_07_an_accepted_file_carries_its_full_rights_record(conn, env, world, media):
    world.add("commons", "p", media["b"], title="Police car passing")
    rid = begin(conn, env, 'N[find="police car"]: Two cars answered.\n')
    r = play(conn, env, rid)
    e = q(conn, env, "select * from asset_rights_record")[0]
    assert e["licence_type"] == "CC BY 4.0" and e["commercial_use"] and e["modification"] and e["attribution_required"] and e["source_owner"] == "A. Maker"
    assert e["original_source"].startswith("https://commons.wikimedia.org/wiki/File:") and e["evidence"]["licence_url"] and e["rule"] == rights.RULE
    a = q(conn, env, "select * from asset where id = %s", e["asset_id"])[0]
    assert (a["rights_basis"], a["verification"], a["verified_by"]) == ("cc_by", "verified", rights.BY_POLICY)
    assert r["report"]["credits"] == [a["attribution"]]
    from creatoros.review import rights as review_rights
    with db.tenant(conn, env["ws"]):
        comp = review_rights.compliance(conn, env["store"], env["ws"], r["production_id"])
        assert comp["blocking"] == [] and comp["obligations"][0]["credit"] == a["attribution"]
        with pytest.raises(Exception, match="permission denied"):
            conn.execute("update asset_rights_record set commercial_use = false")


# -- 8, 9: alternatives --------------------------------------------------------------------------------------------------------------------

def test_08_when_the_best_file_is_gone_another_is_used(conn, env, world, media):
    first = world.add("commons", "one", media["a"], title="City street at night", lic="cc0")
    world.add("commons", "two", media["b"], title="City street by day")
    world.fail[first] = 404
    rid = begin(conn, env, 'N[find="city street" scene="night"]: The street was empty.\n')
    assert play(conn, env, rid)["status"] == "done"
    b = beats(conn, env, rid)["b01"]
    assert b["status"] == "ready"
    assert q(conn, env, "select title from asset where id = %s", b["asset_id"])[0]["title"] == "City street by day"
    assert len(world.requests(first)) == 1                                       # a deleted file is asked for once
    hist = [x["to_status"] for x in q(conn, env, "select to_status from requirement_event where requirement_id = %s order by created_at", b["id"])]
    assert "unavailable" in hist and hist[-1] == "ready"


def test_08_a_paused_source_is_left_alone_and_the_other_one_serves(conn, env, world, media):
    world.fail["commons.wikimedia.org"] = 403
    world.add("openverse", "ov1", media["still"], title="City street", kind="image", w=1600, h=900, text="city street")
    world.add("openverse", "ov2", media["still"], title="Police car", kind="image", w=1600, h=900, text="police car")
    rid = begin(conn, env)
    assert play(conn, env, rid)["status"] == "done"
    assert {k: v["status"] for k, v in beats(conn, env, rid).items()} == {"b02": "ready", "b03": "ready", "b04": "alternative_generated"}
    assert len(world.requests("commons.wikimedia.org")) == 1                     # refused once, then left alone
    s = q(conn, env, "select * from source_state where source = 'wikimedia_commons'")[0]
    assert s["state"] == "cooldown" and s["until"] is not None
    with db.tenant(conn, env["ws"]):
        assert not runs.source_ready(conn, "wikimedia_commons") and runs.source_ready(conn, "openverse")
        runs._record(conn, "wikimedia_commons", "search", "x", "access_refused", "HTTP 403")
        assert conn.execute("select state from source_state where source = 'wikimedia_commons'").fetchone()["state"] == "tripped"


def test_09_with_no_footage_at_all_original_visuals_are_made(conn, env, world):
    script = """N[find="city street"]: The street was empty.
N: The lens was proposed in 1822, and first lit in 1823.
N[data="Before:12,After:30" title="Ships saved" find="ship"]: Far more ships came home.
N: The lighthouse keeper never left his post.
"""
    rid = begin(conn, env, script)
    r = play(conn, env, rid)
    assert r["status"] == "done", r["reason"]
    got = {k: v["alternative"]["treatment"] for k, v in beats(conn, env, rid).items()}
    assert got == {"b01": "kinetic_text", "b02": "timeline_graphic", "b03": "chart", "b04": "generated_image"}
    p = q(conn, env, "select readiness from production where id = %s", r["production_id"])[0]
    assert p["readiness"] == "engineering_complete"
    # each choice kept the options it turned down and why
    d = q(conn, env, "select detail from requirement_event where to_status = 'alternative_generated' order by created_at")[0]["detail"]
    assert [o["treatment"] for o in d["options"]][:2] == ["chart", "timeline_graphic"] and not d["options"][0]["fits"]


def test_09_a_mostly_typography_video_says_so(conn, env, world):
    rid = begin(conn, env, "N: Nobody ever asked.\nN: Nobody ever answered.\nN: And that was the end of it.\n")
    assert "not a strong video" in play(conn, env, rid)["report"]["notes"][0]


def test_09_show_dialogue_is_never_invented(conn, env, world):
    rid = begin(conn, env, "N: He said it plainly.\nB[bite from=ep7 at=3.0-5.5]: I know what you did.\n")
    r = play(conn, env, rid)
    assert r["status"] == "blocked" and "cannot be recreated" in r["reason"] and r["production_id"] is None
    rid = begin(conn, env, "N: He said it plainly.\nB[bite from=ep7 at=3.0-5.5 optional=1]: I know what you did.\nN: Then he left.\n", title="optional")
    r = play(conn, env, rid)
    assert r["status"] == "done" and "# skipped" in r["script"] and "id=\"b03\"" in r["script"]


def test_a_name_in_a_line_is_not_searched_for(conn, env, world):
    """A stranger called Quinn would be a false picture of a character called Quinn."""
    world.add("commons", "q", b"x", title="Quinn on a boat")
    rid = begin(conn, env, "N: That night Quinn found the boat.\n")
    play(conn, env, rid)
    assert world.asked == [] and beats(conn, env, rid)["b01"]["spec"]["names"] == ["Quinn"]


# -- 11, 13: once only ----------------------------------------------------------------------------------------------------------------------

def test_11_the_same_request_twice_is_one_job(conn, env, world, media):
    city(world, media)
    a, b = begin(conn, env), begin(conn, env)
    assert a == b
    play(conn, env, a)
    c = begin(conn, env)                                                         # and again after it finished
    assert c == a and runs.tick(conn, env["store"], env["ws"]) == 0
    assert len(q(conn, env, "select id from acquisition_run")) == 1 and len(q(conn, env, "select id from production")) == 1
    n = len(world.requests("upload.wikimedia.org"))
    d = begin(conn, env, title="Another video, same needs")                      # different video: the files are reused, not fetched again
    assert play(conn, env, d)["status"] == "done"
    assert len(world.requests("upload.wikimedia.org")) == n == 2
    assert len(q(conn, env, "select id from asset where source = 'open_licence'")) == 2


@pytest.mark.parametrize("where", ["download", "register"])
def test_13_a_restart_in_the_middle_loses_and_repeats_nothing(conn, env, world, media, monkeypatch, where):
    city(world, media)
    rid = begin(conn, env)
    real_d, real_r = sources.download, engine.register_asset
    hit = []

    def die_d(*a, **k):
        n = real_d(*a, **k)
        if not hit:
            hit.append(1)
            raise KeyboardInterrupt("power cut")
        return n

    def die_r(*a, **k):
        x = real_r(*a, **k)
        if not hit:
            hit.append(1)
            raise KeyboardInterrupt("power cut")
        return x
    monkeypatch.setattr(sources, "download", die_d if where == "download" else real_d)
    monkeypatch.setattr(engine, "register_asset", die_r if where == "register" else real_r)
    with pytest.raises(KeyboardInterrupt):
        for _ in range(5):
            runs.tick(conn, env["store"], env["ws"])
    assert q(conn, env, "select status from footage_requirement where beat_id = 'b02'")[0]["status"] == "acquiring"
    with db.connect(conn.info.dsn) as fresh:                                     # a new process
        assert play(fresh, env, rid)["status"] == "done"
    assert len(q(conn, env, "select id from asset where source = 'open_licence'")) == 2
    assert len(q(conn, env, "select id from footage_fetch where status = 'done'")) == 2 and len(q(conn, env, "select id from production")) == 1
    assert len(q(conn, env, "select id from asset_rights_record")) == 2


def test_two_tickers_do_not_work_at_once(conn, env, world, media):
    begin(conn, env)
    with db.connect(conn.info.dsn) as other:
        other.execute("select pg_advisory_lock(hashtextextended(%s, 7003))", (str(env["ws"]),))
        assert runs.tick(conn, env["store"], env["ws"]) == 0
    assert runs.tick(conn, env["store"], env["ws"]) > 0


# -- 12: replacing one segment -----------------------------------------------------------------------------------------------------------------

def _segments(conn, env, pid):
    return {r["item"]: r["status"] for r in q(conn, env, "select item, status from step_run where production_id = %s and node_id = 'render'", pid)}


def test_12_one_bad_picture_is_replaced_and_only_its_segments_render_again(conn, env, world, media):
    city(world, media)
    world.add("commons", "street2", media["c"], title="City street in the morning")
    rid = begin(conn, env)
    r = play(conn, env, rid)
    first, asset = r["production_id"], beats(conn, env, rid)["b02"]["asset_id"]
    # the owner later rejects that file's rights; the video that used it is made again without it
    with db.tenant(conn, env["ws"]):
        engine.verify_asset(conn, asset, by=str(env["owner"]), decision="rejected", note="turned out not to be the uploader's work")
        conn.execute("update production set readiness = 'blocked' where id = %s", (first,))
        conn.execute("insert into check_result (workspace_id, production_id, check_id, source, result, severity, location, evidence, repair, author_kind, author_ref) values"
                     " (app_workspace(), %s, 'rights_records', 'rights', 'fail', 'critical', '[]', %s, 'replace it', 'step', 'test')",
                     (first, Jsonb({"problems": [{"asset": str(asset), "basis": "cc0", "why": "rights rejected"}]})))
        conn.execute("update acquisition_run set status = 'producing' where id = %s", (rid,))
    r = play(conn, env, rid)
    assert r["status"] == "done", r["reason"]
    assert r["recoveries"] == 1 and r["production_id"] != first
    b = beats(conn, env, rid)
    assert b["b02"]["round"] == 2 and b["b02"]["asset_id"] != asset and b["b03"]["round"] == 1
    seg = _segments(conn, env, r["production_id"])
    made, kept = [k for k, v in seg.items() if v == "done"], [k for k, v in seg.items() if v == "reused"]
    plan = json.loads(engine._read(env["store"], env["ws"], q(conn, env, "select sha256 from artefact where production_id = %s and type = 'render_plan'", r["production_id"])[0]["sha256"]))
    mine = {s["id"] for s in plan["segments"] if s["beat"] == "b02"}
    assert set(made) == mine and len(kept) == len(plan["segments"]) - len(mine) > 0
    voices = [x["status"] for x in q(conn, env, "select status from step_run where production_id = %s and node_id = 'voice'", r["production_id"])]
    assert set(voices) == {"reused"}                                             # and no line was voiced again
    assert q(conn, env, "select parent_id from production where id = %s", r["production_id"])[0]["parent_id"] == first


def test_12_a_production_that_failed_over_its_footage_is_picked_up_by_itself(conn, env, world, media, tmp_path):
    """Nobody hands it over: a person's own production whose clip turns out to be damaged."""
    world.add("commons", "street2", media["c"], title="City street in the morning")
    bad, good = tmp_path / "bad.mp4", tmp_path / "good.mp4"
    bad.write_bytes(media["a"][:20000])
    good.write_bytes(media["b"])
    with db.tenant(conn, env["ws"]):
        engine.save_pipeline(conn, pipeline.load_builtin("clip_commentary"), actor=("person", "t"))
        ids = {k: engine.register_asset(conn, env["store"], env["ws"], str(f), kind="video", title=k, source="own_work", rights_basis="own_work", verified_by="owner", verified_note="mine")
               for k, f in (("bad", bad), ("good", good))}
        pid = engine.start(conn, env["store"], env["ws"], pipeline="clip_commentary", title="Mine", params=SMALL, assets=ids, channel_id=env["ch"], actor=("person", str(env["owner"])),
                           script='N[footage from=good]: It began well.\nN[footage from=bad find="city street"]: The street was empty.\n')
    st = local.run(conn, env["store"], env["ws"], pid, env["wid"], max_seconds=300)
    assert st["status"] == "failed"
    play(conn, env)
    r = q(conn, env, "select * from acquisition_run")[0]
    assert r["kind"] == "recovery" and r["status"] == "done", r["reason"]
    assert set(beats(conn, env, r["id"])) == {"b02"}
    assert q(conn, env, "select status from production where id = %s", r["production_id"])[0]["status"] == "done"


def test_a_failure_that_is_not_about_footage_is_left_to_a_person(conn, env, world, media):
    city(world, media)
    rid = begin(conn, env)
    for _ in range(20):
        if run(conn, env, rid)["status"] == "producing":
            break
        runs.tick(conn, env["store"], env["ws"])
    with db.tenant(conn, env["ws"]):
        conn.execute("update production set status = 'failed', status_reason = 'mix: ffmpeg failed', finished_at = now()")
    runs.tick(conn, env["store"], env["ws"])
    r = run(conn, env, rid)
    assert r["status"] == "blocked" and r["reason"] == "not a footage problem: mix: ffmpeg failed" and r["recoveries"] == 0


# -- approvals, stop switch, isolation ------------------------------------------------------------------------------------------------------------

def test_the_system_may_only_continue_what_a_person_started(conn, env, world, media):
    rid = begin(conn, env)
    with db.tenant(conn, env["ws"]):
        ask = lambda **c: policy.decide(conn, action="production.start", actor_kind="step", actor_ref="acquisition", context=c)  # noqa: E731
        assert ask(channel_id=env["ch"]).outcome == "needs_approval"             # the old rule still stands without a run
        assert ask(channel_id=env["ch"], acquisition_run_id=str(uuid.uuid4())).outcome == "deny"
        other = q(conn, env, "select id from channel where id <> %s limit 1", env["ch"])[0]["id"]
        assert ask(channel_id=other, acquisition_run_id=rid).outcome == "deny"
        assert ask(channel_id=env["ch"], acquisition_run_id=rid).outcome == "allow"
        conn.execute("update acquisition_run set status = 'done' where id = %s", (rid,))
        assert ask(channel_id=env["ch"], acquisition_run_id=rid).outcome == "deny"


def test_the_stop_switch_stops_sourcing(conn, env, world, media):
    city(world, media)
    rid = begin(conn, env)
    from creatoros.review import risk
    with db.tenant(conn, env["ws"]):
        risk.engage_stop(conn, person=str(env["owner"]), reason="test stop")
    runs.tick(conn, env["store"], env["ws"])
    assert world.asked == [] and run(conn, env, rid)["status"] == "sourcing"


def test_other_workspaces_see_nothing(conn, env, world, media):
    begin(conn, env)
    with db.tenant(conn, env["other"]["ws"]):
        for t in ("acquisition_run", "footage_requirement", "requirement_event"):
            assert conn.execute(f"select count(*) as n from {t}").fetchone()["n"] == 0


def test_commentary_clips_are_left_for_the_owners_decision(conn, env, world, media, tmp_path):
    f = tmp_path / "c.mp4"
    f.write_bytes(media["a"])
    with db.tenant(conn, env["ws"]):
        a = engine.register_asset(conn, env["store"], env["ws"], str(f), kind="video", title="clip", source="show_footage", rights_basis="commentary_claim", source_ref="x")
    rid = begin(conn, env, "N[footage from=clip]: Look at his face here.\n", assets={"clip": a})
    r = play(conn, env, rid)
    assert beats(conn, env, rid) == {} and r["status"] == "blocked" and world.asked == []      # not replaced, and still not cleared


# -- requests -----------------------------------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("url", ["https://www.youtube.com/watch?v=x", "http://commons.wikimedia.org/x", "https://commons.wikimedia.org.evil.example/", "https://u:p@commons.wikimedia.org/",
                                 "https://169.254.169.254/", "file:///etc/passwd"])
def test_only_approved_hosts_can_be_reached(world, url):
    with pytest.raises(sources.SourceError, match="host_not_allowed"):
        sources._json(url, None)
    assert world.asked == []


def test_a_redirect_to_another_host_is_not_followed(world, monkeypatch):
    monkeypatch.setattr(sources, "_transport", lambda: httpx.MockTransport(lambda r: httpx.Response(302, headers={"location": "https://www.youtube.com/x"})))
    with pytest.raises(sources.SourceError, match="host_not_allowed"):
        sources._json("https://commons.wikimedia.org/w/api.php", None)


def test_a_damaged_file_is_never_used_and_an_outage_is_waited_out(conn, env, world, media):
    u = world.add("commons", "street", media["a"], title="City street", lic="cc0")
    world.add("commons", "street2", media["b"], title="City street again")
    world.fail[u] = b"this is not a video at all"
    rid = begin(conn, env, 'N[find="city street"]: The street was empty.\n')
    runs.tick(conn, env["store"], env["ws"])
    f = q(conn, env, "select * from footage_fetch")[0]
    assert f["error_class"] == "corrupt_download" and f["status"] == "fetching"
    assert runs.tick(conn, env["store"], env["ws"]) == 0                          # waiting out its back-off, not hammering
    for _ in range(2):
        with db.tenant(conn, env["ws"]):
            conn.execute("update footage_requirement set next_at = null")
        runs.tick(conn, env["store"], env["ws"])
    assert play(conn, env, rid)["status"] == "done"
    assert len(world.requests(u)) == 3                                            # three tries, then the next file
    assert q(conn, env, "select title from asset where source = 'open_licence'")[0]["title"] == "City street again"


def test_when_every_source_is_unreachable_it_waits_before_settling_for_graphics(conn, env, world):
    world.fail["commons"] = httpx.ConnectError("down")
    world.fail["openverse"] = httpx.ConnectError("down")
    rid = begin(conn, env, 'N[find="city street"]: The street was empty.\n')
    runs.tick(conn, env["store"], env["ws"])
    assert beats(conn, env, rid)["b01"]["status"] == "searching" and beats(conn, env, rid)["b01"]["tries"] == 1


# -- choosing ------------------------------------------------------------------------------------------------------------------------------------------

def test_choices_are_pairwise_and_explained(conn, env, world, media):
    world.add("commons", "day", media["a"], title="City street", lic="cc0")
    world.add("commons", "night", media["b"], title="City street at night in heavy rain")
    world.add("commons", "tall", media["c"], title="City street night rain", w=720, h=1280)
    world.add("commons", "tiny", media["c"], title="City street night rain small", w=320, h=180)
    world.add("commons", "cut", media["short"], title="City street night rain short", seconds=1.5)
    world.add("commons", "cat", media["c"], title="City cat")
    rid = begin(conn, env, 'N[find="city street" scene="night rain"]: The street was empty.\n')
    play(conn, env, rid)
    b = beats(conn, env, rid)["b01"]
    assert q(conn, env, "select title from asset where id = %s", b["asset_id"])[0]["title"] == "City street at night in heavy rain"
    c = q(conn, env, "select decided_by, evidence from candidate_comparison where requirement_id = %s", b["id"])
    assert [x["decided_by"] for x in c] == ["shows more of the scene asked for"]
    why = {x["source_ref"]: x["reason"] for x in q(conn, env, "select source_ref, reason from footage_candidate where source <> 'library'")}
    assert "wrong way up" in why["File:City street night rain.webm"] and "too small" in why["File:City street night rain small.webm"]
    assert "too short" in why["File:City street night rain short.webm"] and "does not show: street" in why["File:City cat.webm"]


def test_the_library_is_used_before_any_outside_request(conn, env, world, media, tmp_path):
    f = tmp_path / "own.mp4"
    f.write_bytes(media["a"])
    with db.tenant(conn, env["ws"]):
        engine.register_asset(conn, env["store"], env["ws"], str(f), kind="video", title="My city street footage", source="own_work", rights_basis="own_work", verified_by="owner", verified_note="mine")
    rid = begin(conn, env, 'N[find="city street"]: The street was empty.\n')
    assert play(conn, env, rid)["status"] == "done" and world.asked == []


def test_reading_a_line():
    sp = lambda t, **p: need.spec_for({"id": "b1", "text": t, "treatment": "footage", "params": p}, 0, 1, {})  # noqa: E731
    assert sp("The lighthouses stood over the ocean.")["subject"] == ["lighthouse", "ocean"]
    assert sp("Nobody ever checked.")["subject"] == []
    assert sp("Then Quinn opened the door.")["subject"] == []
    assert sp("Then Quinn opened the door.", find="evidence lamps")["subject"] == ["evidence", "lamp"]
    assert visuals.years("It was drawn in 1822, and by 1823 it was lit.") == [("1822", "It was drawn"), ("1823", "it was lit")]
    assert visuals.years("It was 1822.") == []
    assert choose.problems(sp("x", find="police car"), {"text": "Police officer", "media": "video"}) == "does not show: car"


def test_rewriting_a_script_touches_only_the_beats_that_changed():
    s = 'C: OPENING\nN[find="a b"]: One.\nB[bite from=k at=1-2 optional=1]: Quote.\nN: Two: with a colon.\n'
    out, _ = runs.apply(s, "footage", [{"beat_id": "b03", "status": "alternative_generated", "alternative": {"treatment": "skip", "params": {}}, "kind": None}], {})
    from creatoros.production.steps_common import parse_script
    b = parse_script(out, "footage")["beats"]
    assert [(x["id"], x["text"]) for x in b] == [("b01", "OPENING"), ("b02", "One."), ("b04", "Two: with a colon.")]


# -- the clip fetcher's report, and the pages ----------------------------------------------------------------------------------------------------------

def test_the_fetchers_report_is_read_and_nothing_is_sent_to_it(conn, env, tmp_path):
    rep = {"schema": 1, "at": "2026-12-22T08:00:00Z", "doing": "paused", "tool": {"exe": "C:/x/yt-dlp.exe", "version": "2026.12.12", "latest": "2026.12.12"}, "breaker": "open", "paused": True,
           "paused_until": "2026-12-24T13:31:22Z", "failures": {"bot_verification": 4, "private_video": 1}, "queue": 0}
    (tmp_path / "health.json").write_text("\ufeff" + json.dumps(rep), encoding="utf-8")
    with db.tenant(conn, env["ws"]):
        assert health.read_downloader(conn, str(tmp_path)) is True and health.read_downloader(conn, str(tmp_path)) is False
        assert health.downloader(conn)["tool"]["version"] == "2026.12.12"
        assert conn.execute("select count(*) as n from notification where title like 'The clip fetcher is paused%'").fetchone()["n"] == 1
        (tmp_path / "health.json").write_text("{broken")
        assert health.read_downloader(conn, str(tmp_path)) is False
    assert [p.name for p in tmp_path.iterdir() if p.is_file()] == ["health.json"]


def test_pages_and_api(conn, env, world, media, dsn):
    from fastapi.testclient import TestClient

    from creatoros import api, auth
    from tests.test_signin import CLIENT, ISSUER, SECRET, FakeIdP, sign_in
    city(world, media)
    rid = begin(conn, env)
    play(conn, env, rid)
    idp = FakeIdP()
    idp.email = q(conn, env, "select email from user_account where id = %s", env["owner"])[0]["email"]
    prov = auth.Provider(ISSUER, CLIENT, "x", "http://testserver/auth/callback", http=httpx.Client(transport=httpx.MockTransport(idp.handler)))
    with TestClient(api.create_app(dsn, store=env["store"], provider=prov, session_secret=SECRET, cookie_secure=False), follow_redirects=False) as cl:
        assert cl.get("/sourcing", headers={"accept": "text/html"}).status_code == 303
        sign_in(cl, idp)
        page = cl.get("/sourcing").text
        assert "Night watch" in page and "Wikimedia Commons" in page and "Not used" in page and "67%" in page and "No report yet" in page
        one = cl.get(f"/sourcing/{rid}").text
        assert "City street at night in the rain" in one and "the line&#x27;s words in motion" in one and "Credits to put in the description" in one and "Open the video" in one
        assert cl.get(f"/sourcing/{uuid.uuid4()}").status_code == 404
        H = {"X-Requested-With": "CreatorOS"}
        body = {"title": "From the page", "script": 'N[find="city street"]: The street was empty.', "channel_id": str(env["ch"])}
        assert cl.post("/api/v1/sourcing/runs", json=body).status_code == 403                    # no same-site header
        r = cl.post("/api/v1/sourcing/runs", json=body, headers=H)
        assert r.status_code == 200 and cl.get(f"/api/v1/sourcing/runs/{r.json()['run']}").json()["status"] == "sourcing"
        assert cl.post("/api/v1/sourcing/runs", json={**body, "script": "not a beat"}, headers=H).status_code == 422
        other = q(conn, {**env, "ws": env["other"]["ws"]}, "select id from channel limit 1")[0]["id"]
        assert cl.post("/api/v1/sourcing/runs", json={**body, "channel_id": str(other)}, headers=H).status_code == 403


def test_a_draft_plan_gets_its_pictures_and_still_waits_for_approval(conn, env, world, media):
    from creatoros.planning import ideas, treatments
    world.add("commons", "s", media["a"], title="City street", lic="cc0")
    me = ("person", str(env["owner"]))
    with db.tenant(conn, env["ws"]):
        engine.save_pipeline(conn, pipeline.load_builtin("resilient_commentary"), actor=me)
        i = ideas.create(conn, actor=me, working_title="Planned", channel_id=env["ch"])
        treatments.build(conn, i, 'N[find="city street"]: The street was empty.\nN: Nobody knew.\n', "resilient_commentary", actor=me)
    play(conn, env)
    with db.tenant(conn, env["ws"]):
        p = conn.execute("select id, version, status, author_ref from treatment_plan where idea_id = %s order by version desc limit 1", (i,)).fetchone()
        assert p["version"] == 2 and p["status"] == "draft" and treatments.plan(conn, p["id"])["problems"] == []
        assert conn.execute("select count(*) as n from production").fetchone()["n"] == 0


def test_11_a_file_fetched_before_is_never_downloaded_again(conn, env, world, media, monkeypatch):
    """Even when the library does not offer it, the record of the earlier fetch is enough."""
    world.add("commons", "street", media["a"], title="City street", lic="cc0")
    line = 'N[find="city street"]: The street was empty.\n'
    play(conn, env, begin(conn, env, line))
    monkeypatch.setattr(runs, "_library", lambda *a: [])
    rid = begin(conn, env, line, title="Second video")
    assert play(conn, env, rid)["status"] == "done"
    assert len(world.requests("upload.wikimedia.org")) == 1 and len(q(conn, env, "select id from asset where source = 'open_licence'")) == 1


def test_an_error_sent_with_status_200_is_not_read_as_nothing_found(conn, env, world, media):
    """Found on the first real run: Wikimedia reports faults inside a normal answer."""
    world.fail["commons.wikimedia.org"] = json.dumps({"error": {"code": "badvalue", "info": "Unrecognized value"}}).encode()
    with pytest.raises(sources.SourceError, match="bad_request: badvalue"):
        sources.SOURCES["wikimedia_commons"].search(["city"], "video")
    world.fail["commons.wikimedia.org"] = json.dumps({"error": {"code": "ratelimited", "info": "slow down"}}).encode()
    rid = begin(conn, env, 'N[find="city street"]: The street was empty.\n')
    play(conn, env, rid)
    assert q(conn, env, "select state from source_state where source = 'wikimedia_commons'")[0]["state"] == "cooldown"


def test_the_live_self_test_tries_another_file_and_explains_an_empty_answer(world, media):
    from creatoros.acquisition.__main__ import selftest
    bad = world.add("openverse", "l1", media["still"], title="Lighthouse", kind="image", w=1600, h=900)
    world.add("openverse", "l2", media["still"], title="Lighthouse two", kind="image", w=1600, h=900)
    world.fail[bad] = 502
    world.fail["commons.wikimedia.org"] = b'{"batchcomplete": true}'
    r = selftest()
    assert r["openverse/image"]["downloaded"] > 0 and "502" in r["openverse/image"]["failed_files"][0]
    assert r["wikimedia_commons/video"]["answer"]["keys"] == ["batchcomplete"] and set(r["wikimedia_raw"]) == {"search only", "imageinfo", "videoinfo", "no filetype"}


def test_a_busy_search_is_waited_out_not_given_up_on(conn, env, world, media):
    """Seen for real on 23 Dec: Wikimedia's search was briefly too busy."""
    world.fail["commons.wikimedia.org"] = json.dumps({"error": {"code": "cirrussearch-too-busy-error", "info": "Search is currently too busy."}}).encode()
    rid = begin(conn, env, 'N[find="city street"]: The street was empty.\n')
    runs.tick(conn, env["store"], env["ws"])
    assert beats(conn, env, rid)["b01"]["status"] == "searching"
    world.fail.clear()
    city(world, media)
    with db.tenant(conn, env["ws"]):
        conn.execute("update footage_requirement set next_at = null")
    assert play(conn, env, rid)["status"] == "done" and beats(conn, env, rid)["b01"]["status"] == "ready"
