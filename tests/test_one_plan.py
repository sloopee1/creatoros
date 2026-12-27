"""The overhaul of 28 Dec 2026: one clock, one plan behind every page, channels kept apart, and no link that leads nowhere."""
import datetime as dt
import json
import re
import uuid

import pytest

from creatoros import auth, board, clock, db, morning, postplan
from creatoros.planning import capacity, compare, ideas
from tests.test_control import BR, C, CT  # noqa: F401
from tests.test_morning import episode, when
from tests.test_pc_episode_and_channels import _q, pc  # noqa: F401
from tests.test_studio import H, OWN, S  # noqa: F401

SYD = clock.tz()


class At(dt.datetime):
    """dt.datetime with a clock that stands where the test puts it."""
    t = None

    @classmethod
    def now(cls, tz=None):
        return cls.t.astimezone(tz) if tz else cls.t.astimezone(dt.timezone.utc).replace(tzinfo=None)


def freeze(monkeypatch, y, m, d, hh=12, mm=0):
    At.t = dt.datetime(y, m, d, hh, mm, tzinfo=SYD)
    monkeypatch.setattr(clock, "now", lambda: At.t.astimezone(dt.timezone.utc))
    return At.t


def plan(S, slots):  # noqa: F811
    d = S.tmp / "prepared/_plan"
    d.mkdir(parents=True, exist_ok=True)
    n = {c["name"] for c in _q(S.dsn, "select name from channel")}
    (d / "plan.json").write_text(json.dumps({"channels": {c: {"template": {**OWN, "url": f"https://youtu.be/{c[:4]}"}, "slots": s} for c, s in slots.items() if c in n}}))


def slot(at, title, slug=None, **kw):
    return {"at": at.isoformat(), "title": title, **({"slug": slug} if slug else {}), **kw}


def me(S):  # noqa: F811
    return {"user_id": _q(S.dsn, "select id from user_account order by created_at limit 1")[0]["id"], "role": "owner"}


def tenant(S):  # noqa: F811
    c = db.connect(S.dsn)
    return c, db.tenant(c, _q(S.dsn, "select id from workspace")[0]["id"])


# -- the clock ------------------------------------------------------------------------------------------

def test_the_day_is_sydneys_while_the_machine_still_says_yesterday(monkeypatch):
    monkeypatch.setenv("TZ", "UTC")
    freeze(monkeypatch, 2026, 12, 28, 2, 8)                      # Monday in Sydney, Sunday 15:08 in UTC
    assert clock.now().date() == dt.date(2026, 12, 27) and clock.today() == dt.date(2026, 12, 28)
    assert clock.week_start(clock.today()) == dt.date(2026, 12, 28) and clock.week_word(dt.date(2026, 12, 21)) == "Last week"
    freeze(monkeypatch, 2026, 12, 27, 21, 8)                     # when he wrote: Sunday, the last day of the week that began on the 21st
    assert clock.week_word(dt.date(2026, 12, 21)) == "This week" and clock.week_word(dt.date(2026, 12, 28)) == "Next week"
    assert clock.span(dt.date(2026, 12, 21), dt.date(2026, 12, 27)) == "Mon 21 Dec to Sun 27 Dec"


def test_nothing_in_the_code_reads_the_machines_own_day():
    import pathlib
    root = pathlib.Path(clock.__file__).parent
    bad = [f"{f.relative_to(root)}: {x.strip()[:80]}" for f in root.rglob("*.py") if f.name != "clock.py" for x in f.read_text().splitlines()
           if re.search(r"date\.today\(\)|datetime\.now\(\)(?!\.timestamp)|utcnow\(", x)]
    assert not bad, bad


