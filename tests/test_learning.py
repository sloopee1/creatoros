"""Phase 17, the learning loop: said before, happened after, where it was weak, and what that may teach."""
import datetime as dt
import json
import pathlib

import httpx
import psycopg
import pytest

from creatoros import analytics, clock, db, diagnosis, launch, learning, ledger, morning, postplan, reach, youtube
from creatoros.opportunity import lessons, trials
from creatoros.opportunity.common import OpportunityError
from tests.test_control import BR, C, CT  # noqa: F401
from tests.test_measurement import EP02, _api, _seed, app_g, connect, g, token_key, ws  # noqa: F401
from tests.test_morning import episode, when
from tests.test_opportunity import told
from tests.test_pc_episode_and_channels import _q, pc  # noqa: F401
from tests.test_studio import H, OWN, S  # noqa: F401

UTC = dt.timezone.utc


# -- 1. the impressions files ---------------------------------------------------------------------------

def test_the_old_call_loses_the_address_and_the_new_one_keeps_it():
    seen = []
    http = httpx.Client(transport=httpx.MockTransport(lambda r: seen.append(str(r.url)) or httpx.Response(200, text="")))
    http.get("https://youtubereporting.googleapis.com/v1/media/x?alt=media", params={})
    http.get("https://youtubereporting.googleapis.com/v1/media/x?alt=media", params=None)
    assert "alt=media" in seen[1]
    if tuple(map(int, httpx.__version__.split(".")[:2])) >= (0, 28):
        assert "alt=media" not in seen[0]                    # the fault behind 46 empty files


def test_ordinary_calls_still_send_every_parameter(conn, ws, g, app_g):  # noqa: F811
    connect(conn, ws, g, app_g)
    _seed(g, youtube.today_pt())
    with db.tenant(conn, ws["ws"]):
        analytics.ingest_channel(conn, app_g, _api(conn, g), ws["ct"])
    q = next(p for m, h, path, p in g.calls if "youtubeanalytics" in h and p.get("dimensions") == "day,video")
    assert q["ids"] == "channel==MINE" and q["metrics"].startswith("views,") and q["sort"] == "day" and q["filters"].startswith("video==")


def test_a_file_of_zero_bytes_is_read_again_and_its_figures_stored(conn, ws, g, app_g):  # noqa: F811
    connect(conn, ws, g, app_g)
    _seed(g, youtube.today_pt())
    d1, d2 = (youtube.today_pt() - dt.timedelta(days=n) for n in (6, 5))
    g.add_reach_file(d1, [(f"{d1:%Y%m%d}", g.channel, EP02, 300, 0.04)])
    g.add_reach_file(d2, [])                                             # a day without rows still has its heading line
    fetches = lambda f: sum(path.endswith("/media/" + f) for _, _, path, _ in g.calls)  # noqa: E731
    with db.tenant(conn, ws["ws"]):
        reach.switch_on(conn, app_g, _api(conn, g), ws["ct"], user=ws["user"])
        g.reach_empty = True
        res = analytics.ingest_channel(conn, app_g, _api(conn, g), ws["ct"])
        st = reach.status(conn, ws["ct"])
        assert res["status"] == "partial" and (st["unread_files"], st["empty_files"], st["files_with_figures"]) == (2, 0, 0)
        why = conn.execute("select reason from ingest_error where what = 'impressions files'").fetchone()["reason"]
        assert "2 file(s) came back with 0 bytes" in why and "200" in why and "text/plain" in why           # status, type and size, no guess
        g.reach_empty = False
        assert analytics.ingest_channel(conn, app_g, _api(conn, g), ws["ct"])["status"] == "done"
        st = reach.status(conn, ws["ct"])
        assert (st["unread_files"], st["empty_files"], st["files_with_figures"], st["files"]) == (0, 1, 1, 2)
        assert conn.execute("select value from metric_value where metric = %s and period_start = %s", (ledger.REACH, d1)).fetchone()["value"] == 300
        n = fetches("r1"), fetches("r2")
        analytics.ingest_channel(conn, app_g, _api(conn, g), ws["ct"])
        assert (fetches("r1"), fetches("r2")) == n                       # neither is asked for again


def test_a_late_reread_of_a_replaced_file_does_not_bring_old_figures_back(conn, ws, g, app_g):  # noqa: F811
    connect(conn, ws, g, app_g)
    _seed(g, youtube.today_pt())
    d = youtube.today_pt() - dt.timedelta(days=6)
    g.add_reach_file(d, [(f"{d:%Y%m%d}", g.channel, EP02, 100, 0.01)])
    g.add_reach_file(d, [(f"{d:%Y%m%d}", g.channel, EP02, 300, 0.04)], created=dt.datetime.now(UTC))
    with db.tenant(conn, ws["ws"]):
        reach.switch_on(conn, app_g, _api(conn, g), ws["ct"], user=ws["user"])
        analytics.ingest_channel(conn, app_g, _api(conn, g), ws["ct"])
        conn.execute("update reach_report set file_bytes = 0 where google_report_id = 'r1'")
        analytics.ingest_channel(conn, app_g, _api(conn, g), ws["ct"])
        assert conn.execute("select value from metric_value where metric = %s", (ledger.REACH,)).fetchone()["value"] == 300


# -- 2. who sends the viewers ---------------------------------------------------------------------------

def test_senders_are_replaced_whole_and_a_refusal_loses_nothing(conn, ws, g, app_g):  # noqa: F811
    connect(conn, ws, g, app_g)
    _seed(g, youtube.today_pt())
    g.senders[EP02] = {"AAAAAAAAAAA": {"views": 30, "estimatedMinutesWatched": 90}, "BBBBBBBBBBB": {"views": 5, "estimatedMinutesWatched": 9}}
    got = lambda: {r["dim_value"]: r["value"] for r in conn.execute("select dim_value, value from metric_value where yt_video_id = %s and dimension = 'relatedVideo' and metric = 'views'", (EP02,))}  # noqa: E731
    with db.tenant(conn, ws["ws"]):
        assert analytics.ingest_channel(conn, app_g, _api(conn, g), ws["ct"])["status"] == "done"
        assert got() == {"AAAAAAAAAAA": 30, "BBBBBBBBBBB": 5}
        g.senders[EP02] = {"AAAAAAAAAAA": {"views": 41, "estimatedMinutesWatched": 99}}
        analytics.ingest_channel(conn, app_g, _api(conn, g), ws["ct"])
        assert got() == {"AAAAAAAAAAA": 41}                                 # the one that dropped out is gone
        g.refuse = {"insightTrafficSourceDetail"}
        res = analytics.ingest_channel(conn, app_g, _api(conn, g), ws["ct"])
        assert res["status"] == "partial" and got() == {"AAAAAAAAAAA": 41}
        assert conn.execute("select count(*) as n from metric_value where yt_video_id = %s and dimension = 'country'", (EP02,)).fetchone()["n"]      # the rest went on
        s = learning.sources(conn, EP02)
        assert [x["id"] for x in s["senders"]] == ["AAAAAAAAAAA"] and next(r for r in s["rows"] if r["source"] == "SUGGESTED")["views"] == 40
    assert not any("AAAAAAAAAAA" in json.dumps(c, default=str) for c in g.calls)            # nothing about the other video was ever asked for


def test_home_is_not_called_our_subscribers():
    assert ledger.source_name("SUBSCRIBER") == "Home and subscriptions feed" and ledger.source_name("NEW_THING") == "New thing"


# -- 3. predictions -------------------------------------------------------------------------------------

