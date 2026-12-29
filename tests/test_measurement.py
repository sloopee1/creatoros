"""Phase 2 measurement loop, against the stand-in Google in fake_google.py (mocked, not the real APIs)."""
import base64
import datetime as dt
import os
import urllib.parse
import uuid

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient

from creatoros import (analytics, api, audit, auth, competitors, db, importer, launch, ledger, policy, retention,
                       youtube)
from tests.fake_google import READ, FakeGoogle
from tests.test_import import SNAPSHOT
from tests.test_signin import CLIENT, ISSUER, SECRET, FakeIdP, sign_in

UTC = dt.timezone.utc
EP02 = "3GSy8jHwdfU"


@pytest.fixture(autouse=True)
def token_key(monkeypatch):
    monkeypatch.setenv("CREATOROS_TOKEN_KEY", base64.b64encode(os.urandom(32)).decode())


@pytest.fixture()
def g():
    return FakeGoogle()


@pytest.fixture()
def app_g(g):
    return youtube.OAuthApp("cid", "csecret", "http://testserver/youtube/callback", SECRET, g.client())


@pytest.fixture()
def ws(conn, two_workspaces):
    a = two_workspaces[0]
    importer.import_control_room(conn, a["ws"], SNAPSHOT, actor="t")
    with db.tenant(conn, a["ws"]):
        ct = conn.execute("select id from channel where source_key = 'ct'").fetchone()["id"]
        ledger.import_published_from_control_room(conn, actor="t")
    return {**a, "ct": ct, "user": {"user_id": a["owner"], "role": "owner"}, "b": two_workspaces[1]}


def consent(conn, ws):
    with db.tenant(conn, ws["ws"]):
        conn.execute("insert into consent_record (workspace_id, kind, action_class, user_id, author_kind, author_ref)"
                     " values (app_workspace(), 'grant', 'youtube.connect.read', %s, 'person', %s)",
                     (ws["owner"], str(ws["owner"])))


def connect(conn, ws, g, app_g):
    """Run the whole consent flow against the stand-in and return the grant."""
    consent(conn, ws)
    with db.tenant(conn, ws["ws"]):
        url = youtube.begin_connect(conn, app_g, user=ws["user"], channel_id=ws["ct"])
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
    st = youtube.read_state(app_g, q["state"])
    with db.tenant(conn, ws["ws"]):
        out = youtube.finish_connect(conn, app_g, state=st, code=g.code(), api=youtube.GoogleAPI(conn, g.client(), pause=0))
        assert "error" not in out, out
        return youtube.live_read_grant(conn, ws["ct"])


# -- connections ------------------------------------------------------------------------

def test_a_read_connection_needs_consent_and_asks_for_read_scopes_only(conn, ws, app_g):
    with pytest.raises(policy.PolicyDenied) as e:
        with db.tenant(conn, ws["ws"]):
            youtube.begin_connect(conn, app_g, user=ws["user"], channel_id=ws["ct"])
    assert e.value.decision.outcome == policy.NEEDS_APPROVAL
    with db.tenant(conn, ws["ws"]):
        assert conn.execute("select outcome from policy_decision where action = 'youtube.connect.read'").fetchone()["outcome"] == "needs_approval"
    consent(conn, ws)
    with db.tenant(conn, ws["ws"]):
        url = youtube.begin_connect(conn, app_g, user=ws["user"], channel_id=ws["ct"])
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
        assert set(q["scope"].split()) == set(READ.split())
        assert q["access_type"] == "offline" and q["code_challenge_method"] == "S256" and q["include_granted_scopes"] == "false"
        assert q["prompt"] == "select_account consent"   # one Gmail per channel: always ask which account
        # Publishing stays shut, and a non-owner cannot connect even with consent.
        ask = dict(actor_kind="person", actor_ref="t")
        assert policy.decide(conn, action="youtube.connect.publish", **ask, context={}).outcome == policy.DENY
        assert policy.decide(conn, action="youtube.connect.read", **ask, context={"scopes": sorted(policy.READ_SCOPES),
                                                                                    "role": "editor"}).outcome == policy.DENY
        assert policy.decide(conn, action="youtube.connect.read", **ask, context={
            "scopes": [*policy.READ_SCOPES, "https://www.googleapis.com/auth/youtube.upload"], "role": "owner"}).outcome == policy.DENY
        with pytest.raises(psycopg.errors.CheckViolation):  # the database refuses a write scope on a read grant
            with conn.transaction():
                conn.execute("insert into youtube_grant (workspace_id, channel_id, access, scopes, author_kind, author_ref)"
                             " values (app_workspace(), %s, 'read', %s, 'step', 't')",
                             (ws["ct"], ["https://www.googleapis.com/auth/youtube.upload"]))


def test_the_token_lifecycle(conn, ws, g, app_g):
    grant = connect(conn, ws, g, app_g)
    assert grant["status"] == "active" and grant["youtube_channel_id"] == g.channel
    with db.tenant(conn, ws["ws"]):
        raw = conn.execute("select token_ciphertext::text t from youtube_grant where id = %s", (grant["id"],)).fetchone()["t"]
        assert not any(t[5:].encode().hex() in raw for t in g.access | g.refresh)  # stored sealed, not in the clear
        assert conn.execute("select youtube_channel_id from channel where id = %s", (ws["ct"],)).fetchone()["youtube_channel_id"] == g.channel
        # Expired access token: refreshed transparently.
        conn.execute("update youtube_grant set access_expires_at = now() - interval '1 minute' where id = %s", (grant["id"],))
        grant = youtube.live_read_grant(conn, ws["ct"])
        tok = youtube.access_token(conn, app_g, grant)
        assert tok in g.access
        # A copied ciphertext does not open under another grant's id.
        with pytest.raises(Exception):
            youtube.unseal({**grant, "id": uuid.uuid4()})
    # Access withdrawn at Google: the next refresh fails, the grant pauses and the owner is told.
    g.refresh_ok = False
    with db.tenant(conn, ws["ws"]):
        conn.execute("update youtube_grant set access_expires_at = now() - interval '1 minute' where id = %s", (grant["id"],))
        res = analytics.ingest_channel(conn, app_g, youtube.GoogleAPI(conn, g.client(), pause=0), ws["ct"])
        assert res["status"] == "failed" and "again" in res["error"] if "error" in res else res["status"] == "failed"
        st = conn.execute("select status from youtube_grant where id = %s", (grant["id"],)).fetchone()["status"]
        assert st == "reauth_needed"
        assert conn.execute("select count(*) n from notification where kind = 'security' and title like '%%again%%'").fetchone()["n"] == 1
        # Disconnect: revoked at Google, tokens wiped, audited.
        out = youtube.revoke(conn, app_g, grant["id"], actor="t")
        row = conn.execute("select status, token_ciphertext from youtube_grant where id = %s", (grant["id"],)).fetchone()
        assert out["revoked_at_google"] and row["status"] == "revoked" and row["token_ciphertext"] is None
        assert audit.verify(conn)[0]


@pytest.mark.parametrize("problem", ["extra_scope", "no_refresh_token", "wrong_channel", "bad_code", "wrong_brand_channel"])
def test_bad_connections_are_refused_and_revoked_at_google(conn, ws, g, app_g, problem):
    consent(conn, ws)
    with db.tenant(conn, ws["ws"]):
        url = youtube.begin_connect(conn, app_g, user=ws["user"], channel_id=ws["ct"])
        if problem == "wrong_channel":
            conn.execute("update channel set youtube_channel_id = %s where id = %s", ("UC" + "z" * 22, ws["ct"]))
    st = youtube.read_state(app_g, dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))["state"])
    if problem == "extra_scope":
        g.granted_scope = READ + " https://www.googleapis.com/auth/youtube.upload"
    elif problem == "no_refresh_token":
        g.give_refresh = False
    elif problem == "wrong_brand_channel":
        # No channel id on record; the person picks another channel at Google's chooser. EP02 belongs elsewhere.
        g.owner_of = {EP02: "UC" + "r" * 22, "FrKhLFb9nUM": "UC" + "r" * 22}
    code = "not-a-code" if problem == "bad_code" else g.code()
    with db.tenant(conn, ws["ws"]):
        out = youtube.finish_connect(conn, app_g, state=st, code=code, api=youtube.GoogleAPI(conn, g.client(), pause=0))
    assert "error" in out
    with db.tenant(conn, ws["ws"]):
        assert youtube.live_read_grant(conn, ws["ct"]) is None
        assert conn.execute("select status from youtube_grant").fetchone()["status"] == "error"
    if problem in ("extra_scope", "wrong_channel", "wrong_brand_channel"):
        assert g.revoked  # the token Google issued was handed back at once
    with pytest.raises(youtube.YouTubeError):
        youtube.read_state(app_g, st and "x" + url[-20:])  # a forged state is refused


