"""Own-channel analytics ingestion (Phase 2).

Reads the YouTube Analytics API with the channel's read grant and stores every figure in
metric_value, keyed so that a repeat run updates instead of duplicating. A figure that changes
on a later run (YouTube revises recent days) is updated and the old value kept in metric_revision.
A metric YouTube does not return is simply absent: never stored as zero.

Days are YouTube's Pacific-time days. Figures for the last three days are marked provisional,
because YouTube processes data with a 48 to 72 hour delay and stops a report at the last day for
which all requested metrics are ready. That is also why metric groups are asked for separately:
one slow metric would otherwise hold back the rest.

Each run also refreshes the list of the channel's uploads (Data API), so videos uploaded by hand
are found and recorded as publications.
"""
from __future__ import annotations

import datetime as dt

from psycopg.types.json import Jsonb

from . import audit
from .youtube import (ANALYTICS_API, DATA_API, PT, GoogleAPI, NeedsReauth, OAuthApp, QuotaExhausted, Unavailable,
                      YouTubeError, access_token, today_pt)

SOURCE = "YouTube Analytics API v2"
CHANNEL_DAILY = ["views", "estimatedMinutesWatched", "averageViewDuration", "subscribersGained", "subscribersLost",
                 "likes", "comments", "shares"]
VIDEO_DAILY = ["views", "estimatedMinutesWatched", "averageViewDuration", "averageViewPercentage", "likes",
               "comments", "shares", "subscribersGained", "subscribersLost"]
# Thumbnail impressions and impressions CTR are not served by the Analytics API (the real API refused
# them on 18 Dec 2026). YouTube offers them only as daily bulk files from the Reporting API, which
# needs a reporting job created on the channel first: not done without Hamdan's approval.
REACH_NOT_HERE = ["videoThumbnailImpressions", "videoThumbnailImpressionsClickRate"]
SETTLED_TOTAL = "settled_total"   # window dimension: YouTube's own views total over the settled days
WINDOW_REPORTS = {  # dimension -> metrics, over the video's whole life so far
    "insightTrafficSourceType": ["views", "estimatedMinutesWatched"],
    "elapsedVideoTimeRatio": ["audienceWatchRatio", "relativeRetentionPerformance"],
    "country": ["views", "estimatedMinutesWatched"],
}
SENDERS = "relatedVideo"          # window dimension: the videos whose viewers came to ours through Suggested, by ID only
PROVISIONAL_DAYS = 3
VIDEO_BATCH = 200


def provisional(day: dt.date) -> bool:
    return day > today_pt() - dt.timedelta(days=PROVISIONAL_DAYS)


def publish_day(published_at: dt.datetime) -> dt.date:
    return published_at.astimezone(PT).date()


class Run:
    def __init__(self, conn, channel_id, kind, actor):
        self.conn, self.actor = conn, actor
        self.counts = {"inserted": 0, "updated": 0, "unchanged": 0, "errors": 0, "publications_found": 0}
        self.unavailable: set[str] = set()
        self.id = conn.execute("insert into ingest_run (workspace_id, channel_id, kind, author_kind, author_ref)"
                               " values (app_workspace(), %s, %s, 'step', %s) returning id",
                               (channel_id, kind, actor)).fetchone()["id"]

    def error(self, what, e: Exception):
        self.counts["errors"] += 1
        self.conn.execute("insert into ingest_error (workspace_id, ingest_run_id, what, http_status, reason, author_kind,"
                          " author_ref) values (app_workspace(), %s, %s, %s, %s, 'step', 'analytics')",
                          (self.id, what, getattr(e, "status", None), str(e)[:500]))

    def finish(self, fatal: str | None = None) -> dict:
        status = "failed" if fatal else ("partial" if self.counts["errors"] else "done")
        self.conn.execute("update ingest_run set status = %s, counts = %s, unavailable = %s, error = %s,"
                          " finished_at = now() where id = %s",
                          (status, Jsonb(self.counts), sorted(self.unavailable), fatal, self.id))
        return {"run_id": self.id, "status": status, "unavailable": sorted(self.unavailable), "error": fatal, **self.counts}