def line(slug="ep09-hank", title="Hank", channel=CT, hours=100, **kw):
    return {"id": f"{slug}@1", "written_at": clock.now().isoformat(), "written_by": "a test", "channel": channel, "slug": slug, "slot": when(hours).isoformat(), "title": title, "thumbnail": "THUMB_A.jpg",
            "promise": "why Hank missed it", "testing": "one thing", "against": "ep06-quinn", "numbers": [{"metric": "views", "day": 7, "low": 20, "likely": 150, "high": 900, "range": "80% by judgement"}],
            "comparison": {"metric": "views at day 7", "day": 28, "expect": "higher than Quinn", "confidence": "low"}, "wrong_if": "Quinn has more", "supersedes": None, **kw}


@pytest.fixture
def W(C, monkeypatch, tmp_path):  # noqa: F811
    """The control fixture's four slots, with an empty folder for Claude's learning files."""
    d = tmp_path / "winning"
    d.mkdir()
    monkeypatch.setenv("CREATOROS_WINNING", str(d))
    C.win = d
    C.write = lambda name, *xs: (d / name).write_text("".join(json.dumps(x) + "\n" for x in xs))
    C.ws = _q(C.dsn, "select id from workspace")[0]["id"]
    C.owner = ("person", str(_q(C.dsn, "select user_id from membership where role = 'owner' limit 1")[0]["user_id"]))
    return C


def run(W, fn):
    with db.connect(W.dsn) as c, db.tenant(c, W.ws):
        return fn(c)


def test_a_written_prediction_is_locked_once_and_shown(W):
    W.write("predictions.jsonl", line())
    a, b = run(W, learning.sync), run(W, learning.sync)
    assert (a["predictions"], a["problems"], a["late"]) == (1, [], []) and b["predictions"] == 0
    r = _q(W.dsn, "select p.*, q.title, q.source, q.tracking, q.production from prediction p join publication q on q.id = p.publication_id")
    assert len(r) == 1 and (r[0]["value"], r[0]["low"], r[0]["high"], r[0]["horizon_hours"], r[0]["kind"], r[0]["author_kind"]) == (150, 20, 900, 168, "model", "role")
    assert r[0]["source"] == "prediction_file" and r[0]["tracking"] == "awaiting_video_id" and r[0]["production"]["slug"] == "ep09-hank" and r[0]["evidence"]["line"]["promise"] == "why Hank missed it"
    # changed afterwards: what was read first counts, and it is said
    W.write("predictions.jsonl", line(numbers=[{"metric": "views", "day": 7, "likely": 5, "low": 1, "high": 9, "range": "x"}]))
    c = run(W, learning.sync)
    assert "was changed after CreatorOS had read it" in c["problems"][0] and _q(W.dsn, "select value from prediction")[0]["value"] == 150
    t = W.cl.get(f"/video/{W.id('next')}").text
    assert "Said before, happened after" in t and "150 (20 to 900)" in t and "why Hank missed it" in t and "by the database's own clock" in t
    t = W.cl.get(f"/channels/{W.ch(CT)}/lessons").text
    assert "Hank" in t and "150 (20 to 900)" in t and "Not shown to beat guessing" in t and "not connected to YouTube" in t
    assert "150 (20 to 900)" not in W.cl.get(f"/channels/{W.ch(BR)}/lessons").text                         # each channel keeps its own


def test_the_same_line_beside_the_video_counts_once_and_the_thumbnails_are_kept(W):
    at = W.t["done"]
    x = line("ep06-quinn", "Quinn Knew", slot=at.isoformat())
    (W.root / "ep06-quinn/prediction.json").write_text(json.dumps(x))
    W.write("predictions.jsonl", x)
    assert run(W, learning.sync)["predictions"] == 1
    pk = _q(W.dsn, "select evidence from prediction")[0]["evidence"]["package"]
    assert [t["name"] for t in pk["thumbnails"]] == ["THUMB_A.jpg", "THUMB_B.jpg"] and all(len(t["sha256"]) == 64 for t in pk["thumbnails"]) and pk["title"] == "Quinn Knew"


BAD = {"comparison as words": {"comparison": "higher than Quinn"}, "comparison as a list": {"comparison": ["x"]}, "a day in words": {"comparison": {"metric": "views", "day": "twenty", "expect": "higher"}},
       "a measure as a list": {"comparison": {"measure": ["views"], "expect": "higher"}}, "an unknown measure": {"comparison": {"measure": "vibes"}}, "against as a list": {"against": ["ep06-quinn"]}, "against as a number": {"against": 6},
       "a title as a list": {"title": ["Hank"]}, "a channel as a list": {"channel": [CT]}, "numbers as words": {"numbers": "many"}, "a figure as words": {"numbers": ["150"]}, "a huge figure": {"numbers": [{"metric": "views", "day": 7, "likely": 1e300}]},
       "the same figure twice": {"numbers": [{"metric": "views", "day": 7, "likely": 1}, {"metric": "views", "day": 7, "likely": 9}]}, "a broken character": {"promise": "\ud800"}, "a character that cannot be stored": {"promise": "a\x00b"},
       "a broken id": {"id": "\ud800"}, "an id as a number": {"id": 7}, "before and after as words": {"before_after": "x"}, "a slot in words": {"slot": "soon"}, "a slot without a zone": {"slot": "2027-01-03T04:40:00"},
       "a far day in the words": {"comparison": {"metric": "views at day 99999999999", "expect": "higher"}}, "an endless day in the words": {"comparison": {"metric": "views at day " + "9" * 5000, "expect": "higher"}}}


@pytest.mark.parametrize("bad", BAD.values(), ids=BAD)
def test_a_badly_shaped_line_is_refused_before_it_is_locked(W, bad):
    """A locked line can never be put right, so nothing that would break a page later may be locked."""
    W.write("predictions.jsonl", {**line(), **bad}, line("good", "Good", hours=90))
    r = run(W, learning.sync)
    assert r["predictions"] == 1 and len(r["problems"]) == 1 and not any(w in r["problems"][0] for w in ("Error", "Violation", "Traceback")), r
    for u in (f"/channels/{W.ch(CT)}/lessons", f"/video/{W.id('next')}", "/experiments", "/"):
        assert W.cl.get(u).status_code == 200, u
    assert run(W, learning.export) is True


def test_nesting_beyond_reason_is_one_bad_line(W):
    (W.win / "predictions.jsonl").write_text('{"id": "deep", "x": ' + "[" * 100000 + "]" * 100000 + "}\n" + json.dumps(line()) + "\n")
    (W.win / "trials.jsonl").write_text('{"id": "deep", "x": ' + "[" * 100000 + "]" * 100000 + "}\n")
    assert run(W, learning.sync)["predictions"] == 1 and W.cl.get(f"/channels/{W.ch(BR)}/lessons").status_code == 200 and W.cl.get("/calendar").status_code == 200


def test_only_the_prediction_in_force_for_the_same_video_can_be_replaced(W):
    both = [line(), line("other", "Other", hours=90)]
    W.write("predictions.jsonl", *both)
    run(W, learning.sync)
    W.write("predictions.jsonl", *both, line("third", "Third", hours=95, supersedes="ep09-hank@1"), line("other", "Other", hours=90, id="other@2"))
    r = run(W, learning.sync)
    assert r["predictions"] == 0 and "not the prediction in force for this video" in r["problems"][0] and "already has a prediction (other@1)" in r["problems"][1]      # no hedging with a second line
    run(W, lambda c: upload(c, CT, "Hank", "vidHANK00001"))
    W.write("predictions.jsonl", *both, line(id="ep09-hank@2", supersedes="ep09-hank@1"))
    assert "already out" in run(W, learning.sync)["late"][0]["why"] and len(_q(W.dsn, "select 1 from prediction")) == 2                      # once it is out, nothing replaces it


