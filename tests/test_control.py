"""The owner's controls on the Morning page: each does what it says, says honestly what waits for Claude, is written in the audit log, and
clashes with nobody's files."""
import datetime as dt
import html
import json
import re
import uuid

import pytest

from creatoros import audit, control, db, postplan
from creatoros.jobs import _workspaces
from creatoros.maker import places
from tests.test_morning import episode, when
from tests.test_pc_episode_and_channels import _q, pc  # noqa: F401
from tests.test_studio import H, OWN, S  # noqa: F401

CT, BR = "Character Trial", "Benny Rewinds"


@pytest.fixture
def C(S):  # noqa: F811
    """Four slots: a finished video, one with a topic, one open, and one on another channel."""
    root = S.tmp / "prepared"
    (root / "_control/answers").mkdir(parents=True)
    (root / "_jobs").mkdir()
    t = {n: when(h) for n, h in (("done", 50), ("next", 100), ("open", 200), ("benny", 120))}
    episode(S, t["done"])

    def plan(**moved):
        a = {**t, **moved}
        (root / "_plan").mkdir(exist_ok=True)
        (root / "_plan/plan.json").write_text(json.dumps({"channels": {
            CT: {"template": OWN, "slots": [{"at": a["done"].isoformat(), "title": "Quinn Knew", "slug": "ep06-quinn"}, {"at": a["next"].isoformat(), "title": "Hank", "slug": "ep09-hank", "footage": "Asked for"},
                                            {"at": a["open"].isoformat(), "title": "Open"}]},
            BR: {"template": {**OWN, "url": "https://youtu.be/benny"}, "slots": [{"at": a["benny"].isoformat(), "title": "Zuko", "slug": "benny-ep02-zuko"}]}}}))
    plan()
    from creatoros import morning
    morning.tick()
    S.cl.get("/")
    S.plan, S.t, S.root, S.ctl = plan, t, root, root / "_control"
    S.id = lambda n: str(_q(S.dsn, "select id from planned_slot where publish_at = %s and not dropped", t[n])[0]["id"])
    S.ch = lambda name: str(_q(S.dsn, "select id from channel where name = %s", name)[0]["id"])
    S.ask = lambda action, **kw: S.cl.post("/api/v1/control", headers=H, json={"action": action, **kw})
    S.req = lambda: json.loads((S.ctl / "requests.json").read_text())
    S.state = lambda: json.loads((S.ctl / "state.json").read_text())
    return S


def answer(C, rid, status="done", result="Moved.", **kw):
    (C.ctl / "answers" / f"{rid}.json").write_text(json.dumps({"id": rid, "status": status, "result": result, "at": "2026-12-28T02:20:00+11:00", **kw}))


def job(C, slug, **kw):
    d = C.root / "_jobs" / slug
    d.mkdir(exist_ok=True)
    (d / "status.json").write_text(json.dumps({"slug": slug, "job": "a" * 64, "since": "2026-12-27T10:00:00+00:00", **kw}))


def alive(C, **kw):
    (C.root / "_jobs/_maker.json").write_text(json.dumps({"alive_at": dt.datetime.now(dt.timezone.utc).isoformat(), "making": "", **kw}))


def row(C, title):
    """One video as he sees it: its row on the Videos page, then what its own page says holds it up and happens next."""
    t = C.cl.get("/videos").text
    r = next(x for x in re.findall(r'<li class="vrow.*?</li>', t[t.index('id="videos"'):], re.S) if title in x)
    v = C.cl.get(re.search(r'href="(/video/[^"]+)"', r).group(1)).text
    text = lambda h: html.unescape(" ".join(re.sub(r"<[^>]+>", " ", h).split()))  # noqa: E731
    return text(r) + " " + text(re.search(r"What is holding it up.*?</dl>", v, re.S).group(0))