def store(run: Run, *, channel_id, yt_video_id: str, grain: str, start: dt.date, end: dt.date, metric: str,
          value: float, dimension: str = "", dim_value: str = "", source: str = SOURCE) -> None:
    """Insert, or update with a revision if YouTube's figure changed. Idempotent."""
    conn = run.conn
    prov = provisional(end)
    row = conn.execute(
        "insert into metric_value (workspace_id, channel_id, yt_video_id, grain, period_start, period_end, metric,"
        " dimension, dim_value, value, provisional, source, ingest_run_id, author_kind, author_ref) values"
        " (app_workspace(), %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'step', 'analytics')"
        " on conflict (workspace_id, channel_id, yt_video_id, grain, period_start, metric, dimension, dim_value)"
        " do nothing returning id",
        (channel_id, yt_video_id, grain, start, end, metric, dimension, dim_value, value, prov, source, run.id)
    ).fetchone()
    if row:
        run.counts["inserted"] += 1
        return
    old = conn.execute(
        "select id, value, period_end from metric_value where channel_id = %s and yt_video_id = %s and grain = %s"
        " and period_start = %s and metric = %s and dimension = %s and dim_value = %s",
        (channel_id, yt_video_id, grain, start, metric, dimension, dim_value)).fetchone()
    if old["value"] == value and old["period_end"] == end:
        conn.execute("update metric_value set retrieved_at = now(), provisional = %s, ingest_run_id = %s where id = %s",
                     (prov, run.id, old["id"]))
        run.counts["unchanged"] += 1
        return
    conn.execute("insert into metric_revision (workspace_id, metric_value_id, old_value, new_value, old_period_end,"
                 " new_period_end, ingest_run_id, author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s,"
                 " %s, 'step', 'analytics')", (old["id"], old["value"], value, old["period_end"], end, run.id))
    conn.execute("update metric_value set value = %s, period_end = %s, provisional = %s, retrieved_at = now(),"
                 " ingest_run_id = %s where id = %s", (value, end, prov, run.id, old["id"]))
    run.counts["updated"] += 1


def _rows(report: dict):
    """Each row as ({dimension: value}, {metric: number}). Missing metrics are left out, not zeroed."""
    heads = report.get("columnHeaders") or []
    for r in report.get("rows") or []:
        dims, mets = {}, {}
        for h, v in zip(heads, r):
            if h.get("columnType") == "DIMENSION":
                dims[h["name"]] = v
            elif v is not None:
                mets[h["name"]] = float(v)
        yield dims, mets


def _query(run, api, token, what, params) -> dict | None:
    try:
        return api.get(ANALYTICS_API + "reports", {"ids": "channel==MINE", **params}, token=token)
    except Unavailable as e:
        run.unavailable.update(params["metrics"].split(","))
        run.error(what, e)
        return None


def discover_uploads(run: Run, api: GoogleAPI, token: str, channel_id, *, max_pages: int = 20) -> None:
    """Record every upload on the channel as a publication, keeping what is already known."""
    from . import learning
    conn = run.conn
    ch = api.get(DATA_API + "channels", {"part": "contentDetails", "mine": "true"}, token=token)
    uploads = ch["items"][0]["contentDetails"]["relatedPlaylists"]["uploads"]
    page = None
    for _ in range(max_pages):
        res = api.get(DATA_API + "playlistItems", {"part": "contentDetails,snippet", "playlistId": uploads,
                                                   "maxResults": 50, **({"pageToken": page} if page else {})}, token=token)
        for it in res.get("items", []):
            vid = it["contentDetails"]["videoId"]
            pub = it["contentDetails"].get("videoPublishedAt")
            title = it["snippet"].get("title") or vid
            old = conn.execute("select id, published_at, published_at_source, title from publication where yt_video_id = %s",
                               (vid,)).fetchone()
            if old is None and learning.join_upload(conn, channel_id, vid, title, pub):
                run.counts["publications_found"] += 1        # it was planned and predicted here before it went out
            elif old is None:
                conn.execute("insert into publication (workspace_id, channel_id, yt_video_id, title, published_at,"
                             " published_at_source, method, source, author_kind, author_ref) values (app_workspace(),"
                             " %s, %s, %s, %s, 'youtube_api', 'unknown', 'youtube_api', 'step', 'analytics')",
                             (channel_id, vid, title, pub))
                run.counts["publications_found"] += 1
            elif pub and (old["published_at_source"] != "youtube_api" or old["title"] != title):
                # YouTube's own publish time replaces a scheduled or typed-in one; the change is logged.
                conn.execute("update publication set published_at = %s, published_at_source = 'youtube_api', title = %s,"
                             " tracking = case when tracking = 'awaiting_video_id' then 'tracking' else tracking end"
                             " where id = %s", (pub, title, old["id"]))
                audit.append(conn, actor_kind="step", actor_ref="analytics", action="publication.confirmed",
                             subject=str(old["id"]), detail={"yt_video_id": vid, "was": str(old["published_at"]),
                                                             "now": pub, "was_source": old["published_at_source"],
                                                             "title_was": old["title"], "title_now": title})
        page = res.get("nextPageToken")
        if not page:
            break