def test_a_removed_line_is_said_and_still_counts(W):
    both = [line(), line("other", "Other", hours=90)]
    W.write("predictions.jsonl", *both)
    run(W, learning.sync)
    W.write("predictions.jsonl", both[1])
    assert run(W, learning.sync)["problems"] == ["The prediction ep09-hank@1 is no longer in the file. What was locked stays and counts."]
    assert "no longer in the file" in W.cl.get(f"/channels/{W.ch(CT)}/lessons").text and len(_q(W.dsn, "select 1 from prediction")) == 2


def test_a_first_look_at_the_page_already_shows_new_predictions(W):
    W.write("predictions.jsonl", line())
    assert "150 (20 to 900)" in W.cl.get(f"/channels/{W.ch(CT)}/lessons").text


def test_an_old_upload_with_the_same_title_does_not_take_the_prediction(W):
    W.write("predictions.jsonl", line())
    run(W, learning.sync)
    assert run(W, lambda c: upload(c, CT, "Hank", "vidOLD000001", hours_ago=24 * 30)) is None
    planned, old = (_q(W.dsn, "select id from publication where " + w)[0]["id"] for w in ("production->>'slug' = 'ep09-hank'", "yt_video_id = 'vidOLD000001'"))
    r = W.cl.post("/api/v1/opportunity/publication.match", headers=H, json={"planned_id": str(planned), "upload_id": str(old)})
    assert r.status_code == 422 and "before the prediction was written" in r.json()["detail"]


def test_what_comes_too_late_is_listed_and_never_scored(W):
    W.write("predictions.jsonl", line("gone", "Gone", hours=-3), line("said", "Said", late=True), line("ep09-hank", "Hank", hours=-3))
    r = run(W, learning.sync)
    assert {x["slug"] for x in r["late"]} == {"gone", "said"} and r["predictions"] == 1          # Hank's slot in the plan is still to come: the plan's time counts
    assert "Too late to count" in W.cl.get(f"/channels/{W.ch(CT)}/lessons").text
    def out(c):
        ch = c.execute("select id from channel where name = %s", (CT,)).fetchone()["id"]
        c.execute("insert into publication (workspace_id, channel_id, yt_video_id, title, published_at, published_at_source, method, source, author_kind, author_ref) values (app_workspace(), %s, 'outAlready01', 'Is  OUT', now() - interval '1 hour', 'youtube_api', 'unknown', 'youtube_api', 'step', 't')", (ch,))
    run(W, out)
    W.write("predictions.jsonl", line("isout", "Is out"))
    assert "already out" in run(W, learning.sync)["late"][0]["why"]


def test_bad_lines_are_named_and_the_good_ones_go_on(W):
    (W.win / "predictions.jsonl").write_text("\n".join(["{broken", json.dumps(line("a1", "A", channel="Nobody")), json.dumps(line("a2", "B", numbers=[{"metric": "vibes", "day": 7, "likely": 1}])),
                                                       json.dumps(line("a3", "C", numbers=[{"metric": "click rate", "day": 7, "likely": 4, "low": 2, "high": 6, "range": "x"}])), json.dumps(line("a4", "D", numbers=[])),
                                                       json.dumps(line("a5", "E", numbers=[{"metric": "views", "day": 7, "likely": None, "why": "nothing like it yet"}])), '{"id": "half']))
    r = run(W, learning.sync)
    said = " ".join(r["problems"])
    assert r["predictions"] == 1 and len(r["problems"]) == 5 and all(w in said for w in ("Line 1 of predictions.jsonl", "no channel called Nobody", "'vibes'", "write 4% as 0.04", "no numbers"))
    assert _q(W.dsn, "select value from prediction")[0]["value"] is None                 # unknown is an answer; the half-written last line waits
    W.win.joinpath("predictions.jsonl").unlink()
    assert run(W, learning.sync)["problems"] == []                                             # no file yet is normal


def test_a_correction_is_a_new_line_and_the_old_one_stays(W):
    W.write("predictions.jsonl", line())
    run(W, learning.sync)
    one = line()
    W.write("predictions.jsonl", one)
    W.write("predictions.jsonl", one, line(id="ep09-hank@2", supersedes="ep09-hank@1", numbers=[{"metric": "views", "day": 28, "likely": 5}]))
    assert "must give every figure" in run(W, learning.sync)["problems"][-1]
    W.write("predictions.jsonl", line(), line(id="ep09-hank@2", supersedes="ep09-hank@1", reason="new thumbnail", numbers=[{"metric": "views", "day": 7, "low": 50, "likely": 300, "high": 1500, "range": "80% by judgement"}]))
    assert run(W, learning.sync)["predictions"] == 1
    r = _q(W.dsn, "select value, supersedes, correction_reason from prediction order by created_at")
    assert [x["value"] for x in r] == [150, 300] and r[1]["supersedes"] and r[1]["correction_reason"] == "new thumbnail"
    pid = _q(W.dsn, "select id from publication where production->>'slug' = 'ep09-hank'")[0]["id"]
    assert [x["predicted"] for x in run(W, lambda c: ledger.compare(c, pid))] == [300]


def upload(c, name, title, vid, hours_ago=0.0):
    """What analytics.discover_uploads does with one upload it did not know."""
    ch = c.execute("select id from channel where name = %s", (name,)).fetchone()["id"]
    at = c.execute("select clock_timestamp() - make_interval(secs => %s) as t", (hours_ago * 3600,)).fetchone()["t"]
    got = learning.join_upload(c, ch, vid, title, at)
    if got is None:
        c.execute("insert into publication (workspace_id, channel_id, yt_video_id, title, published_at, published_at_source, method, source, author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, 'youtube_api', 'unknown', 'youtube_api', 'step', 't')", (ch, vid, title, at))
    return got


def test_the_exact_title_joins_and_a_changed_one_waits_for_a_person(W):
    W.write("predictions.jsonl", line(), line("twin-a", "Twins", hours=90), line("twin-b", "Twins", hours=95), line("other", "The planned title", hours=80))
    run(W, learning.sync)
    assert run(W, lambda c: upload(c, CT, "  hAnk ", "vidHANK00001"))
    assert run(W, lambda c: upload(c, CT, "Twins", "vidTWIN00001")) is None                    # two planned videos with one title: neither
    assert run(W, lambda c: upload(c, CT, "The planned title!", "vidOTHER0001")) is None       # a near title is not the title
    assert run(W, lambda c: upload(c, BR, "Twins", "vidBENNY0001")) is None
    p = {r["yt_video_id"]: r for r in _q(W.dsn, "select * from publication where yt_video_id is not null")}
    assert p["vidHANK00001"]["production"]["slug"] == "ep09-hank" and p["vidHANK00001"]["tracking"] == "tracking" and p["vidHANK00001"]["published_at_source"] == "youtube_api"
    t = W.cl.get(f"/channels/{W.ch(CT)}/lessons").text
    assert t.count("Needs matching:") == 3 and "Needs matching: Hank" not in t
    planned = _q(W.dsn, "select id from publication where production->>'slug' = 'other'")[0]["id"]
    ask = lambda up: W.cl.post("/api/v1/opportunity/publication.match", headers=H, json={"planned_id": str(planned), "upload_id": str(up)})  # noqa: E731
    assert ask(p["vidBENNY0001"]["id"]).status_code == 422                                     # another channel's upload
    assert ask(p["vidOTHER0001"]["id"]).status_code == 200
    q = _q(W.dsn, "select * from publication where yt_video_id = 'vidOTHER0001'")
    assert len(q) == 1 and q[0]["id"] == planned and _q(W.dsn, "select production from publication where id = %s", p["vidOTHER0001"]["id"])[0]["production"]["joined_into"] == str(planned)
    assert _q(W.dsn, "select count(*) as n from audit_log where action = 'publication.joined'")[0]["n"] == 2