def test_daylight_saving_days_are_whole_days():
    for d, hours in ((dt.date(2026, 10, 4), 23), (dt.date(2027, 4, 4), 25), (dt.date(2026, 12, 28), 24)):
        a, b = clock.start_of(d), clock.start_of(d + dt.timedelta(days=1))
        assert (b.astimezone(dt.timezone.utc) - a.astimezone(dt.timezone.utc)) == dt.timedelta(hours=hours)
        assert clock.today(a) == d and clock.today(b - dt.timedelta(seconds=1)) in (d,) if hours == 24 else clock.today(a) == d
    late = dt.datetime(2027, 4, 4, 13, 30, tzinfo=dt.timezone.utc)                 # 23:30 on the long Sunday
    assert clock.today(late) == dt.date(2027, 4, 4) and clock.week_start(clock.today(late)) == dt.date(2027, 3, 29)


def test_the_database_and_the_page_mean_the_same_day(conn):
    r = conn.execute("select current_setting('TimeZone') as z, current_date as d, now() as t").fetchone()
    assert r["z"] == "Australia/Sydney" and r["d"] == clock.today() and r["t"].utcoffset() == clock.local(clock.now()).utcoffset()


# -- one plan --------------------------------------------------------------------------------------------

def test_the_weekly_count_comes_from_the_live_plan(S):  # noqa: F811
    mon = clock.week_start(clock.today()) + dt.timedelta(days=14)
    at = lambda k, h=9: clock.start_of(mon + dt.timedelta(days=k)) + dt.timedelta(hours=h)  # noqa: E731
    plan(S, {CT: [slot(at(0), "One", "one"), slot(at(6, 23), "Two", "two"), slot(at(7, 0), "Next week", "nw")], BR: [slot(at(2), "Zuko", "z")]})
    conn, t = tenant(S)
    with t:
        postplan.sync(conn)
        row = {c["channel"]: c for c in capacity.calendar(conn, mon, 1)[0]["channels"]}
        assert (row[CT]["planned"], row[CT]["target"]) == (2, 3) and (row[BR]["planned"], row[BR]["target"]) == (1, 2)      # 0 of everything before
        c = next(c for c in board.channels(conn, me(S)["user_id"]) if c["name"] == CT)
        w = board.week(c, board.items(conn, me(S))["items"], mon)
        assert (w["planned"], w["short"], w["done"]) == (2, 1, 0) and w["word"] == "1 short of its target"
    j = S.cl.get(f"/api/v1/calendar?start={mon}&weeks=1").json()["weeks"][0]
    assert {c["channel"]: c["planned"] for c in j["channels"]}[CT] == 2 and j["week"] == mon.isoformat() and j["ends"] == (mon + dt.timedelta(days=6)).isoformat()


def test_a_video_whose_time_moved_is_not_left_behind_as_overdue(S):  # noqa: F811
    gone, later = when(-30), when(60)
    plan(S, {CT: [slot(gone, "Quinn Knew", "ep06-quinn")]})
    S.cl.get("/")
    assert "missed its time" in S.cl.get("/").text
    plan(S, {CT: [slot(later, "Quinn Knew", "ep06-quinn")]})
    assert "missed its time" not in S.cl.get("/").text and len(_q(S.dsn, "select 1 from planned_slot where not dropped")) == 1


def test_every_page_says_the_same_about_a_finished_video(S, monkeypatch, tmp_path):  # noqa: F811
    at = when(40)
    episode(S, at)
    plan(S, {CT: [slot(at, "Quinn Knew", "ep06-quinn", outside=False)]})
    morning.tick()
    cid = _q(S.dsn, "select id from channel where name = %s", CT)[0]["id"]
    monday = clock.week_start(clock.today(at))
    pages = ("/videos", f"/calendar?start={monday}", f"/calendar?view=month&start={monday}", "/publishing", f"/channels/{cid}", f"/channels/{cid}/calendar?start={monday}", f"/channels/{cid}/videos")
    for u in pages:
        t = S.cl.get(u).text
        assert "Quinn Knew" in t and "Ready to schedule" in t and "Needs a script" not in t, u
    # he drags its folder to "2 Uploaded": every page follows, and Claude's runs are told
    monkeypatch.setenv("CREATOROS_UPLOADED", str(tmp_path / "up"))
    (tmp_path / "up/Quinn").mkdir(parents=True)
    (tmp_path / "up/Quinn/id.txt").write_text("ep06-quinn " + "a" * 64)
    (S.tmp / "prepared/_control").mkdir()
    for u in pages:
        assert "ploaded" in re.sub(r'(?s)<div class="cal-key">.*?</div>', "", S.cl.get(u).text).replace("Mark as uploaded", ""), u
    assert "You moved its folder to 2 Uploaded" in S.cl.get("/videos").text
    assert S.cl.post("/api/v1/control", headers=H, json={"action": "pause"}).status_code == 200
    assert json.loads((S.tmp / "prepared/_control/requests.json").read_text())["now"]["uploaded"] == ["ep06-quinn"]
    # his word on the page wins over the folder
    sid = str(_q(S.dsn, "select id from planned_slot")[0]["id"])
    assert S.cl.post("/api/v1/control", headers=H, json={"action": "not_uploaded", "slot_id": sid}).status_code == 200
    assert "Ready to schedule</span>" in S.cl.get("/videos").text