# -- ingestion --------------------------------------------------------------------------

def _seed(g, today):
    """Two published videos: EP02 (published 6 days ago) and one uploaded by hand, unknown to CreatorOS."""
    pub = dt.datetime.combine(today - dt.timedelta(days=6), dt.time(15, 0), UTC)
    g.add_video(EP02, "Quinn Was Right All Along", pub)
    g.add_video("handUpload1", "A video uploaded by hand", pub - dt.timedelta(days=2))
    for vid in (EP02, "handUpload1"):
        for k in range(9):
            d = (pub - dt.timedelta(days=2 if vid != EP02 else 0)).astimezone(youtube.PT).date() + dt.timedelta(days=k)
            if d > today:
                continue
            g.daily[(vid, d)] = {"views": 10 + k, "estimatedMinutesWatched": 30 + k, "averageViewDuration": 180.0,
                                 "averageViewPercentage": 31.5, "likes": 1, "comments": 0, "shares": 0,
                                 "subscribersGained": 1, "subscribersLost": 0, "videoThumbnailImpressions": 200 + k,
                                 "videoThumbnailImpressionsClickRate": 0.041}
        g.traffic[vid] = {"SUGGESTED": {"views": 40, "estimatedMinutesWatched": 120},
                          "BROWSE": {"views": 20, "estimatedMinutesWatched": 70}}
        g.retention[vid] = [(round(i / 100, 2), 1.0 - i / 150, 0.5) for i in range(1, 101)]
        g.geo[vid] = {"AU": {"views": 30, "estimatedMinutesWatched": 90}, "US": {"views": 25, "estimatedMinutesWatched": 80}}
    return pub


def _api(conn, g):
    return youtube.GoogleAPI(conn, g.client(), pause=0)


def test_ingestion_stores_reach_ctr_retention_and_breakdowns(conn, ws, g, app_g):
    connect(conn, ws, g, app_g)
    pub = _seed(g, youtube.today_pt())
    with db.tenant(conn, ws["ws"]):
        res = analytics.ingest_channel(conn, app_g, _api(conn, g), ws["ct"])
        assert res["status"] == "done" and res["errors"] == 0 and res["publications_found"] == 1, res
        got = {r["metric"] for r in conn.execute("select distinct metric from metric_value where yt_video_id = %s", (EP02,))}
        assert {"views", "estimatedMinutesWatched", "averageViewDuration", "averageViewPercentage",
                "audienceWatchRatio", "relativeRetentionPerformance"} <= got
        assert not any(m.startswith("videoThumbnail") for m in got)   # the real API does not serve these
        assert not any("videoThumbnail" in c[3].get("metrics", "") for c in g.calls)
        dims = {r["dimension"] for r in conn.execute("select distinct dimension from metric_value where yt_video_id = %s", (EP02,))}
        assert dims == {"", "insightTrafficSourceType", "elapsedVideoTimeRatio", "country", "settled_total"}
        assert conn.execute("select count(*) n from metric_value where yt_video_id = '' and grain = 'day'").fetchone()["n"] > 0
        # EP02 was recorded from the control room as manual with its schedule slot; YouTube's time replaces it, logged.
        p = conn.execute("select method, source, published_at, published_at_source, title from publication where"
                         " yt_video_id = %s", (EP02,)).fetchone()
        assert (p["method"], p["source"], p["published_at_source"]) == ("manual", "control_room", "youtube_api")
        assert p["published_at"] == pub and p["title"] == "Quinn Was Right All Along"
        assert conn.execute("select count(*) n from audit_log where action = 'publication.confirmed'").fetchone()["n"] == 1
        hand = conn.execute("select method, source from publication where yt_video_id = 'handUpload1'").fetchone()
        assert (hand["method"], hand["source"]) == ("unknown", "youtube_api")
        # The last three Pacific days are provisional; older ones are settled.
        prov = {r["period_start"]: r["provisional"] for r in conn.execute(
            "select period_start, provisional from metric_value where yt_video_id = %s and metric = 'views' and grain = 'day'", (EP02,))}
        assert all(v == (d > youtube.today_pt() - dt.timedelta(days=3)) for d, v in prov.items())


@pytest.mark.parametrize("case", ["no_views", "missing", "unchecked"])
def test_absent_days_are_told_apart_from_days_with_no_views(conn, ws, g, app_g, case):
    """YouTube's daily report leaves out days with no activity. CreatorOS checks YouTube's own total
    over the settled days before calling a video complete, and never fills a day in itself."""
    connect(conn, ws, g, app_g)
    _seed(g, youtube.today_pt())
    days = sorted(d for (v, d) in g.daily if v == EP02)
    gone = days[1:3]                                   # two settled days absent from the daily report
    if case == "no_views":
        for d in gone:
            del g.daily[(EP02, d)]                     # truly no views: YouTube's total agrees
    else:
        g.hidden = {(EP02, d) for d in gone}           # views happened, but the daily rows did not arrive
    if case == "unchecked":
        g.refuse = {"views_total"}                     # the total itself could not be fetched
    with db.tenant(conn, ws["ws"]):
        analytics.ingest_channel(conn, app_g, _api(conn, g), ws["ct"])
        v = next(x for x in analytics.freshness(conn, ws["ct"])["videos"] if x["yt_video_id"] == EP02)
        assert v["days_expected_settled"] == 4 and v["days_settled"] == 2 and v["days_absent"] == 2
        assert v["absent_days"] == case
        assert v["complete"] is (case == "no_views")
        # Nothing is written for the absent days: absent stays absent.
        assert conn.execute("select count(*) n from metric_value where yt_video_id = %s and grain = 'day' and"
                            " period_start = any(%s)", (EP02, gone)).fetchone()["n"] == 0