def test_a_prediction_read_after_the_real_upload_is_not_scored(W):
    W.write("predictions.jsonl", line())
    run(W, learning.sync)
    run(W, lambda c: upload(c, CT, "Hank", "vidHANK00001", hours_ago=2))                      # it had gone out two hours before CreatorOS read the line
    pid = _q(W.dsn, "select id from publication where yt_video_id = 'vidHANK00001'")[0]["id"]
    x = run(W, lambda c: learning.said_and_happened(c, pid))
    assert x["counts"] is False and x["judged"]["result"] == "not scored" and x["rows"][0]["counts"] is False
    assert run(W, learning.record)["ranges"] == 0 and "Too late to count" in W.cl.get(f"/video/{W.id('next')}").text


def test_predictions_stay_in_their_workspace_and_cannot_be_rewritten(W):
    W.write("predictions.jsonl", line())
    run(W, learning.sync)
    for sql in ("update prediction set value = 1", "delete from prediction"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            run(W, lambda c, q=sql: c.execute(q))
    with pytest.raises(psycopg.errors.UniqueViolation):                                          # the database itself refuses a second copy of a line
        run(W, lambda c: c.execute("insert into prediction (workspace_id, publication_id, metric, horizon_hours, kind, value, evidence, rule_version, author_kind, author_ref)"
                                   " select workspace_id, publication_id, metric, horizon_hours, kind, 1, evidence, rule_version, author_kind, author_ref from prediction"))


# -- a channel with figures -----------------------------------------------------------------------------

def day_rows(c, ch, vid, d, **m):
    for k, v in m.items():
        c.execute("insert into metric_value (workspace_id, channel_id, yt_video_id, grain, period_start, period_end, metric, value, provisional, source, author_kind, author_ref) values (app_workspace(), %s, %s, 'day', %s, %s, %s, %s, false, 'test', 'step', 't')", (ch, vid, d, d, k, v))


def window(c, ch, vid, dim, val, metric, v, d0):
    c.execute("insert into metric_value (workspace_id, channel_id, yt_video_id, grain, period_start, period_end, metric, dimension, dim_value, value, provisional, source, author_kind, author_ref) values (app_workspace(), %s, %s, 'window', %s, %s, %s, %s, %s, %s, false, 'test', 'step', 't')",
              (ch, vid, d0, d0, metric, dim, str(val), v))


def video(c, ch, n, *, age, shown, clicks, views=None, open_=0.7, late=0.5, slug=None, home=None, curve=True, title=None):
    """One video `age` settled days old. shown and clicks: totals for the first 7 days, or one number for each day."""
    vid, d0 = f"dxVid{n:06d}", youtube.today_pt() - dt.timedelta(days=age + analytics.PROVISIONAL_DAYS - 1)
    at = dt.datetime.combine(d0, dt.time(20), UTC)
    pid = c.execute("insert into publication (workspace_id, channel_id, yt_video_id, title, published_at, published_at_source, method, production, source, author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, 'youtube_api', 'manual', %s, 'youtube_api', 'step', 't') returning id",
                    (ch, vid, title or f"Video {n}", at, json.dumps({"slug": slug} if slug else {}))).fetchone()["id"]
    each = lambda t, i: t[i] if isinstance(t, list) else t / 7  # noqa: E731
    views = views if views is not None else sum(clicks) if isinstance(clicks, list) else clicks
    for i in range(min(age, 28)):
        s, k = (each(shown, i), each(clicks, i)) if i < 7 else (0, 0)
        day_rows(c, ch, vid, d0 + dt.timedelta(days=i), **{ledger.REACH: s, ledger.CTR: k / s if s else 0, "views": views / 7 if i < 7 else 0, "estimatedMinutesWatched": views / 7 * 4 if i < 7 else 0,
                                                           "averageViewDuration": 240 if i < 7 else 0, "averageViewPercentage": 30 if i < 7 else 0})
    if curve:                                          # 800 seconds long: 30 s is at 0.0375
        for r in range(1, 101):
            x = r / 100
            y = 1 - (1 - open_) * min(1, x / 0.04) if x <= 0.04 else open_ - (open_ - late) * (x - 0.04) / 0.96
            window(c, ch, vid, "elapsedVideoTimeRatio", x, "audienceWatchRatio", y, d0)
    for src, (v, m) in (home or {}).items():
        window(c, ch, vid, "insightTrafficSourceType", src, "views", v, d0)
        window(c, ch, vid, "insightTrafficSourceType", src, "estimatedMinutesWatched", v * m, d0)
    return pid


@pytest.fixture
def D(conn, two_workspaces):
    w = two_workspaces[0]
    with db.tenant(conn, w["ws"]):
        yield type("D", (), {"c": conn, "ch": w["channels"][0], "ch2": w["channels"][1], "owner": ("person", str(w["owner"])), "ws": w["ws"]})


def five(D, rate=0.04, shown=5000, n=5, age=40, **kw):
    for k in range(n):
        video(D.c, D.ch, k, age=age + k, shown=shown * (0.8 + 0.1 * k), clicks=shown * (0.8 + 0.1 * k) * (rate + 0.001 * (k - 2)), **kw)


def whole(d):
    """What every answer carries, whatever it is."""
    assert d["code"] in diagnosis.CODES and len(d["rivals"]) >= 2 and d["change_first"] and d["wrong_if"] and dt.date.fromisoformat(d["review_on"]) and d["studio"]
    assert "score" not in json.dumps(d).lower() and (d["code"] in diagnosis.NO_FIX) == (not d["fix_allowed"])
    return d


# -- 5. the first weak step -----------------------------------------------------------------------------

CASES = json.loads((pathlib.Path(__file__).parent.parent / "phase17/evaluation/diagnosis_cases.json").read_text())["cases"]


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["id"])
def test_each_known_case_gets_its_known_answer(D, case):
    o = case["others"]
    five(D, rate=o.get("rate", 0.04), shown=o.get("shown", 5000), n=o["n"], views=o.get("views"), open_=o.get("open", 0.7), late=o.get("late", 0.5))
    v = case["video"]
    pid = video(D.c, D.ch, 99, age=v["age"], shown=v["shown"], clicks=v["clicks"], views=v.get("views"), open_=v.get("open", 0.7), late=v.get("late", 0.5))
    d = whole(diagnosis.diagnose(D.c, pid))
    assert d["code"] == case["expect"], (d["code"], d["why"], d["steps"])
    assert case["criticise"] == d["fix_allowed"]


def test_a_quarter_drop_is_what_same_must_rule_out():
    assert diagnosis.weigh(0.04, 500, [0.05] * 5)["verdict"] == "cannot tell" and diagnosis.weigh(0.008, 7700, [0.04] * 5)["verdict"] == "lower"
    assert diagnosis.weigh(0.045, 20000, [0.05] * 5)["verdict"] == "lower" and diagnosis.weigh(0.045, 20000, [0.05, 0.05, 0.05, 0.04])["verdict"] == "same"      # not at the edge
    assert diagnosis.weigh(0.049, 5000, [0.05] * 5)["verdict"] == "same" and diagnosis.weigh(0.08, 5000, [0.05] * 5)["verdict"] == "higher"