# -- the calendar ----------------------------------------------------------------------------------------

def test_a_past_week_is_never_shown_as_this_week(S, monkeypatch):  # noqa: F811
    freeze(monkeypatch, 2026, 12, 27, 21, 8)
    mon = dt.date(2026, 12, 28)
    plan(S, {CT: [slot(clock.start_of(mon) + dt.timedelta(hours=2), "Debra", "ep05")]})
    t = S.cl.get("/calendar").text                               # nothing left this week: it opens on the next, and says why
    assert "Mon 28 Dec to Sun 3 Jan" in t and "Next week" in t and "Nothing is left to go out this week" in t and "Debra" in t
    t = S.cl.get("/calendar?start=2026-12-21").text
    assert "Mon 21 Dec to Sun 27 Dec" in t and ">This week<" in t and "Today" in t
    freeze(monkeypatch, 2026, 12, 28, 2, 8)
    t = S.cl.get("/calendar?start=2026-12-21").text
    assert "Last week" in t and "<em>Today</em>" not in t
    assert S.cl.get("/calendar?start=nonsense&view=x").status_code == 200


def test_the_calendar_shows_real_slots_and_what_youtube_has(S):  # noqa: F811
    day = clock.today() + dt.timedelta(days=1)
    plan(S, {CT: [slot(clock.start_of(day) + dt.timedelta(hours=9), "Open")]})
    with db.admin_connect(S.dsn) as c:
        c.execute("insert into publication (workspace_id, channel_id, title, published_at, method, source, author_kind, author_ref) select workspace_id, id, 'Went Out', now() - interval '2 minutes', 'manual',"
                  " 'youtube_api', 'step', 't' from channel where name = %s", (CT,))
    t = S.cl.get(f"/calendar?view=list&start={clock.today() - dt.timedelta(days=1)}&to={day}").text
    assert "Went Out" in t and "On YouTube" in t and "No topic yet" in t
    assert not _q(S.dsn, "select 1 from upload_job") and not _q(S.dsn, "select 1 from calendar_slot")


# -- channels ----------------------------------------------------------------------------------------------

AREAS = ("", "/calendar?view=month", "/videos", "/ideas", "/review", "/publishing", "/analytics", "/lessons", "/settings")


def test_a_channels_pages_hold_only_that_channel(C):  # noqa: F811
    ch = {r["name"]: r["id"] for r in _q(C.dsn, "select id, name from channel")}
    for name, mine, other in ((CT, "Hank", "Zuko"), (BR, "Zuko", "Hank")):
        for a in ("", "/calendar?view=list", "/videos"):
            t = C.cl.get(f"/channels/{ch[name]}{a}").text
            main = t[t.index('<main'):]
            assert mine in main and other not in main, (name, a)
        t = C.cl.get(f"/channels/{ch[name]}/ideas").text
        got = {r["working_title"] for r in _q(C.dsn, "select working_title from idea where channel_id <> %s", ch[name])}
        from html import escape
        assert not [x for x in got if escape(x) in t[t.index("<main"):]]
        for a in AREAS:                                           # the chosen channel is marked, once, on every one of its pages
            t = C.cl.get(f"/channels/{ch[name]}{a}").text
            on = re.findall(r'<a class="scope-tab"[^>]*aria-current="true"[^>]*>.*?</a>', t, re.S)
            assert len(on) == 1 and name in on[0], (name, a)