def test_every_upcoming_video_shows_its_stage_what_holds_it_up_and_what_is_next(C):
    alive(C)
    assert "Ready to schedule" in row(C, "Quinn Knew") and "holding it up Nothing." in row(C, "Quinn Knew") and "set the time" in row(C, "Quinn Knew")
    r = row(C, "Hank")
    assert "Topic chosen" in r and "script and shots are not made yet" in r and "Clips: Asked for" in r and "nightly run" in r
    assert "No topic yet" in row(C, "No topic yet")
    t = C.cl.get("/").text
    assert CT in t and BR in t and "CreatorOS cannot start it" in t
    for st, kw, says in (("making", {"percent": 40, "stage_label": "Cutting"}, "Being made, 40%"), ("queued", {"why": "1 before it in line"}, "In line"), ("refused", {"reasons": ["line a1 has no shots"]}, "line a1 has no shots"),
                         ("failed", {"why": "Cutting: broken"}, "Press Try again"), ("needs_you", {"why": "you have not allowed CreatorOS to voice"}, "Needs you"),
                         ("waiting", {"why": "It needs 9,000 characters"}, "tries again by itself")):
        job(C, "benny-ep02-zuko", state=st, **kw)
        assert says in row(C, "Zuko"), (st, row(C, "Zuko"))
    (C.root / "_jobs/_maker.json").unlink()                                              # nothing makes videos: it says so instead of promising
    job(C, "benny-ep02-zuko", state="making", percent=40)
    assert "not running on this PC" in row(C, "Zuko")


def test_a_claim_by_a_build_of_claudes_is_shown(C):
    d = C.root / "_claims"
    d.mkdir()
    (d / f"character-trial-{C.t['next'].astimezone(places.tz()):%Y-%m-%d}.txt").write_text("run: nightly\n02:30 stage: voicing\n")
    assert "Claude is building it" in row(C, "Hank") and "stage: voicing" in row(C, "Hank")


def test_pause_everything_one_channel_and_one_video(C):
    r = C.ask("pause").json()
    assert "stops now" in r["say"] and "nightly run" in r["say"] and C.state()["making"] is False and C.req()["now"]["all_paused"] is True
    assert "Video making is paused" in C.cl.get("/").text and "You paused all video making" in row(C, "Hank")
    assert C.ask("pause").status_code == 422
    r = C.ask("resume").json()                                                           # nobody read the pause: nothing is left for Claude
    assert r["status"] == "done" and C.state()["making"] is True and not [x for x in C.req()["requests"] if x["status"] == "open"]
    C.ask("pause", channel_id=C.ch(CT))
    assert C.state()["paused_channels"] == [CT] and "You paused Character Trial" in row(C, "Hank") and "You paused" not in row(C, "Zuko")
    rid = next(x["id"] for x in C.req()["requests"] if x["status"] == "open")
    answer(C, rid, result="No build for this channel until you resume.")
    assert "No build for this channel" in C.cl.get("/").text and C.state()["paused_channels"] == [CT]       # read by Claude: still paused
    r = C.ask("resume", channel_id=C.ch(CT)).json()
    assert r["status"] == "open" and C.state()["paused_channels"] == []                    # now Claude has to know that it ended
    # one video: CreatorOS's own at once, Claude's at its next run
    job(C, "benny-ep02-zuko", state="making", percent=10)
    assert C.ask("pause", slot_id=C.id("benny")).json()["status"] == "done" and C.state()["videos"]["benny-ep02-zuko"]["stopped"] is True
    assert C.ask("resume", slot_id=C.id("benny")).json()["status"] == "done" and C.state()["videos"]["benny-ep02-zuko"]["stopped"] is False
    assert C.ask("pause", slot_id=C.id("next")).json()["status"] == "open" and C.req()["now"]["stopped_videos"] == ["ep09-hank"]
    assert C.ask("pause", slot_id=C.id("open")).status_code == 422                        # there is no video in an open slot