def test_missing_showings_are_never_read_as_none(D):
    five(D)
    pid = video(D.c, D.ch, 99, age=10, shown=5000, clicks=200)
    D.c.execute("delete from metric_value where yt_video_id = 'dxVid000099' and metric = %s and period_start = (select min(period_start) + 2 from metric_value where yt_video_id = 'dxVid000099')", (ledger.REACH,))
    d = whole(diagnosis.diagnose(D.c, pid))
    assert d["code"] == "NOT_ENOUGH_DATA" and "missing" in d["why"]
    # the day's file was really read and names no row for the video: it was not shown that day
    gap = D.c.execute("select min(period_start) + 2 as d from metric_value where yt_video_id = 'dxVid000099'").fetchone()["d"]
    j = D.c.execute("insert into reach_job (workspace_id, channel_id, report_type, google_job_id, author_kind, author_ref) values (app_workspace(), %s, 'channel_reach_basic_a1', 'x', 'step', 't') returning id", (D.ch,)).fetchone()["id"]
    st = dt.datetime.combine(gap, dt.time(0), youtube.PT)
    D.c.execute("insert into reach_report (workspace_id, reach_job_id, google_report_id, start_time, end_time, google_created, rows_stored, rows_skipped, file_bytes, data_lines, author_kind, author_ref) values (app_workspace(), %s, 'r', %s, %s, now(), 0, 0, 90, 0, 'step', 't')", (j, st, st + dt.timedelta(days=1)))
    assert diagnosis.diagnose(D.c, pid)["code"] != "NOT_ENOUGH_DATA"


def test_a_hit_is_never_told_to_mend_itself(D):
    """Found by the independent tester: wide reach lowers the click rate and loses people sooner, and that is not a fault."""
    five(D, views=100)
    for n, kw in enumerate((dict(shown=50000, clicks=1250), dict(shown=70000, clicks=2100), dict(shown=20000, clicks=400, views=3000), dict(shown=60000, clicks=2400, views=2400, open_=0.55, late=0.3), dict(shown=60000, clicks=2400, views=2400, late=0.12),
                            dict(shown=9000, clicks=230))):
        d = whole(diagnosis.diagnose(D.c, video(D.c, D.ch, 90 + n, age=10, **kw)))
        D.c.execute("delete from metric_value where yt_video_id = %s", (f"dxVid{90 + n:06d}",))
        assert not d["fix_allowed"] and d["code"] in ("EXPANSION", "NO_FAULT_FOUND"), (kw, d["code"], d["why"])


def test_a_barely_seen_video_is_never_criticised(D):
    five(D, views=3000)
    for n, kw in enumerate((dict(shown=105, clicks=0, views=3), dict(shown=140, clicks=1), dict(shown=490, clicks=5), dict(shown=5000, clicks=200, views=12, open_=0.3), dict(shown=900, clicks=2), dict(shown=105, clicks=12))):
        d = whole(diagnosis.diagnose(D.c, video(D.c, D.ch, 90 + n, age=10, **kw)))
        D.c.execute("delete from metric_value where yt_video_id = %s", (f"dxVid{90 + n:06d}",))
        assert d["code"] == "NOT_ENOUGH_DATA", (kw, d["code"], d["why"])


def test_reach_does_not_excuse_everything(D):
    five(D, views=200)
    go = lambda n, **kw: diagnosis.diagnose(D.c, video(D.c, D.ch, n, age=10, **kw))["code"]  # noqa: E731
    assert go(91, shown=5000, clicks=40, views=500) == "PACKAGE_OR_TOPIC"                      # usual reach, passed over; the views came some other way
    D.c.execute("delete from metric_value where yt_video_id = 'dxVid000091'")
    assert go(92, shown=11000, clicks=440, views=440, open_=0.1, late=0.05) == "OPENING_OR_PROMISE"      # twice the reach, but nearly everyone left at once


def test_shown_less_but_clicked_more_says_so(D):
    five(D)
    d = diagnosis.diagnose(D.c, video(D.c, D.ch, 99, age=10, shown=1500, clicks=120))
    assert d["code"] == "REACH_OR_TOPIC" and "clicked more than usual" in d["why"]


def test_other_channels_never_enter_the_comparison(D):
    for k in range(5):
        video(D.c, D.ch2, k, age=40 + k, shown=5000, clicks=200)
    pid = video(D.c, D.ch, 99, age=10, shown=5000, clicks=20)
    d = whole(diagnosis.diagnose(D.c, pid))
    assert d["code"] == "NOT_ENOUGH_DATA" and d["compared"] == 0 and "Only 0 other videos" in d["why"]


def test_click_rates_written_as_percent_are_read_right(D):
    five(D)
    pid = video(D.c, D.ch, 99, age=10, shown=7700, clicks=62)
    D.c.execute("update metric_value set value = value * 100 where metric = %s", (ledger.CTR,))
    assert ledger.actual(D.c, pid, ledger.CTR, 168)["value"] == pytest.approx(62 / 7700) and diagnosis.diagnose(D.c, pid)["code"] == "PACKAGE_OR_TOPIC"


def test_the_counting_change_is_said(D, monkeypatch):
    five(D)
    pid = video(D.c, D.ch, 99, age=10, shown=5000, clicks=200)
    cut = analytics.publish_day(D.c.execute("select published_at from publication where id = %s", (pid,)).fetchone()["published_at"]) - dt.timedelta(days=5)
    monkeypatch.setattr(diagnosis, "COUNTING", ((cut, "The counting changed"),))
    assert any("5 of the comparison videos went out on the other side" in n for n in diagnosis.diagnose(D.c, pid)["notes"])


def test_the_looks_run_once_each_when_their_day_comes(D):
    five(D, age=40)
    pid = video(D.c, D.ch, 99, age=8, shown=7700, clicks=62)
    assert ledger.review_due(D.c, D.ch) == 6 and ledger.review_due(D.c, D.ch) == 0
    k = diagnosis.kept(D.c, pid)
    assert len(k) == 1 and (k[0]["day"], k[0]["code"]) == (7, "PACKAGE_OR_TOPIC")
    D.c.execute("update publication set published_at = published_at - interval '25 days' where id = %s", (pid,))             # three weeks later
    D.c.execute("update metric_value set period_start = period_start - 25, period_end = period_end - 25 where yt_video_id = 'dxVid000099'")
    first = analytics.publish_day(D.c.execute("select published_at from publication where id = %s", (pid,)).fetchone()["published_at"])
    for i in range(8, 28):
        day_rows(D.c, D.ch, "dxVid000099", first + dt.timedelta(days=i), **{ledger.REACH: 10, ledger.CTR: 0, "views": 0, "estimatedMinutesWatched": 0})
    assert ledger.review_due(D.c, D.ch) == 1 and diagnosis.kept(D.c, pid)[0]["day"] == 28
    young = video(D.c, D.ch, 98, age=3, shown=700, clicks=20)
    assert ledger.review_due(D.c, D.ch) == 0 and diagnosis.kept(D.c, young) == []


# -- predictions against results ------------------------------------------------------------------------