def senders(run: Run, api: GoogleAPI, token: str, channel_id, vid: str, d0: dt.date, end: dt.date) -> None:
    """Which videos send viewers to this one through Suggested: YouTube's 25 biggest. IDs and our own figures only; nothing about
    the other video is asked for. The list is replaced whole, so one that drops out does not linger."""
    rep = _query(run, api, token, f"senders {vid}", {"startDate": d0.isoformat(), "endDate": end.isoformat(), "dimensions": "insightTrafficSourceDetail",
                 "filters": f"video=={vid};insightTrafficSourceType==RELATED_VIDEO", "metrics": "views,estimatedMinutesWatched", "sort": "-views", "maxResults": 25})
    if rep is None:
        return                                       # refused: what we hold stays, and the run says so
    run.conn.execute("delete from metric_value where channel_id = %s and yt_video_id = %s and grain = 'window' and dimension = %s", (channel_id, vid, SENDERS))
    for dims, mets in _rows(rep):
        for m, v in mets.items():
            store(run, channel_id=channel_id, yt_video_id=vid, grain="window", start=d0, end=end, metric=m, value=v, dimension=SENDERS,
                  dim_value=str(dims["insightTrafficSourceDetail"]))


def ingest_channel(conn, app: OAuthApp, api: GoogleAPI, channel_id, *, start: dt.date | None = None,
                   end: dt.date | None = None, actor: str = "analytics") -> dict:
    """One full ingestion for one channel. Runs inside db.tenant(). Never raises for YouTube trouble:
    the run records it and comes back 'partial' or 'failed'."""
    run = Run(conn, channel_id, "analytics", actor)
    grant = conn.execute("select * from youtube_grant where channel_id = %s and access = 'read' and status = 'active'",
                         (channel_id,)).fetchone()
    if grant is None:
        return run.finish("no active read connection for this channel")
    try:
        token = access_token(conn, app, grant)
        discover_uploads(run, api, token, channel_id)
        pubs = conn.execute("select yt_video_id, published_at from publication where channel_id = %s and tracking ="
                            " 'tracking' and yt_video_id is not null and published_at is not null", (channel_id,)).fetchall()
        end = end or today_pt()
        first = min([publish_day(p["published_at"]) for p in pubs], default=end - dt.timedelta(days=28))
        start = start or first
        rng = {"startDate": start.isoformat(), "endDate": end.isoformat()}

        rep = _query(run, api, token, "channel daily", {**rng, "dimensions": "day", "metrics": ",".join(CHANNEL_DAILY)})
        for dims, mets in _rows(rep or {}):
            day = dt.date.fromisoformat(dims["day"])
            for m, v in mets.items():
                store(run, channel_id=channel_id, yt_video_id="", grain="day", start=day, end=day, metric=m, value=v)

        ids = [p["yt_video_id"] for p in pubs]
        for i in range(0, len(ids), VIDEO_BATCH):
            batch = ",".join(ids[i:i + VIDEO_BATCH])
            rep = _query(run, api, token, "video daily", {**rng, "dimensions": "day,video", "filters": f"video=={batch}",
                                                          "metrics": ",".join(VIDEO_DAILY), "sort": "day"})
            for dims, mets in _rows(rep or {}):
                day = dt.date.fromisoformat(dims["day"])
                for m, v in mets.items():
                    store(run, channel_id=channel_id, yt_video_id=dims["video"], grain="day", start=day, end=day,
                          metric=m, value=v)

        # YouTube's daily report leaves out days with no activity. To tell "no views that day" from
        # "data missing", ask YouTube for each video's views total over its settled days in one figure.
        settled_until = min(end, today_pt() - dt.timedelta(days=PROVISIONAL_DAYS))
        for p in pubs:
            d0 = publish_day(p["published_at"])
            if settled_until < d0:
                continue
            rep = _query(run, api, token, f"settled total {p['yt_video_id']}",
                         {"startDate": d0.isoformat(), "endDate": settled_until.isoformat(), "dimensions": "video",
                          "filters": f"video=={p['yt_video_id']}", "metrics": "views"})
            if rep is None:
                continue
            total = sum(m.get("views", 0) for _, m in _rows(rep))   # no row at all: YouTube counts no views
            store(run, channel_id=channel_id, yt_video_id=p["yt_video_id"], grain="window", start=d0,
                  end=settled_until, metric="views", value=total, dimension=SETTLED_TOTAL, dim_value="views")

        for p in pubs:
            d0 = publish_day(p["published_at"])
            for dim, metrics in WINDOW_REPORTS.items():
                rep = _query(run, api, token, f"{dim} {p['yt_video_id']}",
                             {"startDate": d0.isoformat(), "endDate": end.isoformat(), "dimensions": dim,
                              "filters": f"video=={p['yt_video_id']}", "metrics": ",".join(metrics)})
                for dims, mets in _rows(rep or {}):
                    for m, v in mets.items():
                        store(run, channel_id=channel_id, yt_video_id=p["yt_video_id"], grain="window", start=d0,
                              end=end, metric=m, value=v, dimension=dim, dim_value=str(dims[dim]))
            senders(run, api, token, channel_id, p["yt_video_id"], d0, end)
        from . import ledger, reach   # impressions and CTR, if the reach report is switched on
        try:
            reach.import_new(run, api, token, channel_id, grant["youtube_channel_id"])
        except Unavailable as e:
            run.unavailable.update(REACH_NOT_HERE)
            run.error("reach report", e)
        ledger.review_due(conn, channel_id)       # the day-7 and day-28 looks that these figures make possible
    except NeedsReauth as e:
        run.error("token", e)
        return run.finish(f"connection needs to be made again: {e}")
    except QuotaExhausted as e:
        run.error("quota", e)
        return run.finish(str(e))
    except YouTubeError as e:
        run.error("api", e)
        return run.finish(str(e))
    conn.execute("update youtube_grant set last_ok_at = now() where id = %s", (grant["id"],))
    return run.finish()