def test_a_slot_is_moved_by_claude_and_the_plan_file_is_never_written(C):
    before = (C.root / "_plan/plan.json").read_bytes()
    to = when(150)
    r = C.ask("move", slot_id=C.id("next"), to=f"{to:%Y-%m-%dT%H:%M}").json()
    assert r["status"] == "open" and "Claude picks this up at the nightly run, due" in r["say"]
    x = C.req()["requests"][-1]
    assert (x["action"], x["status"], x["target"]["slug"], x["target"]["channel"]) == ("move", "open", "ep09-hank", CT)
    assert dt.datetime.fromisoformat(x["target"]["slot"]) == C.t["next"] and dt.datetime.fromisoformat(x["target"]["to"]) == to
    assert (C.root / "_plan/plan.json").read_bytes() == before
    page = C.cl.get(f"/video/{C.id('next')}").text
    assert "Waiting for Claude" in page and "Take back" in page and "already asked for a change to this slot" in page and "Move it to another time" not in page
    assert C.ask("skip", slot_id=C.id("next")).status_code == 422                          # one change to a slot at a time
    # Claude's run: changes the plan, then answers in its own file
    C.plan(next=to)
    answer(C, x["id"], result=f"Moved to {to:%a %d %b}.")
    page = C.cl.get("/").text
    assert "Done" in page and f"Moved to {to:%a %d %b}." in page and f"{to:%a %-d %b %H:%M}" in row(C, "Hank")


def test_a_time_that_cannot_work_is_refused_and_a_tight_one_is_pointed_out(C):
    i = C.id("next")
    for to, says in ((when(-2), "has passed"), (C.t["next"], "already has"), (C.t["benny"], "nother video already has that time"), (when(24 * 90), "60 days")):
        r = C.ask("move", slot_id=i, to=f"{to:%Y-%m-%dT%H:%M}")
        assert r.status_code == 422 and says in r.json()["detail"], r.json()
    assert C.ask("move", slot_id=i, to="soon").status_code == 422 and C.ask("move", slot_id=i).status_code == 422
    r = C.ask("move", slot_id=i, to=f"{C.t['benny'] + dt.timedelta(hours=1):%Y-%m-%dT%H:%M}").json()
    assert "another video goes out within 3 hours" in r["say"]


def test_swap_skip_and_another_topic(C):
    r = C.ask("swap", slot_id=C.id("next"), other=C.id("benny"))
    assert r.status_code == 422 and "same channel" in r.json()["detail"]
    r = C.ask("swap", slot_id=C.id("next"), other=C.id("done")).json()
    assert C.req()["requests"][-1]["target"]["other"]["slug"] == "ep06-quinn"
    assert C.ask("move", slot_id=C.id("done"), to="2099-01-01T00:00").status_code == 422  # the other slot of a swap is spoken for too
    back = C.cl.post(f"/api/v1/control/{r['id']}/take-back", headers=H)
    assert back.status_code == 200 and C.req()["requests"][-1]["status"] == "taken_back"
    job(C, "ep09-hank", state="queued")
    C.ask("refuse_topic", slot_id=C.id("next"), words="Not another Breaking Bad one")
    assert C.req()["requests"][-1]["words"] == "Not another Breaking Bad one" and "said no to this topic" in C.state()["videos"]["ep09-hank"]["hold"]      # its job stops at once
    assert "On hold" in row(C, "Hank")
    C.ask("skip", slot_id=C.id("benny"))
    x = C.req()["requests"][-1]
    assert x["action"] == "skip" and "skip" in C.state()["videos"]["benny-ep02-zuko"]["hold"]
    answer(C, x["id"], result="Skipped, and used again later.")                           # Claude kept the video in the plan: it may be made again
    C.cl.get("/")
    with db.connect(C.dsn) as conn, db.tenant(conn, _workspaces(C.dsn)[0]):
        assert "hold" not in control.current(conn)["videos"]["benny-ep02-zuko"]


def test_a_change_in_his_own_words_and_uploaded(C):
    r = C.ask("change", slot_id=C.id("next"), words="Make it shorter")
    assert r.status_code == 422 and "not finished yet" in r.json()["detail"]
    assert C.ask("change", slot_id=C.id("done"), words="  ").status_code == 422
    words = "The music is too loud under the verdict.\nAnd <b>drop</b> the \"fourth\" clip"
    r = C.ask("change", slot_id=C.id("done"), words=words).json()
    assert "Claude picks this up at" in r["say"] and C.req()["requests"][-1]["words"] == words
    page = C.cl.get(f"/video/{C.id('done')}").text
    assert "&lt;b&gt;drop&lt;/b&gt;" in page and "<b>drop</b>" not in page
    answer(C, r["id"], "refused", "The clip carries the argument. Ask again if you still want it out.")
    assert "Not done" in C.cl.get("/").text and "The clip carries the argument" in C.cl.get("/").text
    assert C.ask("uploaded", slot_id=C.id("next")).status_code in (200, 422)
    r = C.ask("uploaded", slot_id=C.id("done")).json()
    assert r["status"] == "done" and "ep06-quinn" in C.req()["now"]["uploaded"] and "Uploaded" in row(C, "Quinn Knew") and "You marked it as uploaded" in C.cl.get("/videos").text
    C.ask("not_uploaded", slot_id=C.id("done"))
    assert "Ready to schedule" in row(C, "Quinn Knew")