def test_a_comparison_is_right_wrong_or_cannot_tell_with_both_figures(D):
    a = video(D.c, D.ch, 1, age=12, shown=7700, clicks=62, slug="low", title="Low")
    b = video(D.c, D.ch, 2, age=12, shown=6000, clicks=240, slug="high", title="High")
    p = lambda i: D.c.execute("select * from publication where id = %s", (i,)).fetchone()  # noqa: E731
    say = lambda against, expect, metric="click rate at similar showings", day=7: {"against": against, "comparison": {"metric": metric, "day": day, "expect": expect}}  # noqa: E731
    r = learning.judge(D.c, p(a), say("high", "lower than High"))
    assert r["result"] == "right" and "0.8% of 7,700" in r["why"] and "4.0% of 6,000" in r["why"] and "not proof" in r["why"]
    assert learning.judge(D.c, p(b), say("low", "lower than Low"))["result"] == "wrong"
    video(D.c, D.ch, 3, age=12, shown=300, clicks=11, slug="thin", title="Thin")
    assert learning.judge(D.c, p(b), say("thin", "higher"))["result"] == "cannot tell"                # 4.0% against 3.7% on 300: the ranges overlap
    assert learning.judge(D.c, p(b), say("low", "higher", day=28))["result"] == "waiting"
    assert learning.judge(D.c, p(b), say("nobody", "higher"))["result"] == "waiting"
    assert learning.judge(D.c, p(b), say(None, "higher"))["result"] == learning.judge(D.c, p(b), say("low", "about the same as Low"))["result"] == "a person must judge"
    assert learning.judge(D.c, p(b), say("low", "higher", metric="views at day 7", day=28))["result"] == "right"             # the day in the words wins
    r = learning.judge(D.c, p(b), say("low", "higher than Low and Thin"))
    assert r["result"] == "a person must judge" and "more than one thing" in r["why"]
    video(D.c, D.ch, 4, age=12, shown=100000, clicks=1000, slug="wide", title="Wide")
    assert "not similar showings" in learning.judge(D.c, p(b), say("wide", "higher than Wide"))["why"]


def test_a_hairs_breadth_is_not_a_lead(D):
    a = video(D.c, D.ch, 1, age=30, shown=5000, clicks=200, slug="a", home={"SUBSCRIBER": (101, 3.01)})
    video(D.c, D.ch, 2, age=30, shown=5000, clicks=200, slug="b", home={"SUBSCRIBER": (100, 3.00)})
    video(D.c, D.ch, 3, age=30, shown=5000, clicks=200, slug="c", home={"SUBSCRIBER": (200, 2.0)})
    p = D.c.execute("select * from publication where id = %s", (a,)).fetchone()
    assert learning.judge(D.c, p, {"against": "b", "comparison": {"measure": "home_minutes", "day": 28, "expect": "higher than B"}})["result"] == "cannot tell"
    r = learning.pairs(D.c, D.ch, {"first": ["a"], "second": ["b", "c"], "measure": "home_minutes", "day": 28})
    assert (r["ahead"], r["level"], r["pairs"]) == (1, 1, 2)


def test_home_viewers_are_only_set_beside_home_viewers(D):
    a = video(D.c, D.ch, 1, age=30, shown=5000, clicks=200, slug="a", title="A", home={"SUBSCRIBER": (150, 2.0), "RELATED_VIDEO": (900, 9.0)})
    video(D.c, D.ch, 2, age=30, shown=5000, clicks=200, slug="b", title="B", home={"SUBSCRIBER": (400, 3.5), "RELATED_VIDEO": (10, 1.0)})
    p = D.c.execute("select * from publication where id = %s", (a,)).fetchone()
    say = lambda m: {"against": "b", "comparison": {"metric": m, "day": 28, "expect": "lower than B"}}  # noqa: E731
    r = learning.judge(D.c, p, say("minutes per view from Home, same channel"))
    assert r["result"] == "right" and "2.0 minutes from 150 views" in r["why"]
    r = learning.judge(D.c, p, say("minutes per view from Suggested"))
    assert r["result"] == "cannot tell" and "100 are needed" in r["why"]


def test_day_seven_views_are_known_even_when_the_pc_was_off(D):
    a = video(D.c, D.ch, 1, age=12, shown=5000, clicks=200)
    x = ledger.actual(D.c, a, "views", 168)
    assert x["value"] == pytest.approx(200) and "first 7 days" in x["calculated"]
    assert ledger.actual(D.c, a, "views", 48)["value"] is None                                   # two days are too rough for that


# -- 6. tests and lessons --------------------------------------------------------------------------------

def test_a_test_of_two_groups_fixes_its_marks_first_and_is_worked_out_by_the_code(D):
    grp = {"first": ["a1", "a2"], "second": ["b1", "b2"], "measure": "home_minutes", "day": 28, "first_name": "Scene first", "second_name": "Rules first"}
    args = dict(actor=D.owner, name="Scene first", hypothesis="Showing the promised scene first holds Home viewers", reason="our rules builds hold the proof back", changing="where the promised scene is",
                channel_id=D.ch, min_observations=4, observation_days=28, start_condition="uploaded by a person", end_condition="28 settled days each", predicted_outcome="success", prediction_basis="doc 13")
    ok = {"success": {"metric": trials.PAIRS, "op": ">=", "value": 3, "basis": "more than half"}, "failure": {"metric": trials.PAIRS, "op": "<=", "value": 2, "basis": "half or fewer"}}
    with pytest.raises(OpportunityError, match="two named groups"):
        trials.create(D.c, **args, **ok)
    tid = trials.create(D.c, **args, **ok, packaging={"groups": grp})
    trials.submit(D.c, tid, actor=D.owner)
    trials.approve(D.c, tid, actor=D.owner)
    trials.start(D.c, tid, actor=D.owner)
    for n, (slug, m) in enumerate((("a1", 4.0), ("a2", 3.0), ("b1", 2.0))):
        video(D.c, D.ch, n, age=30, shown=5000, clicks=200, slug=slug, home={"SUBSCRIBER": (200, m)})
    with pytest.raises(OpportunityError, match="3 of 4 videos have their figures.*b2"):
        trials.settle(D.c, tid, actor=D.owner)
    video(D.c, D.ch, 9, age=30, shown=5000, clicks=200, slug="b2", home={"SUBSCRIBER": (200, 3.5)})
    r = trials.settle(D.c, tid, actor=D.owner)
    assert r["outcome"] == "success" and r["observed"]["ahead"] == 3 and r["observed"]["pairs"] == 4 and r["confidence"] == "low"
    t = trials.get(D.c, tid)
    assert "ahead in 3 of 4 pairs" in t["interpretation"] and "not a proof" in t["interpretation"]
    # what it may teach: one test is never "confirmed", and every field is asked for
    say = dict(actor=D.owner, statement="Videos that opened on the promised scene held Home viewers longer", factor="format", scope="this_channel", trial_ids=[tid])
    with pytest.raises(OpportunityError, match="at most tentative"):
        lessons.propose(D.c, **say, kind="confirmed", detail=told())
    for miss, word in (({"alternatives": ["only one other"]}, "two other explanations"), ({"alternatives": ["the same one", "The same one"]}, "two other explanations"), ({"recheck_by": None}, "date to check"),
                       ({"use": ""}, "next build does"), ({"sample": ""}, "how many videos"), ({"format": ""}, "kind of video"), ({"recheck_how": ""}, "retire it"),
                       ({"recheck_by": (clock.today() + dt.timedelta(days=200)).isoformat()}, "within the next 90"), ({"recheck_by": clock.today().isoformat()}, "within the next 90")):
        with pytest.raises(OpportunityError, match=word):
            lessons.propose(D.c, **say, kind="tentative", detail=told(**miss))
    with pytest.raises(OpportunityError, match="workspace-wide"):
        lessons.propose(D.c, **{**say, "scope": "workspace"}, kind="tentative", detail=told())
    lid = lessons.propose(D.c, **say, kind="tentative", detail=told())
    assert lessons.get(D.c, lid)["confidence"] == "low" and lessons.adopted_for(D.c, D.ch) == []                    # proposed: guides nothing
    lessons.submit(D.c, lid, actor=D.owner)
    lessons.review(D.c, lid, actor=D.owner, note="looked at the four figures")
    lessons.decide(D.c, lid, "approved", actor=D.owner)
    lessons.adopt(D.c, lid, actor=D.owner)
    assert [x["id"] for x in lessons.adopted_for(D.c, D.ch)] == [lid] and lessons.adopted_for(D.c, D.ch2) == []
    D.c.execute("update lesson_card set detail = detail || jsonb_build_object('recheck_by', %s::text) where id = %s", ((clock.today() - dt.timedelta(days=1)).isoformat(), lid))
    assert lessons.adopted_for(D.c, D.ch) == [] and lessons.get(D.c, lid)["status"] == "adopted" and lessons.out_of_date(lessons.get(D.c, lid))
    D.c.execute("update lesson_card set detail = '{}' where id = %s", (lid,))                                       # written before the date was asked for
    assert len(lessons.adopted_for(D.c, D.ch)) == 1