def test_reach_report_switch_on_import_and_off(conn, ws, g, app_g):
    """Impressions and CTR come from the Reporting API's daily files once a reach job is on the channel."""
    from creatoros import reach
    grant = connect(conn, ws, g, app_g)
    _seed(g, youtube.today_pt())
    d1, d2 = youtube.today_pt() - dt.timedelta(days=5), youtube.today_pt() - dt.timedelta(days=4)
    yd = lambda d: d.strftime("%Y%m%d")
    g.add_reach_file(d1, [(yd(d1), g.channel, EP02, 400, 0.031), (yd(d1), "UC" + "z" * 22, "otherVid", 9, 0.5)])
    g.add_reach_file(d2, [(yd(d2), g.channel, EP02, 120, 0.02)])
    with db.tenant(conn, ws["ws"]):
        with pytest.raises(reach.ReachError):
            reach.switch_on(conn, app_g, _api(conn, g), ws["ct"], user={**ws["user"], "role": "editor"})
        on = reach.switch_on(conn, app_g, _api(conn, g), ws["ct"], user=ws["user"])
        assert on["created_at_google"] is True and len(g.reach_jobs) == 1
        assert reach.switch_on(conn, app_g, _api(conn, g), ws["ct"], user=ws["user"])["status"] == "already on"
        assert len(g.reach_jobs) == 1
        # Only the reach job can be created or deleted; nothing else goes out as a non-GET.
        with pytest.raises(ValueError):
            _api(conn, g).reporting_job("POST", token="t", body={"reportTypeId": "channel_basic_a2", "name": "x"})
        res = analytics.ingest_channel(conn, app_g, _api(conn, g), ws["ct"])
        assert res["status"] == "done", res
        vals = {(r["period_start"], r["metric"]): (r["value"], r["source"]) for r in conn.execute(
            "select period_start, metric, value, source from metric_value where yt_video_id = %s and metric like"
            " 'videoThumbnail%%'", (EP02,))}
        assert vals[(d1, "videoThumbnailImpressions")] == (400, reach.SOURCE)
        assert vals[(d2, "videoThumbnailImpressionsClickRate")][0] == 0.02
        assert conn.execute("select count(*) n from metric_value where yt_video_id = 'otherVid'").fetchone()["n"] == 0
        assert conn.execute("select rows_skipped from reach_report where google_report_id = 'r1'").fetchone()["rows_skipped"] == 1
        # Each file is imported once; a regenerated file for the same day updates the figure with a revision.
        n = conn.execute("select count(*) n from reach_report").fetchone()["n"]
        g.add_reach_file(d2, [(yd(d2), g.channel, EP02, 150, 0.02)], created=dt.datetime.now(dt.timezone.utc))
        analytics.ingest_channel(conn, app_g, _api(conn, g), ws["ct"])
        assert conn.execute("select count(*) n from reach_report").fetchone()["n"] == n + 1
        assert conn.execute("select value from metric_value where yt_video_id = %s and metric = 'videoThumbnailImpressions'"
                            " and period_start = %s", (EP02, d2)).fetchone()["value"] == 150
        st = reach.status(conn, ws["ct"])
        assert st["on"] and st["files"] == 3
        off = reach.switch_off(conn, app_g, _api(conn, g), ws["ct"], user=ws["user"])
        assert off == {"status": "off", "deleted_at_google": True} and g.reach_jobs == {}
        acts = [r["action"] for r in conn.execute("select action from audit_log where action like 'youtube.reach.%%'"
                                                  " order by seq")]
        assert acts == ["youtube.reach.on", "youtube.reach.off"]


def test_reach_files_record_what_they_held_and_old_imports_are_checked_again(conn, ws, g, app_g):
    """An empty file, a file in an unknown format and a file imported before contents were recorded can be told apart."""
    from creatoros import reach
    connect(conn, ws, g, app_g)
    _seed(g, youtube.today_pt())
    yd = lambda d: d.strftime("%Y%m%d")
    d1, d2, d3 = (youtube.today_pt() - dt.timedelta(days=n) for n in (6, 5, 4))
    g.add_reach_file(d1, [(yd(d1), g.channel, EP02, 300, 0.04)])
    g.add_reach_file(d2, [])                                                       # YouTube sent no rows
    g.add_reach_file(d3, [(yd(d3), g.channel, EP02, 7, 0.1)], header="date,channel_id,video_id,impr,ctr")   # unknown columns
    with db.tenant(conn, ws["ws"]):
        reach.switch_on(conn, app_g, _api(conn, g), ws["ct"], user=ws["user"])
        analytics.ingest_channel(conn, app_g, _api(conn, g), ws["ct"])
        rows = {r["google_report_id"]: r for r in conn.execute("select * from reach_report")}
        assert (rows["r1"]["rows_stored"], rows["r1"]["data_lines"]) == (2, 1)
        assert (rows["r2"]["data_lines"], rows["r2"]["rows_stored"]) == (0, 0) and rows["r2"]["file_bytes"] > 0
        assert rows["r3"]["rows_unmatched"] == 1 and rows["r3"]["header"].endswith("impr,ctr")
        st = reach.status(conn, ws["ct"])
        assert (st["files_with_figures"], st["empty_files"], st["unrecognised_rows"], st["unchecked_files"]) == (1, 1, 1, 0)
        # files imported before the contents were recorded are downloaded again, and their figures stored
        conn.execute("update reach_report set file_bytes = null, rows_stored = 0 where google_report_id = 'r1'")
        conn.execute("delete from metric_value where metric like 'videoThumbnail%%'")
        assert reach.status(conn, ws["ct"])["unchecked_files"] == 1
        analytics.ingest_channel(conn, app_g, _api(conn, g), ws["ct"])
        assert conn.execute("select rows_stored, file_bytes from reach_report where google_report_id = 'r1'").fetchone()["rows_stored"] == 2
        assert conn.execute("select value from metric_value where metric = 'videoThumbnailImpressions' and period_start = %s",
                            (d1,)).fetchone()["value"] == 300
        assert conn.execute("select count(*) n from reach_report").fetchone()["n"] == 3      # checked again, not duplicated


def test_older_videos_keep_a_live_view_count_every_six_hours(conn, ws, g, app_g):
    connect(conn, ws, g, app_g)
    base = dt.datetime.now(UTC).replace(minute=10, second=0, microsecond=0) - dt.timedelta(hours=30)
    old_pub = base - dt.timedelta(days=20)
    g.add_video("vidOLDOLDOLD", "old video", old_pub)
    with db.tenant(conn, ws["ws"]):
        analytics.discover_uploads(analytics.Run(conn, ws["ct"], "t", "t"), _api(conn, g),
                                   youtube.access_token(conn, app_g, youtube.live_read_grant(conn, ws["ct"])), ws["ct"])
        taken = []
        for h in range(0, 30):
            t = base + dt.timedelta(hours=h)
            g.counters["vidOLDOLDOLD"] = {"viewCount": str(1000 + 10 * h)}
            if launch.snapshot(conn, app_g, _api(conn, g), ws["ct"], now=t)["inserted"]:
                taken.append(t.hour)
        assert taken and all(x % launch.LATER_EVERY_HOURS == 0 for x in taken)          # past its first week: every 6 h
        lv = {x["yt_video_id"]: x for x in launch.live_views(conn, ws["ct"])}["vidOLDOLDOLD"]
        assert lv["views"] == 1000 + 10 * max(h for h in range(30) if (base + dt.timedelta(hours=h)).hour % 6 == 0)
        assert lv["change_24h"] == 240 and len(lv["series"]) == len(taken)


def test_switching_on_reuses_a_reach_job_already_on_the_channel(conn, ws, g, app_g):
    from creatoros import reach
    connect(conn, ws, g, app_g)
    g.reach_jobs["jobOld"] = {"reportTypeId": "channel_reach_basic_a1", "name": "made elsewhere"}
    with db.tenant(conn, ws["ws"]):
        on = reach.switch_on(conn, app_g, _api(conn, g), ws["ct"], user=ws["user"])
        assert on["created_at_google"] is False and list(g.reach_jobs) == ["jobOld"]
        assert not any(c[0] == "POST" and c[1] == "youtubereporting.googleapis.com" for c in g.calls)


def test_repeat_ingestion_creates_no_duplicates_and_keeps_corrections(conn, ws, g, app_g):
    connect(conn, ws, g, app_g)
    _seed(g, youtube.today_pt())
    with db.tenant(conn, ws["ws"]):
        analytics.ingest_channel(conn, app_g, _api(conn, g), ws["ct"])
        n1 = conn.execute("select count(*) n from metric_value").fetchone()["n"]
        again = analytics.ingest_channel(conn, app_g, _api(conn, g), ws["ct"])
        assert (again["inserted"], again["updated"]) == (0, 0) and again["unchanged"] == n1
        assert conn.execute("select count(*) n from metric_value").fetchone()["n"] == n1
        # YouTube revises a recent day: updated in place, the old value kept.
        day = max(d for (v, d) in g.daily if v == EP02)
        g.daily[(EP02, day)]["views"] = 999
        third = analytics.ingest_channel(conn, app_g, _api(conn, g), ws["ct"])
        assert third["updated"] >= 1 and conn.execute("select count(*) n from metric_value").fetchone()["n"] == n1
        rev = conn.execute("select old_value, new_value from metric_revision r join metric_value m on m.id ="
                           " r.metric_value_id where m.yt_video_id = %s and m.metric = 'views' and m.yt_video_id <> ''"
                           " and m.grain = 'day'", (EP02,)).fetchall()
        assert any(r["new_value"] == 999 for r in rev)
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with conn.transaction():
                conn.execute("update metric_revision set new_value = 1")