def test_first_in_line_and_try_again(C):
    assert C.ask("first", slot_id=C.id("next")).json()["status"] == "open" and C.req()["now"]["first_in_line"] == ["ep09-hank"]      # Claude builds it
    job(C, "benny-ep02-zuko", state="queued")
    assert C.ask("first", slot_id=C.id("benny")).json()["status"] == "done" and C.state()["first"] == ["benny-ep02-zuko", "ep09-hank"]
    assert C.ask("first", slot_id=C.id("done")).status_code == 422
    assert C.ask("retry", slot_id=C.id("benny")).status_code == 422                        # nothing failed
    job(C, "benny-ep02-zuko", state="failed", why="x")
    assert "Try again" in C.cl.get(f"/video/{C.id('benny')}").text
    r = C.ask("retry", slot_id=C.id("benny")).json()
    assert r["status"] == "done" and C.state()["videos"]["benny-ep02-zuko"]["retry"] == r["id"]


def test_voicing_by_itself_needs_the_owners_word_once(C):
    t = C.cl.get("/").text
    assert "may not voice videos by itself yet" in t
    C.ask("pause")
    assert C.state()["voice_allowed"] is False
    C.ask("resume")
    assert C.ask("voice_on").status_code == 200 and C.state()["voice_allowed"] is True and "may voice videos by itself" in C.cl.get("/").text
    assert C.ask("voice_off").status_code == 200 and C.state()["voice_allowed"] is False


def test_credits_are_the_real_number_or_said_to_be_unavailable(C):
    assert "Not available" in C.cl.get("/").text
    alive(C, credits={"left": 96711, "read_at": dt.datetime.now().timestamp()}, held_back={"slug": "ep07-finale", "characters": 13000})
    t = C.cl.get("/").text
    assert "96,711" in t and "13,000 kept for ep07-finale" in t and "Read from ElevenLabs" in t
    alive(C, credits={"problem": "ElevenLabs could not be reached (ConnectError)"})
    assert "could not be reached" in C.cl.get("/").text and "96,711" not in C.cl.get("/").text


def test_only_people_with_the_right_and_the_right_header(C):
    assert C.cl.post("/api/v1/control", json={"action": "pause"}).status_code == 403
    assert C.ask("publish").status_code == 422 and C.ask("move", slot_id=str(uuid.uuid4()), to="2027-02-01T10:00").status_code == 422 and C.ask("pause", channel_id="x").status_code == 422
    with db.admin_connect(C.dsn) as c:
        c.execute("update membership set role = 'reviewer'")
    r = C.ask("pause")
    assert r.status_code == 403 and "editor" in r.json()["detail"]
    with db.admin_connect(C.dsn) as c:
        c.execute("update membership set role = 'editor'")
    assert C.ask("pause").status_code == 200
    for a in ("voice_on", "skip"):                                                       # credits and the plan are the owner's alone
        r = C.ask(a, **({"slot_id": C.id("next")} if a == "skip" else {}))
        assert r.status_code in (403, 422) and ("owner" in r.json()["detail"] or a == "skip")
    assert _q(C.dsn, "select 1 from policy_decision where outcome = 'deny' and action = 'making.voice'")          # the refusal itself is kept


def test_the_stop_switch_stops_the_maker_too(C):
    C.cl.post("/api/v1/stop-switch", headers=H, json={"engage": True, "reason": "testing the switch"})
    postplan.tick(C.dsn, C.store)
    assert C.state()["stop_switch"] is True and C.ask("pause").status_code == 403