def done(D, name, a, b, channel=None):  # noqa: F811
    """A finished test of two groups, straight through."""
    g = {"first": a, "second": b, "measure": "home_minutes", "day": 28, "first_name": "One", "second_name": "Two"}
    tid = trials.create(D.c, actor=D.owner, name=name, hypothesis="The first group holds Home viewers longer", reason="made up for a test", changing="the opening", channel_id=channel or D.ch, packaging={"groups": g},
                        success={"metric": trials.PAIRS, "op": ">=", "value": 3, "basis": "more than half"}, failure={"metric": trials.PAIRS, "op": "<=", "value": 2, "basis": "half or fewer"}, min_observations=4, observation_days=28,
                        start_condition="uploaded by a person", end_condition="28 settled days each", predicted_outcome="unknown")
    for f in (trials.submit, trials.approve, trials.start):
        f(D.c, tid, actor=D.owner)
    assert trials.settle(D.c, tid, actor=D.owner)["outcome"] == "success"
    return tid


def test_one_test_or_two_over_the_same_videos_confirm_nothing(D):
    for n, (s, m) in enumerate((("a1", 4.0), ("a2", 4.1), ("b1", 2.0), ("b2", 2.1), ("c1", 4.0), ("c2", 4.2), ("d1", 2.0), ("d2", 2.2))):
        video(D.c, D.ch, n, age=30, shown=5000, clicks=200, slug=s, home={"SUBSCRIBER": (200, m)})
    t1, same, t2 = done(D, "First", ["a1", "a2"], ["b1", "b2"]), done(D, "Same videos", ["a1", "a2"], ["b1", "b2"]), done(D, "Second", ["c1", "c2"], ["d1", "d2"])
    say = dict(actor=D.owner, statement="Videos that opened on the promised scene held Home viewers longer", factor="format", kind="confirmed", scope="this_channel", detail=told())
    for ids, word in (([t1, t1], "at most tentative"), ([t1, t1, t1], "at most tentative"), ([t1, same], "share videos")):
        with pytest.raises(OpportunityError, match=word):
            lessons.propose(D.c, **say, trial_ids=ids)
    lid = lessons.propose(D.c, **say, trial_ids=[t1, t2])
    assert lessons.get(D.c, lid)["confidence"] == "medium"
    for scope in ("this_video", "this_channel"):                                              # a lesson stays where its test was
        with pytest.raises(OpportunityError, match="same channel"):
            lessons.propose(D.c, **{**say, "kind": "tentative", "scope": scope}, trial_ids=[t1], channel_id=D.ch2)
    v = lessons.propose(D.c, **{**say, "kind": "tentative", "scope": "this_video"}, trial_ids=[t1], channel_id=D.ch)
    for x in (lid, v):
        lessons.submit(D.c, x, actor=D.owner)
        lessons.review(D.c, x, actor=D.owner, note="looked at the figures")
        lessons.decide(D.c, x, "approved", actor=D.owner)
        lessons.adopt(D.c, x, actor=D.owner)
    assert [x["id"] for x in lessons.adopted_for(D.c, D.ch)] == [lid]                              # one about a single video guides no other
    D.c.execute("update lesson_card set detail = detail || jsonb_build_object('recheck_by', %s::text) where id = %s", ((clock.today() - dt.timedelta(days=1)).isoformat(), lid))
    assert lessons.adopted_for(D.c, D.ch) == []
    lessons.recheck(D.c, lid, actor=D.owner, note="three newer videos agree")
    assert [x["id"] for x in lessons.adopted_for(D.c, D.ch)] == [lid] and lessons.history(D.c, lid)[-1]["detail"]["note"] == "three newer videos agree"


def test_a_test_cannot_start_once_its_answer_is_in(W):
    def figures(c):
        ch = c.execute("select id from channel where name = %s", (CT,)).fetchone()["id"]
        for n, (s, m) in enumerate((("a1", 4.0),)):                      # one of the four is enough
            video(c, ch, n, age=9, shown=5000, clicks=200, slug=s, home={"SUBSCRIBER": (200, m)})
    run(W, figures)
    W.write("trials.jsonl", TRIAL)
    r = W.cl.post("/api/v1/opportunity/trial.start_suggested", headers=H, json={"line_id": "scene-first", "sha": learning._sha(TRIAL)})
    assert r.status_code == 422 and "already in the figures" in r.json()["detail"] and _q(W.dsn, "select count(*) as n from trial")[0]["n"] == 0


def test_badly_shaped_suggestions_are_named_and_no_page_falls(W):
    g = TRIAL["groups"]
    W.write("trials.jsonl", *({**TRIAL, "id": f"t{n}", **x} for n, x in enumerate(({"groups": {**g, "first": [["a1"], ["a2"]]}}, {"groups": {**g, "first": [1, 2]}}, {"groups": None}, {"groups": {**g, "measure": ["views"]}}, {"groups": {**g, "day": [28]}},
                                                                                {"held_constant": 5}, {"name": "\ud800"}, {"ahead_if": None}, {"ahead_if": "3"}))), TRIAL)
    W.write("lessons.jsonl", *({"id": f"l{n}", "channel": CT, "statement": "x" * 20, "trials": ["scene-first"], "detail": told(), **x} for n, x in enumerate(({"detail": "words"}, {"detail": ["x"]}, {"trials": 5}, {"detail": {"alternatives": 5}}, {"statement": "\ud800"}))))
    for u in (f"/channels/{W.ch(CT)}/lessons", "/experiments", f"/channels/{W.ch(BR)}/lessons"):
        r = W.cl.get(u)
        assert r.status_code == 200, u
    t = W.cl.get("/experiments").text
    assert t.count("Start this test") >= 1 and t.count("cannot be used") + t.count("could not be read") == 14


def test_an_export_that_fails_costs_nothing_else(W, monkeypatch):
    monkeypatch.setattr(learning, "export", lambda *a, **k: 1 / 0)
    out = postplan.tick(W.dsn, store=W.store)
    assert out["files_read"] is not None and out[str(W.ws)]["controls"] is not None