def test_someone_with_one_channel_sees_no_other(C):  # noqa: F811
    ch = {r["name"]: str(r["id"]) for r in _q(C.dsn, "select id, name from channel")}
    with db.admin_connect(C.dsn) as c:
        ws = c.execute("select id from workspace").fetchone()["id"]
        uid = c.execute("insert into user_account (workspace_id, email, display_name, author_kind, author_ref) values (%s, 'ed@example.test', 'Ed', 'step', 't') returning id", (ws,)).fetchone()["id"]
        c.execute("insert into membership (workspace_id, user_id, role, author_kind, author_ref) values (%s, %s, 'editor', 'step', 't')", (ws, uid))
        c.execute("insert into channel_access (workspace_id, user_id, channel_id, author_kind, author_ref) values (%s, %s, %s, 'step', 't')", (ws, uid, ch[BR]))
    from creatoros.ui import calendar_page, ideas_page, overview, videos_page
    conn, t = tenant(C)
    who = {"user_id": uid, "role": "editor"}
    with t:
        for html_ in (overview.morning_page(conn, who), calendar_page.page(conn, who, view="list"), videos_page.page(conn, who), ideas_page.page(conn, who)):
            assert "Zuko" in html_ or BR in html_
            assert "Hank" not in html_ and "Quinn" not in html_ and CT not in html_
        assert not auth.may_reach_channel(conn, uid, ch[CT])
        i = conn.execute("select id from idea where channel_id = %s limit 1", (ch[CT],)).fetchone()["id"]
        assert ideas_page.one(conn, who, str(i)) is None and ideas_page.one(conn, who, "nonsense") is None


# -- ideas -------------------------------------------------------------------------------------------------

def test_no_idea_is_ranked_without_a_comparison_and_channels_never_mix(S):  # noqa: F811
    t = S.cl.get("/ideas").text
    assert "Nobody has compared these" in t and "Strongest on" not in t
    conn, tn = tenant(S)
    p = str(me(S)["user_id"])
    with tn:
        ids = {n: [r["id"] for r in conn.execute("select i.id from idea i join channel c on c.id = i.channel_id where c.name = %s order by i.created_at, i.id limit 2", (n,)).fetchall()] for n in (CT, BR)}
        compare.record(conn, *ids[CT], "a", "it has the better clue", person=p)
        cid = conn.execute("select id from channel where name = %s", (CT,)).fetchone()["id"]
        bid = conn.execute("select id from channel where name = %s", (BR,)).fetchone()["id"]
        assert [r["idea"] for r in compare.ranking(conn, cid)["ranked"]] == [str(x) for x in ids[CT]] and not compare.ranking(conn, bid)["ranked"]
    assert "First comparisons on Character Trial" in S.cl.get("/ideas").text and "Too few comparisons to say" in S.cl.get("/ideas").text and "First comparisons" not in S.cl.get(f"/channels/{bid}/ideas").text


def test_an_idea_can_be_asked_for_and_is_told_apart_from_a_video(S):  # noqa: F811
    r = _q(S.dsn, "select i.id, i.working_title from idea i join channel c on c.id = i.channel_id where c.name = %s order by i.created_at, i.id", CT)
    (S.tmp / "prepared/_control").mkdir(parents=True)
    plan(S, {CT: [slot(when(200), "Open"), slot(when(250), r[1]["working_title"], "made-one")]})
    t = S.cl.get("/ideas").text
    assert "1 slot in the plan has no topic yet" in t and "Use this one" in t
    planned = S.cl.get("/ideas?show=plan").text
    assert re.search(r"Topic chosen", planned) and f'/ideas/{r[1]["id"]}' in planned and f'/ideas/{r[0]["id"]}' not in planned
    sid = str(_q(S.dsn, "select id from planned_slot where title = 'Open'")[0]["id"])
    got = S.cl.post("/api/v1/control", headers=H, json={"action": "refuse_topic", "slot_id": sid, "words": f"Use this idea: {r[0]['working_title']}"})
    assert got.status_code == 200 and got.json()["status"] == "open"
    q = json.loads((S.tmp / "prepared/_control/requests.json").read_text())["requests"][-1]
    assert q["action"] == "refuse_topic" and r[0]["working_title"] in q["words"] and "Use an idea of yours" in S.cl.get("/").text
    one = S.cl.get(f"/ideas/{r[0]['id']}").text
    assert "Approved idea" in one and "Planned video" in one and "Being made" in one and S.cl.get(f"/ideas/{uuid.uuid4()}").status_code == 404