def freshness(conn, channel_id) -> dict:
    """How current and how complete the stored analytics are, per tracked video."""
    out = []
    for p in conn.execute("select id, yt_video_id, title, published_at from publication where channel_id = %s"
                          " and yt_video_id is not null and published_at is not null order by published_at desc",
                          (channel_id,)).fetchall():
        d0 = publish_day(p["published_at"])
        settled_until = today_pt() - dt.timedelta(days=PROVISIONAL_DAYS)
        expected = max(0, (settled_until - d0).days + 1)
        got = conn.execute(
            "select count(distinct period_start) filter (where not provisional and period_start <= %s) as settled,"
            " coalesce(sum(value) filter (where not provisional and period_start <= %s), 0) as settled_views,"
            " count(distinct period_start) as days, max(retrieved_at) as last from metric_value"
            " where yt_video_id = %s and grain = 'day' and metric = 'views'",
            (settled_until, settled_until, p["yt_video_id"])).fetchone()
        tot = conn.execute(
            "select value, period_end from metric_value where yt_video_id = %s and grain = 'window' and dimension = %s"
            " and metric = 'views' order by period_end desc limit 1", (p["yt_video_id"], SETTLED_TOTAL)).fetchone()
        missing = max(0, expected - got["settled"])
        # The check only counts if YouTube's total covers the same days we are judging.
        checked = tot is not None and tot["period_end"] >= settled_until
        if missing == 0:
            gap = "none"
        elif not checked:
            gap = "unchecked"           # we do not know yet whether those days had no views or are missing
        elif round(tot["value"]) == round(got["settled_views"]):
            gap = "no_views"            # YouTube's own total says the absent days had no views
        else:
            gap = "missing"             # YouTube's total is higher than the days we hold: real gap
        out.append({"publication_id": str(p["id"]), "yt_video_id": p["yt_video_id"], "title": p["title"],
                    "days_expected_settled": expected, "days_settled": got["settled"], "days_with_data": got["days"],
                    "days_absent": missing, "absent_days": gap,
                    "settled_views_held": got["settled_views"], "settled_views_youtube": tot["value"] if checked else None,
                    "complete": expected > 0 and gap in ("none", "no_views"),
                    "last_retrieved": got["last"].isoformat() if got["last"] else None,
                    "stale": got["last"] is None or (dt.datetime.now(dt.timezone.utc) - got["last"]).days >= 2})
    return {"videos": out, "source": SOURCE, "not_available": REACH_NOT_HERE,
            "note": "Days are Pacific time. The last 3 days are provisional: YouTube may still revise them."
                    " Impressions and impressions CTR come from the impressions report, not from the Analytics API."}