TRIAL = {"id": "scene-first", "channel": CT, "name": "Scene first", "hypothesis": "Showing the promised scene first holds Home viewers longer", "reason": "three finished videos hold the promised part back",
         "changing": "where the promised scene comes", "held_constant": ["voice", "length"], "groups": {"first": ["a1", "a2"], "second": ["b1", "b2"], "measure": "home_minutes", "day": 28, "first_name": "Scene first", "second_name": "Rules first"},
         "ahead_if": 3, "dropped_if": 2, "basis": "more than half of four pairs", "predicted": "success", "prediction_basis": "doc 13"}


def test_the_whole_loop_through_the_pages(W):
    """Suggested by a file, taken up by the owner, worked out, taught, approved, used, and told to the next build."""
    W.write("trials.jsonl", TRIAL, {**TRIAL, "id": "bad", "groups": {"first": ["a1"], "second": ["a1"], "measure": "vibes", "day": 1}})
    post = lambda a, **b: W.cl.post(f"/api/v1/opportunity/{a}", headers=H, json=b)  # noqa: E731
    page = f"/channels/{W.ch(CT)}/lessons"
    t = W.cl.get(page).text
    assert "Suggested by Claude" in t and "Start this test" in t and "The test bad cannot be used" in t and "Start this test" not in W.cl.get(f"/channels/{W.ch(BR)}/lessons").text
    assert _q(W.dsn, "select count(*) as n from trial")[0]["n"] == 0                                     # a file alone makes no record
    sha = learning._sha(TRIAL)
    assert "changed since you opened" in post("trial.start_suggested", line_id="scene-first", sha="x").json()["detail"]
    r = post("trial.start_suggested", line_id="scene-first", sha=sha)
    assert r.status_code == 200, r.text
    tid = r.json()["id"]
    assert post("trial.start_suggested", line_id="scene-first", sha=sha).status_code == 422                          # once
    t = W.cl.get(f"/experiments/{tid}").text
    assert "Work out the result" in t and "Waiting: CreatorOS has not seen it on YouTube" in t and "0 of the 0 pairs" in t
    assert "0 of 4 videos" in post("trial.settle", trial_id=tid).json()["detail"]

    def figures(c):
        ch = c.execute("select id from channel where name = %s", (CT,)).fetchone()["id"]
        for n, (s, m) in enumerate((("a1", 4.0), ("a2", 3.0), ("b1", 2.0), ("b2", 3.5))):
            video(c, ch, n, age=30, shown=5000, clicks=200, slug=s, home={"SUBSCRIBER": (200, m)})
    run(W, figures)
    assert post("trial.settle", trial_id=tid).json()["outcome"] == "success"
    lesson = {"id": "L1", "channel": CT, "statement": "Videos that opened on the promised scene held Home viewers longer", "factor": "format", "kind": "tentative", "trials": ["scene-first"], "detail": told()}
    W.write("lessons.jsonl", lesson, {**lesson, "id": "L2", "trials": ["never-run"]}, {**lesson, "id": "L3", "kind": "confirmed"})
    assert "never started here" in post("lesson.add_suggested", line_id="L2", sha=learning._sha({**lesson, "id": "L2", "trials": ["never-run"]})).json()["detail"]
    assert "at most tentative" in post("lesson.add_suggested", line_id="L3", sha=learning._sha({**lesson, "id": "L3", "kind": "confirmed"})).json()["detail"]
    lid = post("lesson.add_suggested", line_id="L1", sha=learning._sha(lesson)).json()["id"]
    t = W.cl.get(page).text
    assert "I checked the evidence" in t and "the season helped both" in t and "2 videos, 9,000 views" in t and "Check again by" in t
    assert post("lesson.decide", lesson_id=lid, decision="approved").status_code == 422                               # not before the evidence was looked at
    for a, kw in (("lesson.review", {"note": "I looked at all four"}), ("lesson.decide", {"decision": "approved"}), ("lesson.adopt", {})):
        assert post(a, lesson_id=lid, **kw).status_code == 200
    assert "In use" in W.cl.get(page).text and run(W, learning.export) is True and run(W, learning.export) is False
    x = json.loads((W.ctl / "learning.json").read_text())["channels"]
    assert x[CT]["lessons"][0]["use"] == "pick the next lighthouse topic first" and x[CT]["tests"][0]["outcome"] == "success" and x[BR]["lessons"] == []


def test_a_videos_page_and_analytics_show_what_is_known_and_say_what_is_not(W):
    t = W.cl.get(f"/video/{W.id('next')}").text
    assert "Said before, happened after" not in t and "Where it was weak" not in t                    # nothing known, nothing shown

    def figures(c):
        ch = c.execute("select id from channel where name = %s", (CT,)).fetchone()["id"]
        for n in range(4):
            video(c, ch, n, age=40 + n, shown=5000, clicks=200)
        p = video(c, ch, 9, age=10, shown=7700, clicks=62, slug="ep09-hank", title="Hank", home={"RELATED_VIDEO": (40, 8.0), "SUBSCRIBER": (22, 2.0)})
        window(c, ch, "dxVid000009", analytics.SENDERS, "ZZZZZZZZZZZ", "views", 31, clock.today())
        ledger.review_due(c, ch)
        return p
    run(W, figures)
    a, b = W.cl.get(f"/video/{W.id('next')}").text, W.cl.get(f"/channels/{W.ch(CT)}/analytics").text
    for t in (a, b):
        assert "People saw it and passed" in t and "62 clicks" in t and "Home and subscriptions feed" in t and "https://www.youtube.com/watch?v=ZZZZZZZZZZZ" in t and "78%" in t and "Read this in Studio" in t
    assert "Who sent the viewers" not in W.cl.get(f"/channels/{W.ch(BR)}/analytics").text


def test_the_checkers_blind_read_is_shown_as_it_was_written(W):
    f = W.root / "ep06-quinn/review.json"
    x = json.loads(f.read_text())
    x["reviews"][1] |= {"findings": ["Blind read: I saw a man in a blue shirt. I could not name him.", "Pair: A over B, because the tape can be seen.", "The title is 51 characters"], "at": clock.now().isoformat()}
    f.write_text(json.dumps(x))
    t = W.cl.get(f"/video/{W.id('done')}").text
    assert "What a reader saw who knew nothing" in t and "I could not name him." in t and "Pair: A over B" in t and "The title is 51 characters" not in t


def test_the_deadlines_and_the_figures_of_one_bad_video_do_not_stop_a_fetch(conn, ws, g, app_g, monkeypatch):  # noqa: F811
    connect(conn, ws, g, app_g)
    _seed(g, youtube.today_pt() - dt.timedelta(days=6))
    monkeypatch.setattr(diagnosis, "diagnose", lambda *a, **k: 1 / 0)
    with db.tenant(conn, ws["ws"]):
        assert analytics.ingest_channel(conn, app_g, _api(conn, g), ws["ct"])["status"] == "done"
        assert conn.execute("select count(*) as n from autopsy").fetchone()["n"] == 0


def test_the_migration_adds_and_changes_nothing_old(dsn):
    sql = (pathlib.Path(db.__file__).parent / "migrations/0024_learning.sql").read_text().lower()
    words = "\n".join(x.split("--")[0] for x in sql.splitlines())
    assert not any(w in words for w in ("drop table", "drop column", "delete ", "update ", "truncate"))
    assert words.count("drop constraint") == 1 and "'person', 'control_room', 'youtube_api', 'prediction_file'" in words      # one list of words, widened


__all__ = ["OWN", "episode", "launch", "morning", "postplan"]