def test_the_way_through_an_idea_uses_the_existing_records(S):  # noqa: F811
    i = _q(S.dsn, "select id from idea order by created_at, id limit 1")[0]["id"]
    assert "Approve this idea" not in S.cl.get(f"/ideas/{i}").text                                  # not before it is ready
    S.cl.post(f"/api/v1/ideas/{i}/status", headers=H, json={"status": "ready"})
    assert "Approve this idea" in S.cl.get(f"/ideas/{i}").text
    assert S.cl.post(f"/api/v1/approvals/idea/{i}", headers=H, json={"decision": "approved"}).status_code == 200
    assert _q(S.dsn, "select author_kind from approval where subject_id = %s", i)[0]["author_kind"] == "person" and _q(S.dsn, "select status from idea where id = %s", i)[0]["status"] == "approved"


# -- navigation ---------------------------------------------------------------------------------------------

def test_no_link_or_button_leads_nowhere(C):  # noqa: F811
    seen, todo, acts = set(), ["/"], set()
    while todo:
        u = todo.pop()
        if u in seen or len(seen) > 400:
            continue
        seen.add(u)
        r = C.cl.get(u, follow_redirects=True)
        assert r.status_code == 200, (u, r.status_code)
        acts |= set(re.findall(r'data-act="([^"]+)"', r.text))
        for h in re.findall(r'href="(/[^"#]*)', r.text):
            h = h.replace("&amp;", "&")
            if not re.match(r"/(static|api|auth|calendar\?.*start|channels/[^/]+/calendar\?.*start)", h):
                todo.append(h)
    assert len(seen) > 60 and "/system" in seen and "/winning-videos" in seen and "/autonomy" in seen
    routes = [r.path_regex for r in C.cl.app.routes if "POST" in (getattr(r, "methods", None) or ())]
    assert acts and not [a for a in acts if not any(x.match(a) for x in routes)]


def test_every_page_says_where_you_are(C):  # noqa: F811
    from creatoros.ui.shell import AREAS as A, LEARNING, SHARED
    urls = [a[2] for a in A.values() if a[2]] + [p[2] for s in SHARED.values() for p in s[3]] + [p[2] for p in LEARNING]
    for u in urls:
        t = C.cl.get(u).text
        crumbs = re.search(r'<nav class="crumbs".*?</nav>', t, re.S).group(0)
        assert t.count('aria-current="page"') >= 2 and ("All channels" in crumbs or "Shared" in crumbs), u
        assert len(re.findall(r"<h1", t)) == 1, u
        shared = any(u == p[2] for s in SHARED.values() for p in s[3])
        assert ('class="scope-note"' in t) == shared, u


@pytest.mark.parametrize("old,new", [("/schedule", "/calendar"), ("/plan", "/ideas"), ("/control-room", "/")])
def test_old_addresses_still_arrive(S, old, new):  # noqa: F811
    r = S.cl.get(old, follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == new


def test_the_lock_and_the_owners_figures(S):  # noqa: F811
    from creatoros.publishing import controls
    conn, t = tenant(S)
    with t:
        assert controls.locked(conn)
    p = S.cl.get("/publishing").text
    assert "CreatorOS cannot publish: it is locked" in p and "/api/v1/publishing/unlock" not in p
    assert "Workspace-wide figures are shown to the owner" not in S.cl.get("/autonomy").text                 # he is the owner