def test_missing_metrics_partial_reports_errors_and_quota(conn, ws, g, app_g):
    connect(conn, ws, g, app_g)
    _seed(g, youtube.today_pt())
    day = min(d for (v, d) in g.daily if v == EP02)
    del g.daily[(EP02, day)]["likes"]          # YouTube left one figure out
    g.refuse = {"averageViewPercentage"}       # and refuses one metric for this report
    g.fail_5xx = 2                             # after two server errors
    with db.tenant(conn, ws["ws"]):
        res = analytics.ingest_channel(conn, app_g, _api(conn, g), ws["ct"])
        assert res["status"] == "partial" and "averageViewPercentage" in res["unavailable"]
        assert conn.execute("select count(*) n from metric_value where metric = 'likes' and yt_video_id = %s and"
                            " period_start = %s", (EP02, day)).fetchone()["n"] == 0   # absent, not zero
        assert conn.execute("select count(*) n from metric_value where metric = 'views'").fetchone()["n"] > 0
        assert conn.execute("select count(*) n from ingest_error where reason like '%%refused%%'").fetchone()["n"] >= 1
    g.quota_out = True
    with db.tenant(conn, ws["ws"]):
        res = analytics.ingest_channel(conn, app_g, _api(conn, g), ws["ct"])
        assert res["status"] == "failed" and "quota" in res["error"]
        assert conn.execute("select exhausted_at from quota_use where api = 'data'").fetchone()["exhausted_at"] is not None
        # Once marked used up, no further call is even attempted today.
        before = len(g.calls)
        assert analytics.ingest_channel(conn, app_g, _api(conn, g), ws["ct"])["status"] == "failed"
        assert len(g.calls) == before
        assert conn.execute("select units from quota_use where api = 'data'").fetchone()["units"] > 0


def test_a_database_interruption_mid_ingestion_leaves_nothing_half_written(conn, ws, g, app_g, monkeypatch):
    connect(conn, ws, g, app_g)
    _seed(g, youtube.today_pt())
    real, calls = analytics.store, {"n": 0}

    def dying(run, **kw):
        calls["n"] += 1
        if calls["n"] == 40:
            raise psycopg.OperationalError("server closed the connection unexpectedly")
        return real(run, **kw)
    monkeypatch.setattr(analytics, "store", dying)
    with pytest.raises(psycopg.OperationalError):
        with db.tenant(conn, ws["ws"]):
            analytics.ingest_channel(conn, app_g, _api(conn, g), ws["ct"])
    with db.tenant(conn, ws["ws"]):
        assert conn.execute("select count(*) n from metric_value").fetchone()["n"] == 0
    monkeypatch.setattr(analytics, "store", real)
    with db.tenant(conn, ws["ws"]):
        assert analytics.ingest_channel(conn, app_g, _api(conn, g), ws["ct"])["status"] == "done"


# -- launch curves ------------------------------------------------------------------------