def test_every_press_and_every_answer_is_in_the_audit_log_and_words_cannot_be_changed(C):
    r = C.ask("skip", slot_id=C.id("open")).json()
    answer(C, r["id"], "working", "Looking.")
    postplan.tick(C.dsn, C.store)
    answer(C, r["id"], "done", "Skipped.")
    postplan.tick(C.dsn, C.store)
    job(C, "ep09-hank", state="delivered", sha256="b" * 64)
    postplan.tick(C.dsn, C.store)
    postplan.tick(C.dsn, C.store)
    a = [x["action"] for x in _q(C.dsn, "select action from audit_log order by seq")]
    assert [x for x in a if x.startswith(("control.", "making."))] == ["control.skip", "control.answer.working", "control.answer.done", "making.delivered"]
    ws = _workspaces(C.dsn)[0]
    with db.connect(C.dsn) as conn, db.tenant(conn, ws):
        assert audit.verify(conn)[0]
    for q in ("update control_request set words = 'x'", "update control_request set action = 'pause'", "delete from control_request"):
        with pytest.raises(Exception, match="permission denied"), db.connect(C.dsn) as conn, db.tenant(conn, ws):
            conn.execute(q)


def test_answers_that_make_no_sense_change_nothing(C):
    r = C.ask("skip", slot_id=C.id("open")).json()
    d = C.ctl / "answers"
    (d / "a.json").write_text("{broken")
    (d / "b.json").write_text(json.dumps({"id": "nonsense", "status": "done"}))
    (d / "c.json").write_text(json.dumps({"id": str(uuid.uuid4()), "status": "done"}))
    (d / "d.json").write_text(json.dumps({"id": r["id"], "status": "approved", "result": "x"}))
    (d / "e.json").write_text(json.dumps([1, 2]))
    postplan.tick(C.dsn, C.store)
    assert C.req()["requests"][-1]["status"] == "open"
    # a run that wrote into requests.json itself is understood too, and the request is not lost if the file was replaced by an older copy
    x = C.req()
    x["requests"][-1].update(status="done", result="Skipped it.")
    (C.ctl / "requests.json").write_text(json.dumps(x))
    postplan.tick(C.dsn, C.store)
    assert C.req()["requests"][-1]["result"] == "Skipped it."
    r = C.ask("pause").json()
    (C.ctl / "requests.json").write_text(json.dumps({"requests": []}))
    postplan.tick(C.dsn, C.store)
    assert C.req()["requests"][-1]["id"] == r["id"]
    answer(C, r["id"])
    postplan.tick(C.dsn, C.store)
    answer(C, r["id"], "refused", "changed my mind")                                      # an answer is final
    postplan.tick(C.dsn, C.store)
    assert C.req()["requests"][-1]["status"] == "done"


def test_an_answer_carries_no_code_and_too_late_is_too_late(C):
    r = C.ask("skip", slot_id=C.id("open")).json()
    answer(C, r["id"], "working", "<script>alert(1)</script>")
    t = C.cl.get("/").text
    assert "<script>alert(1)" not in t and "&lt;script&gt;alert(1)" in t
    b = C.cl.post(f"/api/v1/control/{r['id']}/take-back", headers=H)
    assert b.status_code == 422 and "too late" in b.json()["detail"]


def test_without_the_control_folder_nothing_is_half_done(C):
    import shutil
    shutil.rmtree(C.ctl)
    r = C.ask("pause")
    assert r.status_code == 422 and "UPDATE.cmd" in r.json()["detail"] and not _q(C.dsn, "select 1 from control_request")
    assert C.cl.get("/").status_code == 200


def test_every_button_on_the_page_has_a_working_address(C):
    job(C, "benny-ep02-zuko", state="failed", why="x")
    routes = {r.path for r in C.cl.app.routes}
    assert "/api/v1/control" in routes and "/video/{slot_id}" in routes
    for n in ("done", "next", "open", "benny"):
        t = C.cl.get(f"/video/{C.id(n)}").text
        acts = re.findall(r"data-body='([^']*)'", t)
        got = {json.loads(a.replace("&quot;", '"'))["action"] for a in acts if "action" in a}
        assert got and got <= set(control.NAMES), got
    assert C.cl.get(f"/video/{uuid.uuid4()}").status_code == 404 and C.cl.get("/video/nonsense").status_code == 404