def test_hourly_launch_curves_align_on_publish_time_and_compare_only_what_both_have(conn, ws, g, app_g):
    connect(conn, ws, g, app_g)
    now = dt.datetime.now(UTC).replace(minute=20, second=0, microsecond=0)
    a_pub, b_pub = now - dt.timedelta(hours=30, minutes=20), now - dt.timedelta(hours=10, minutes=50)
    for vid, pub in (("vidAAAAAAAA", a_pub), ("vidBBBBBBBB", b_pub)):
        g.add_video(vid, f"video {vid}", pub)
    with db.tenant(conn, ws["ws"]):
        analytics.discover_uploads(analytics.Run(conn, ws["ct"], "t", "t"), _api(conn, g),
                                   youtube.access_token(conn, app_g, youtube.live_read_grant(conn, ws["ct"])), ws["ct"])
        for h in range(0, 31):
            t = a_pub + dt.timedelta(hours=h, minutes=5)
            if t > now or h == 7:      # hour 7 was missed
                continue
            g.counters["vidAAAAAAAA"] = {"viewCount": str(10 * h), "likeCount": "1"}
            g.counters["vidBBBBBBBB"] = {"viewCount": str(25 * int(max(0, (t - b_pub).total_seconds() // 3600))), "likeCount": "0"}
            r = launch.snapshot(conn, app_g, _api(conn, g), ws["ct"], now=t)
            assert r["status"] == "done"
        assert launch.snapshot(conn, app_g, _api(conn, g), ws["ct"], now=t)["inserted"] == 0   # same hour twice: once
        a = launch.hourly_curve(conn, "vidAAAAAAAA")
        assert a["status"] == "gaps" and a["missing_hours"] == [7] and a["points"][0]["hour"] == 0
        cmp = launch.compare(conn, ["vidAAAAAAAA", "vidBBBBBBBB"])
        b_last = launch.hourly_curve(conn, "vidBBBBBBBB")["last_hour"]
        assert cmp["horizon_hours"] == b_last < a["last_hour"]          # only as far as the younger video
        assert 7 not in cmp["hours"] or 7 > b_last                       # a missed hour is skipped, not filled
        assert all(len(v) == len(cmp["hours"]) for v in cmp["series"].values())
        assert launch.compare(conn, ["vidAAAAAAAA", "nonexistent"])["status"] != "ok"


# -- publications and the ledger --------------------------------------------------------

def test_character_trial_ep02_is_recorded_as_manually_published(conn, ws):
    with db.tenant(conn, ws["ws"]):
        p = conn.execute("select p.*, v.source_key from publication p left join video v on v.id = p.video_id"
                         " where p.yt_video_id = %s", (EP02,)).fetchone()
        assert (p["method"], p["source"], p["tracking"], p["source_key"]) == ("manual", "control_room", "tracking", "ct-ep02")
        assert p["published_at"] == dt.datetime(2026, 12, 16, 2, 0, tzinfo=ledger.SYDNEY)
        assert p["published_at_source"] == "control_room_slot"
        assert conn.execute("select count(*) n from publication where method = 'manual'").fetchone()["n"] == 2
        assert ledger.import_published_from_control_room(conn, actor="t") == {"recorded": 0}   # repeat: nothing new
        pid = ledger.register_manual(conn, channel_id=ws["ct"], title="Uploaded in Studio", actor="t")
        assert conn.execute("select tracking from publication where id = %s", (pid,)).fetchone()["tracking"] == "awaiting_video_id"
        with pytest.raises(ValueError):
            ledger.register_manual(conn, channel_id=ws["ct"], title="x", actor="t",
                                   published_at=dt.datetime(2026, 12, 1, 9, 0))   # a time without a zone is refused


def test_predictions_come_before_publication_and_are_never_rewritten(conn, ws):
    with db.tenant(conn, ws["ws"]):
        pid = ledger.plan(conn, channel_id=ws["ct"], title="Next episode", actor="t")
        made = ledger.baseline_predictions(conn, pid)
        assert len(made) == len(ledger.DEFAULT_TARGETS)
        unknown = conn.execute("select value, evidence from prediction where publication_id = %s", (pid,)).fetchall()
        assert all(u["value"] is None and "unknown_because" in u["evidence"] for u in unknown)  # too little history: no guess
        est = ledger.predict(conn, pid, kind="person", metric="views", horizon_hours=48, value=150, actor="t")
        assert est["made_after_publication"] is False
        with pytest.raises(psycopg.errors.CheckViolation):     # a range must say what it is
            with conn.transaction():
                ledger.predict(conn, pid, kind="person", metric="views", horizon_hours=48, value=1, low=0, high=2, actor="t")
        conn.execute("update publication set published_at = now() - interval '1 minute', yt_video_id = 'pubNow00001'"
                     " where id = %s", (pid,))
        with pytest.raises(psycopg.errors.CheckViolation):     # too late for a new prediction
            with conn.transaction():
                ledger.predict(conn, pid, kind="person", metric="views", horizon_hours=48, value=500, actor="t")
        for sql in ("update prediction set value = 1", "delete from prediction"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                with conn.transaction():
                    conn.execute(sql)
        fix = ledger.predict(conn, pid, kind="person", metric="views", horizon_hours=48, value=140, actor="t",
                             supersedes=est["id"], correction_reason="typo: meant 140")
        assert fix["made_after_publication"] is True
        cur = [c for c in ledger.compare(conn, pid) if c["kind"] == "person"]
        assert len(cur) == 1 and cur[0]["predicted"] == 140 and cur[0]["made_after_publication"] is True
        # The original is still there, untouched.
        assert conn.execute("select value from prediction where id = %s", (est["id"],)).fetchone()["value"] == 150


def _history_channel(conn, ws, g, app_g, n_prior=4, target_ctr=0.02):
    """n earlier videos with settled data, then a target video, all with snapshots at 48 h and 7 settled days."""
    connect(conn, ws, g, app_g)
    today = youtube.today_pt()
    vids = []
    for i in range(n_prior + 1):
        pub = dt.datetime.combine(today - dt.timedelta(days=60 - 10 * i), dt.time(16, 0), UTC)
        vid = f"hist{i:07d}"
        g.add_video(vid, f"history {i}", pub)
        target = i == n_prior
        for k in range(8):
            d = pub.astimezone(youtube.PT).date() + dt.timedelta(days=k)
            g.daily[(vid, d)] = {"views": (5 if target else 20 + i) , "estimatedMinutesWatched": 60.0,
                                 "videoThumbnailImpressions": 400.0,
                                 "videoThumbnailImpressionsClickRate": target_ctr if target else 0.05 + i / 1000,
                                 "averageViewDuration": 150.0}
        g.traffic[vid] = {"SUGGESTED": {"views": 70, "estimatedMinutesWatched": 1}, "YT_SEARCH": {"views": 30, "estimatedMinutesWatched": 1}}
        g.retention[vid] = [(round(r / 100, 2), (0.35 if target else 0.7) * (1 - r / 200), 0.5) for r in range(1, 101)]
        vids.append((vid, pub, target))
    with db.tenant(conn, ws["ws"]):
        analytics.ingest_channel(conn, app_g, _api(conn, g), ws["ct"], start=today - dt.timedelta(days=70))
        # Impressions and CTR do not come from the Analytics API; stand in for a future reach-report import.
        run = analytics.Run(conn, ws["ct"], "analytics", "test-reach-import")
        for (vid, d), v in g.daily.items():
            for m in analytics.REACH_NOT_HERE:
                if m in v:
                    analytics.store(run, channel_id=ws["ct"], yt_video_id=vid, grain="day", start=d, end=d, metric=m, value=v[m])
        run.finish()
        for vid, pub, target in vids:
            conn.execute("insert into stat_snapshot (workspace_id, channel_id, yt_video_id, taken_at, hour_bucket, views,"
                         " source, author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, 'test', 'step', 't')",
                         (ws["ct"], vid, pub + dt.timedelta(hours=48, minutes=10), pub + dt.timedelta(hours=48),
                          12 if target else 100 + vid.__hash__() % 7))
        return [v for v in vids]


def test_baseline_predictions_compare_and_autopsy_with_evidence(conn, ws, g, app_g):
    vids = _history_channel(conn, ws, g, app_g)
    tvid, tpub, _ = vids[-1]
    with db.tenant(conn, ws["ws"]):
        pid = conn.execute("select id from publication where yt_video_id = %s", (tvid,)).fetchone()["id"]
        # A prediction made before the target went out (its publish time moved to the future for the moment).
        conn.execute("update publication set published_at = now() + interval '1 hour' where id = %s", (pid,))
        ledger.baseline_predictions(conn, pid)
        conn.execute("update publication set published_at = %s where id = %s", (tpub, pid))
        rows = ledger.compare(conn, pid)
        views48 = next(r for r in rows if r["metric"] == "views" and r["horizon_hours"] == 48)
        assert views48["predicted"] is not None and views48["low"] <= views48["predicted"] <= views48["high"]
        assert views48["status"] == "measured" and views48["actual"] == 12 and views48["within_range"] is False
        ctr = next(r for r in rows if r["metric"] == "videoThumbnailImpressionsClickRate")
        assert ctr["status"] == "measured" and abs(ctr["actual"] - 0.02) < 1e-9
        rep = ledger.autopsy(conn, pid)
        topics = {f["topic"]: f for f in rep["findings"]}
        assert {"prediction", "launch", "ctr", "retention", "traffic"} <= set(topics)
        assert "weak" in topics["launch"]["claim"]
        # the verdict is the diagnosis's, which weighs the sample; the fixed cut-offs and "lost most people" are gone (phase 17)
        dx = topics["diagnosis"]["evidence"][0]["diagnosis"]
        assert rep["findings"][0]["topic"] == "diagnosis" and dx["code"] == "PACKAGE_OR_TOPIC" and dx["compared"] == 4 and rep["rule_version"] == "autopsy-rules@2"
        assert "2.0% clicked" in topics["ctr"]["claim"] and "fit a true rate of" in topics["ctr"]["claim"] and topics["ctr"]["strength"] == "measured"
        assert "720 s" in topics["retention"]["claim"] and "the middle of 4 earlier videos" in topics["retention"]["claim"]
        assert not any(w in f["claim"] for f in rep["findings"] for w in ("lost most people", "likely limit", "well below"))
        assert all(f["evidence"] for f in rep["findings"])                 # every conclusion names its figures
        assert any("do not prove causes" in u for u in rep["uncertainties"]) and "not YouTube metrics" in rep["disclosure"]
        stored = conn.execute("select findings from autopsy where publication_id = %s order by created_at desc limit 1", (pid,)).fetchone()["findings"]
        assert len(stored) == len(rep["findings"])


def test_an_autopsy_with_little_history_says_so(conn, ws):
    with db.tenant(conn, ws["ws"]):
        pid = conn.execute("select id from publication where yt_video_id = %s", (EP02,)).fetchone()["id"]
        rep = ledger.autopsy(conn, pid)
    assert not any(f["topic"] in ("launch", "ctr") for f in rep["findings"])
    assert any("Publish time comes from control_room_slot" in u for u in rep["uncertainties"])


def test_nothing_in_measurement_uses_the_failed_description_model():
    import pathlib
    for mod in (analytics, launch, ledger, competitors, retention, youtube):
        src = pathlib.Path(mod.__file__).read_text().lower()
        assert "qwen" not in src and "describe_frame" not in src and "vlm" not in src


# -- competitors and retention ------------------------------------------------------------

@pytest.fixture()
def comp(conn, ws, g, monkeypatch):
    monkeypatch.setenv("CREATOROS_YT_API_KEY", g.api_key)
    cid_yt = "UC" + "k" * 22
    g.competitors[cid_yt] = {"title": "Rival Recaps", "subs": 120000,
                             "videos": [("rivalVid001", "Rival video", 54000, "2026-12-10T10:00:00Z")]}
    with db.tenant(conn, ws["ws"]):
        return competitors.track(conn, yt_channel_id=cid_yt, label="Rival Recaps", actor="t")


def test_competitor_figures_on_demand_and_observations_without_figures(conn, ws, g, comp):
    with db.tenant(conn, ws["ws"]):
        now = competitors.fetch_now(conn, comp, _api(conn, g))
        assert now["subscribers"] == 120000 and now["videos"][0]["views"] == 54000 and "views_per_day" in now["videos"][0]
        assert all(c[3].get("key") == g.api_key and c[0] == "GET" for c in g.calls if c[1] == "www.googleapis.com")
        assert len(competitors.readable_stats(conn, comp)) == 2
        competitors.observe(conn, comp, aspect="title", body="Leads with a question about the villain's motive", actor="t")
        competitors.observe(conn, comp, aspect="thumbnail", body="Red arrow, one face, three words", actor="t")
        for sneaky in ("This one got 54k views", "Strong video, 4.1% CTR", "subscribers 120,000", "outlier score 3x",
                       "1,200 views per day", "impressions: 40000"):
            with pytest.raises(competitors.ObservationRefused):
                competitors.observe(conn, comp, aspect="other", body=sneaky, actor="t")
            with pytest.raises(psycopg.errors.CheckViolation):   # the database refuses it too
                with conn.transaction():
                    conn.execute("insert into competitor_observation (workspace_id, competitor_id, aspect, body, author_kind,"
                                 " author_ref) values (app_workspace(), %s, 'other', %s, 'step', 't')", (comp, sneaky))
        with pytest.raises(psycopg.errors.CheckViolation):       # nothing can be kept past 29 days
            with conn.transaction():
                conn.execute("insert into competitor_stat (workspace_id, competitor_id, fetched_at, expires_at, payload,"
                             " author_kind, author_ref) values (app_workspace(), %s, now(), now() + interval '60 days', '{}',"
                             " 'step', 't')", (comp,))


def _plant_old(conn, ws, comp, n=1, days=31):
    with db.tenant(conn, ws["ws"]):
        for _ in range(n):
            sid = conn.execute("insert into competitor_stat (workspace_id, competitor_id, fetched_at, expires_at, payload,"
                               " author_kind, author_ref) values (app_workspace(), %s, now() - make_interval(days => %s),"
                               " now() - make_interval(days => %s - 29), '{\"statistics\": {\"viewCount\": \"9\"}}', 'step',"
                               " 't') returning id", (comp, days, days)).fetchone()["id"]
            conn.execute("insert into competitor_derived (workspace_id, competitor_stat_id, kind, value, expires_at,"
                         " author_kind, author_ref) values (app_workspace(), %s, 'views_per_day', 1, now(), 'step', 't')", (sid,))
        return sid


def test_a_planted_31_day_old_competitor_record_is_deleted_and_own_data_is_not(conn, ws, g, app_g, comp):
    connect(conn, ws, g, app_g)
    _seed(g, youtube.today_pt())
    with db.tenant(conn, ws["ws"]):
        analytics.ingest_channel(conn, app_g, _api(conn, g), ws["ct"])
        # Own-channel analytics far older than 30 days, under a live grant, must survive.
        conn.execute("insert into metric_value (workspace_id, channel_id, yt_video_id, grain, period_start, period_end,"
                     " metric, value, provisional, source, retrieved_at, author_kind, author_ref) values (app_workspace(),"
                     " %s, %s, 'day', '2025-01-01', '2025-01-01', 'views', 7, false, 'test', now() - interval '400 days',"
                     " 'step', 't')", (ws["ct"], EP02))
        own_before = conn.execute("select count(*) n from metric_value").fetchone()["n"]
        competitors.fetch_now(conn, comp, _api(conn, g))                      # fresh figures: must survive
        competitors.observe(conn, comp, aspect="format", body="Cold open on the verdict, then the case", actor="t")
    old = _plant_old(conn, ws, comp)
    with db.tenant(conn, ws["ws"]):
        assert all(s["id"] != old for s in competitors.readable_stats(conn, comp))   # unreadable even before deletion
    out = retention.run(conn, ws["ws"])
    assert out["verified"]["ok"] and out["counts"]["competitor_stat"] == 1 and out["counts"]["competitor_derived"] == 1
    with db.tenant(conn, ws["ws"]):
        assert conn.execute("select count(*) n from competitor_stat where id = %s", (old,)).fetchone()["n"] == 0
        assert conn.execute("select count(*) n from competitor_derived d join competitor_stat s on s.id ="
                            " d.competitor_stat_id where s.fetched_at < now() - interval '29 days'").fetchone()["n"] == 0
        assert conn.execute("select count(*) n from competitor_stat").fetchone()["n"] == 2          # fresh ones kept
        assert conn.execute("select count(*) n from competitor_observation").fetchone()["n"] == 1   # notes kept
        assert conn.execute("select count(*) n from metric_value").fetchone()["n"] == own_before    # own data intact
        assert conn.execute("select count(*) n from audit_log where action like 'retention.%%'").fetchone()["n"] >= 3
        assert conn.execute("select status from retention_run").fetchone()["status"] == "done"
    again = retention.run(conn, ws["ws"])                                     # a second run is harmless
    assert again["verified"]["ok"] and again["counts"].get("competitor_stat", 0) == 0


def test_an_interrupted_retention_run_finishes_on_the_next(conn, ws, comp):
    _plant_old(conn, ws, comp, n=1200)
    with pytest.raises(RuntimeError):
        retention.run(conn, ws["ws"], _crash_after=1)
    with db.tenant(conn, ws["ws"]):
        left = conn.execute("select count(*) n from competitor_stat where expires_at <= now()").fetchone()["n"]
        assert 0 < left < 1200                                    # the first batch was kept, the rest waits
        assert conn.execute("select status from retention_run").fetchone()["status"] == "failed"
    out = retention.run(conn, ws["ws"])
    assert out["verified"]["ok"] and out["verified"]["stale_stats"] == 0


def test_revoking_a_channel_deletes_its_authorized_data_at_the_next_run(conn, ws, g, app_g):
    grant = connect(conn, ws, g, app_g)
    _seed(g, youtube.today_pt())
    with db.tenant(conn, ws["ws"]):
        analytics.ingest_channel(conn, app_g, _api(conn, g), ws["ct"])
        other = conn.execute("select id from channel where source_key = 'ws'").fetchone()["id"]
        conn.execute("insert into metric_value (workspace_id, channel_id, grain, period_start, period_end, metric, value,"
                     " provisional, source, author_kind, author_ref) values (app_workspace(), %s, 'day', '2026-12-01',"
                     " '2026-12-01', 'views', 3, false, 'test', 'step', 't')", (other,))
        assert retention.run.__doc__
    assert retention.run(conn, ws["ws"])["counts"].get("revoked_channel_rows", 0) == 0     # live grant: kept
    with db.tenant(conn, ws["ws"]):
        youtube.revoke(conn, app_g, grant["id"], actor="t")
    out = retention.run(conn, ws["ws"])
    assert out["counts"]["revoked_channel_rows"] > 0 and out["verified"]["ok"]
    with db.tenant(conn, ws["ws"]):
        assert conn.execute("select count(*) n from metric_value where channel_id = %s", (ws["ct"],)).fetchone()["n"] == 0
        assert conn.execute("select count(*) n from metric_value where channel_id = %s", (other,)).fetchone()["n"] == 1
        assert conn.execute("select data_deleted_at from youtube_grant where id = %s", (grant["id"],)).fetchone()["data_deleted_at"]


def test_grants_not_confirmed_for_30_days_must_be_confirmed_again(conn, ws, g, app_g):
    grant = connect(conn, ws, g, app_g)
    with db.tenant(conn, ws["ws"]):
        conn.execute("update youtube_grant set last_authorized_at = now() - interval '31 days' where id = %s", (grant["id"],))
    assert retention.run(conn, ws["ws"])["counts"]["grants_needing_reauth"] == 1
    with db.tenant(conn, ws["ws"]):
        assert conn.execute("select status from youtube_grant where id = %s", (grant["id"],)).fetchone()["status"] == "reauth_needed"


# -- isolation and the API ------------------------------------------------------------------

def test_measurement_data_stays_inside_its_workspace_and_channel(conn, dsn, ws, g, app_g, comp):
    grant = connect(conn, ws, g, app_g)
    _seed(g, youtube.today_pt())
    with db.tenant(conn, ws["ws"]):
        analytics.ingest_channel(conn, app_g, _api(conn, g), ws["ct"])
        pid = conn.execute("select id from publication where yt_video_id = %s", (EP02,)).fetchone()["id"]
    b = ws["b"]
    with db.tenant(conn, b["ws"]):
        for t in ("metric_value", "publication", "prediction", "youtube_grant", "competitor", "competitor_stat", "stat_snapshot"):
            assert conn.execute(f"select count(*) n from {t}").fetchone()["n"] == 0, t
        assert youtube.live_read_grant(conn, ws["ct"]) is None
    idp = FakeIdP()
    prov = auth.Provider(ISSUER, CLIENT, "x", "http://testserver/auth/callback",
                         http=httpx.Client(transport=httpx.MockTransport(idp.handler)))
    app = api.create_app(dsn, provider=prov, session_secret=SECRET, cookie_secure=False, google=app_g, google_http=g.client())
    with TestClient(app, follow_redirects=False) as c:
        idp.email = ws["email"]
        sign_in(c, idp)
        assert c.get(f"/api/v1/measure/videos/{EP02}").json()["daily"]["days"]
        body = c.get(f"/api/v1/publications/{pid}").json()
        assert body["publication"]["method"] == "manual"
        grants = c.get("/api/v1/youtube/grants").json()["grants"]
        assert grants and all("token" not in k for g_ in grants for k in g_)          # tokens never leave the server
        page = c.get("/measure").text
        assert "Character Trial" in page and "Quinn Was Right All Along" in page and "ya29." not in page
        r = c.post(f"/api/v1/publications/{pid}/predictions", headers={"X-Requested-With": "CreatorOS"},
                   json={"metric": "views", "horizon_hours": 48, "value": 10})
        assert r.status_code == 409                                                    # published: too late
        assert c.post(f"/api/v1/competitors/{comp}/observations", headers={"X-Requested-With": "CreatorOS"},
                      json={"aspect": "title", "body": "got 54k views"}).status_code == 422
        # Someone from the other workspace sees none of it.
        c.cookies.clear()
        idp2 = FakeIdP()
        idp2.email = b["email"]
        prov.http = httpx.Client(transport=httpx.MockTransport(idp2.handler))
        prov._keys = None
        sign_in(c, idp2)
        assert c.get(f"/api/v1/publications/{pid}").status_code == 404
        assert c.get(f"/api/v1/measure/videos/{EP02}").status_code == 404
        assert c.get(f"/api/v1/competitors/{comp}").status_code == 404
        assert c.post(f"/api/v1/youtube/grants/{grant['id']}/revoke", headers={"X-Requested-With": "CreatorOS"}).status_code == 404
        assert "Quinn" not in c.get("/measure").text


def test_the_scheduled_retention_job_covers_every_workspace(conn, dsn, ws, comp):
    from creatoros import jobs
    _plant_old(conn, ws, comp)
    out = jobs.run_retention(dsn)
    assert out[str(ws["ws"])] is True and all(out.values())
    with db.tenant(conn, ws["ws"]):
        assert conn.execute("select count(*) n from competitor_stat where expires_at <= now()").fetchone()["n"] == 0
    import pathlib
    src = pathlib.Path(jobs.__file__).read_text()
    assert ("creatoros-daily-retention", jobs.daily_retention, "0 5 * * *", True) in jobs.SCHEDULES and "install_schedules" in src


# -- tests added after the Phase 2 mutation round (each pins one safeguard directly) ----------------

def test_publish_connections_are_refused_by_their_own_rule_not_only_by_default(conn, ws):
    with db.tenant(conn, ws["ws"]):
        d = policy.decide(conn, action="youtube.connect.publish", actor_kind="person", actor_ref="t", context={})
    assert d.outcome == policy.DENY and any(k.startswith("youtube.connect.publish") for k in d.rule_keys)
    assert "only the workspace owner" in d.reasons[0]       # Phase 6: its own rule, and still refused here


def test_the_ledger_uses_the_database_clock(conn, ws):
    with db.tenant(conn, ws["ws"]):
        pid = ledger.plan(conn, channel_id=ws["ct"], title="Clock check", actor="t")
        row = conn.execute("insert into prediction (workspace_id, publication_id, metric, horizon_hours, kind, value,"
                           " evidence, rule_version, author_kind, author_ref, created_at) values (app_workspace(), %s,"
                           " 'views', 48, 'person', 5, '{}', 'person', 'person', 't', '2020-01-01') returning created_at,"
                           " now() as db_now", (pid,)).fetchone()
    assert row["created_at"] == row["db_now"]     # a backdated prediction is stamped with the real time


def test_derived_competitor_figures_die_with_their_source_even_outside_the_job(conn, ws, comp):
    sid = _plant_old(conn, ws, comp, days=1)       # still inside its window
    with db.tenant(conn, ws["ws"]):
        conn.execute("delete from competitor_stat where id = %s", (sid,))
        assert conn.execute("select count(*) n from competitor_derived").fetchone()["n"] == 0


def test_the_retention_check_finds_leftovers(conn, ws, comp):
    _plant_old(conn, ws, comp)
    v = retention.verify(conn, ws["ws"])
    assert v["ok"] is False and v["stale_stats"] == 1 and v["stale_derived"] == 1


def test_own_data_under_a_paused_grant_is_kept(conn, ws, g, app_g):
    """Only a revocation triggers deletion. A grant that merely needs reconnecting keeps its data."""
    grant = connect(conn, ws, g, app_g)
    _seed(g, youtube.today_pt())
    with db.tenant(conn, ws["ws"]):
        analytics.ingest_channel(conn, app_g, _api(conn, g), ws["ct"])
        n = conn.execute("select count(*) n from metric_value").fetchone()["n"]
        conn.execute("update youtube_grant set status = 'reauth_needed' where id = %s", (grant["id"],))
    retention.run(conn, ws["ws"])
    with db.tenant(conn, ws["ws"]):
        assert conn.execute("select count(*) n from metric_value").fetchone()["n"] == n


def test_a_teammate_without_channel_access_cannot_see_its_measurement(conn, dsn, ws, g, app_g):
    connect(conn, ws, g, app_g)
    _seed(g, youtube.today_pt())
    vmail = f"viewer-{uuid.uuid4().hex[:6]}@example.test"
    with db.tenant(conn, ws["ws"]):
        analytics.ingest_channel(conn, app_g, _api(conn, g), ws["ct"])
        pid = conn.execute("select id from publication where yt_video_id = %s", (EP02,)).fetchone()["id"]
        vid = conn.execute("insert into user_account (workspace_id, email, display_name, author_kind, author_ref) values"
                           " (app_workspace(), %s, 'v', 'step', 't') returning id", (vmail,)).fetchone()["id"]
        conn.execute("insert into membership (workspace_id, user_id, role, author_kind, author_ref) values"
                     " (app_workspace(), %s, 'viewer', 'step', 't')", (vid,))
    idp = FakeIdP()
    idp.email = vmail
    prov = auth.Provider(ISSUER, CLIENT, "x", "http://testserver/auth/callback",
                         http=httpx.Client(transport=httpx.MockTransport(idp.handler)))
    with TestClient(api.create_app(dsn, provider=prov, session_secret=SECRET, cookie_secure=False, google=app_g,
                                   google_http=g.client()), follow_redirects=False) as c:
        sign_in(c, idp)
        assert c.get(f"/api/v1/publications/{pid}").status_code == 404
        assert c.get(f"/api/v1/measure/videos/{EP02}").status_code == 404
        assert c.get(f"/api/v1/measure/channels/{ws['ct']}").status_code == 404
        assert "Quinn" not in c.get("/measure").text
        assert c.post(f"/api/v1/channels/{ws['ct']}/youtube/connect", headers={"X-Requested-With": "CreatorOS"}).status_code == 404


def test_the_owner_records_and_withdraws_consent_through_the_api(conn, dsn, ws, g, app_g):
    idp = FakeIdP()
    idp.email = ws["email"]
    prov = auth.Provider(ISSUER, CLIENT, "x", "http://testserver/auth/callback",
                         http=httpx.Client(transport=httpx.MockTransport(idp.handler)))
    h = {"X-Requested-With": "CreatorOS"}
    with TestClient(api.create_app(dsn, provider=prov, session_secret=SECRET, cookie_secure=False, google=app_g,
                                   google_http=g.client()), follow_redirects=False) as c:
        sign_in(c, idp)
        assert c.post(f"/api/v1/channels/{ws['ct']}/youtube/connect", headers=h).json()["outcome"] == "needs_approval"
        assert c.post("/api/v1/consents/youtube-read", headers=h, json={"security_checklist_done": False}).status_code == 400
        assert c.post("/api/v1/consents/youtube-read", headers=h, json={"security_checklist_done": True}).status_code == 200
        url = c.post(f"/api/v1/channels/{ws['ct']}/youtube/connect", headers=h).json()["consent_url"]
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
        out = c.get("/youtube/callback", params={"state": q["state"], "code": g.code()})
        assert out.status_code == 200 and out.json()["youtube_channel_id"] == g.channel
        assert c.post("/api/v1/consents/youtube-read", headers=h, json={"security_checklist_done": True, "grant": False}).status_code == 200
        assert c.post(f"/api/v1/channels/{ws['ct']}/youtube/connect", headers=h).status_code == 403


def test_first_start_on_a_pc_creates_the_workspace_once(dsn):
    import psycopg as _pg
    from creatoros import local
    from creatoros.db.migrate import migrate
    from tests.conftest import ADMIN_DSN
    name = f"creatoros_local_{uuid.uuid4().hex[:6]}"
    with _pg.connect(ADMIN_DSN, autocommit=True) as a:
        a.execute(f'create database "{name}"')
    d = ADMIN_DSN.rpartition("/")[0] + "/" + name
    try:
        migrate(d)
        first = local.bootstrap(d, "owner@example.test", str(SNAPSHOT))
        assert "created workspace" in first and "2 published videos" in first
        assert "nothing to do" in local.bootstrap(d, "owner@example.test", str(SNAPSHOT))
    finally:
        with _pg.connect(ADMIN_DSN, autocommit=True) as a:
            a.execute(f'drop database "{name}" with (force)')


def test_the_dashboard_offers_consent_connect_and_fetch(conn, dsn, ws, g, app_g):
    idp = FakeIdP()
    idp.email = ws["email"]
    prov = auth.Provider(ISSUER, CLIENT, "x", "http://testserver/auth/callback",
                         http=httpx.Client(transport=httpx.MockTransport(idp.handler)))
    h = {"X-Requested-With": "CreatorOS"}
    with TestClient(api.create_app(dsn, provider=prov, session_secret=SECRET, cookie_secure=False, google=app_g,
                                   google_http=g.client()), follow_redirects=False) as c:
        sign_in(c, idp)
        assert "Morning" in c.get("/").text                    # the first page; the control room moved to its own address
        assert c.get("/control-room").headers["location"] == "/" and "itself runs correctly" in c.get("/system").text
        page = c.get("/measure").text
        assert "I have done the security checklist" in page and "Connect Character Trial to YouTube" in page
        assert "Connect YouTube (read-only)" not in page
        c.post("/api/v1/consents/youtube-read", headers=h, json={"security_checklist_done": True})
        url = c.post(f"/api/v1/channels/{ws['ct']}/youtube/connect", headers=h).json()["consent_url"]
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
        c.get("/youtube/callback", params={"state": q["state"], "code": g.code()})
        _seed(g, youtube.today_pt())
        out = c.post(f"/api/v1/measure/channels/{ws['ct']}/refresh", headers=h).json()
        assert out["analytics"]["status"] == "done" and out["snapshot"]["status"] == "done"
        page = c.get("/measure").text
        assert "Fetch now" in page and "Last fetch" in page and "security checklist" not in page


BROWSER = {"accept": "text/html,application/xhtml+xml"}


def _browser(dsn, ws, app_g, g):
    idp = FakeIdP()
    idp.email = ws["email"]
    prov = auth.Provider(ISSUER, CLIENT, "x", "http://testserver/auth/callback", http=httpx.Client(transport=httpx.MockTransport(idp.handler)))
    return idp, TestClient(api.create_app(dsn, provider=prov, session_secret=SECRET, cookie_secure=False, google=app_g, google_http=g.client()), follow_redirects=False)


def _state(c, ws):
    h = {"X-Requested-With": "CreatorOS"}
    c.post("/api/v1/consents/youtube-read", headers=h, json={"security_checklist_done": True})
    url = c.post(f"/api/v1/channels/{ws['ct']}/youtube/connect", headers=h).json()["consent_url"]
    return dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))["state"]


def _plain(r, *has):
    assert r.headers["content-type"].startswith("text/html") and "<main" in r.text
    for x in has:
        assert x in r.text, x
    assert not any(x in r.text for x in ('"detail"', "grant_id", "invalid_grant", "access_denied", "{name}")), "raw code on the page"


def test_google_sends_the_owner_back_to_a_page_in_plain_words(conn, dsn, ws, g, app_g):
    idp, client = _browser(dsn, ws, app_g, g)
    with client as c:
        sign_in(c, idp)
        r = c.get("/youtube/callback", headers=BROWSER, params={"state": _state(c, ws), "error": "access_denied"})
        assert r.status_code == 400
        _plain(r, "Google did not give access", "Nothing was connected", "Connect Character Trial to YouTube")
        assert conn.execute("select status from youtube_grant order by created_at desc limit 1").fetchone()["status"] == "error"
        r = c.get("/youtube/callback", headers=BROWSER, params={"state": "made-up", "code": "x"})
        assert r.status_code == 400
        _plain(r, "without a sign-in")
        r = c.get("/youtube/callback", headers=BROWSER, params={"state": "<script>alert(1)</script>", "error": "<script>alert(1)</script>"})
        assert "<script>alert(1)" not in r.text
        with db.admin_connect(dsn) as a:
            a.execute("update channel set youtube_channel_id = %s where id = %s", (g.channel, ws["ct"]))
        real, g.mine_channel = g.mine_channel, "UCsomeoneelse000000000000"
        r = c.get("/youtube/callback", headers=BROWSER, params={"state": _state(c, ws), "code": g.code()})
        assert r.status_code == 400
        _plain(r, "wrong channel", "Nothing was connected")
        g.mine_channel = real
        st = _state(c, ws)
        r = c.get("/youtube/callback", headers=BROWSER, params={"state": st, "code": g.code()})
        assert r.status_code == 200
        _plain(r, "Character Trial is connected to YouTube", "It cannot upload, change or delete anything", "Fetch now")
        _plain(c.get("/youtube/callback", headers=BROWSER, params={"state": st, "code": g.code()}), "already used")     # the page reloaded
        assert "Connect Character Trial to YouTube" not in c.get("/measure").text                                       # it is connected now


def test_no_answer_from_google_is_a_page_not_a_crash(conn, dsn, ws, g, app_g, monkeypatch):
    idp, client = _browser(dsn, ws, app_g, g)
    with client as c:
        sign_in(c, idp)
        st = _state(c, ws)

        def down(*a, **k):
            raise httpx.ConnectError("no route")
        monkeypatch.setattr(app_g.http, "post", down)
        r = c.get("/youtube/callback", headers=BROWSER, params={"state": st, "code": "x"})
        assert r.status_code == 400
        _plain(r, "Google could not be reached", "Nothing was connected")


def test_every_refusal_has_words_and_an_unknown_one_still_says_what_to_do():
    from creatoros import connect_page
    for bit, *_ in connect_page.PLAIN:
        title, text, tone = connect_page.words("Benny Rewinds", f"x {bit} y")
        assert tone == "bad" and "{" not in text and text.endswith("nothing was changed on YouTube.")
    assert "try again" in connect_page.words(None, "scopes_changed 0x1")[1] and "0x1" not in connect_page.words(None, "scopes_changed 0x1")[1]
    assert "still locked" in connect_page.words("A", None, publish=True, locked=True)[1]
