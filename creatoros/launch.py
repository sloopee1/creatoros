"""Hourly launch curves (Phase 2).

YouTube's Analytics API reports by day, not by hour. Hourly figures come from the public counters
(views, likes, comments) read once an hour through the channel's own read grant, for each video in
its first week. Impressions, click-through rate and watch time are only available by day, with a
48 to 72 hour delay; their launch curve is daily and marks provisional days.

Times are measured from YouTube's publish time in UTC, so videos published at different hours line
up. A missing hour stays missing (never filled in). Curves are compared only over the hours every
video in the comparison has actually reached and been measured at.
"""
from __future__ import annotations

import datetime as dt

from . import analytics
from .youtube import DATA_API, GoogleAPI, NeedsReauth, OAuthApp, QuotaExhausted, YouTubeError, access_token

TRACK_HOURS = 168          # first week: hourly
LATER_EVERY_HOURS = 6      # after that: every 6 hours
SOURCE = "YouTube Data API v3 (public counters, read with the channel's own grant)"


def snapshot(conn, app: OAuthApp, api: GoogleAPI, channel_id, *, now: dt.datetime | None = None) -> dict:
    """Take this hour's snapshot of every video in its first week. Runs inside db.tenant(). Idempotent per hour."""
    run = analytics.Run(conn, channel_id, "hourly_snapshot", "launch")
    grant = conn.execute("select * from youtube_grant where channel_id = %s and access = 'read' and status = 'active'",
                         (channel_id,)).fetchone()
    if grant is None:
        return run.finish("no active read connection for this channel")
    now = now or dt.datetime.now(dt.timezone.utc)
    bucket = now.replace(minute=0, second=0, microsecond=0)
    # Every hour in a video's first week (the launch curve); after that every 6 hours, so the near-live view count
    # stays current for older videos too. One API call covers 50 videos.
    vids = [r["yt_video_id"] for r in conn.execute(
        "select yt_video_id from publication where channel_id = %s and tracking = 'tracking' and yt_video_id is not null"
        " and published_at <= %s and (published_at > %s - make_interval(hours => %s) or %s)",
        (channel_id, now, now, TRACK_HOURS, bucket.hour % LATER_EVERY_HOURS == 0))]
    try:
        token = access_token(conn, app, grant) if vids else None
        for i in range(0, len(vids), 50):
            res = api.get(DATA_API + "videos", {"part": "statistics", "id": ",".join(vids[i:i + 50])}, token=token)
            for it in res.get("items", []):
                st = it.get("statistics", {})

                def num(k):
                    return int(st[k]) if k in st else None    # hidden or absent counts stay unknown
                inserted = conn.execute(
                    "insert into stat_snapshot (workspace_id, channel_id, yt_video_id, taken_at, hour_bucket, views,"
                    " likes, comments, source, author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s,"
                    " %s, %s, %s, 'step', 'launch') on conflict (workspace_id, yt_video_id, hour_bucket) do nothing",
                    (channel_id, it["id"], now, bucket, num("viewCount"), num("likeCount"), num("commentCount"),
                     SOURCE)).rowcount
                run.counts["inserted" if inserted else "unchanged"] += 1
    except (NeedsReauth, QuotaExhausted, YouTubeError) as e:
        run.error("snapshot", e)
        return run.finish(str(e))
    return run.finish()


def hourly_curve(conn, yt_video_id: str) -> dict:
    pub = conn.execute("select published_at from publication where yt_video_id = %s", (yt_video_id,)).fetchone()
    if pub is None or pub["published_at"] is None:
        return {"yt_video_id": yt_video_id, "points": [], "status": "not published or publish time unknown"}
    rows = conn.execute("select hour_bucket, taken_at, views, likes, comments from stat_snapshot where yt_video_id = %s"
                        " order by hour_bucket", (yt_video_id,)).fetchall()
    points = []
    for r in rows:
        h = (r["taken_at"] - pub["published_at"]).total_seconds() / 3600
        if h < 0:
            continue
        points.append({"hour": int(h), "hours_exact": round(h, 2), "views": r["views"], "likes": r["likes"],
                       "comments": r["comments"]})
    seen = {p["hour"] for p in points}
    last = max(seen, default=-1)
    missing = [h for h in range(0, last + 1) if h not in seen]
    status = "insufficient data" if len(points) < 3 else ("complete" if not missing else "gaps")
    return {"yt_video_id": yt_video_id, "published_at": pub["published_at"].isoformat(), "points": points,
            "last_hour": last, "missing_hours": missing, "status": status, "source": SOURCE}


def daily_curve(conn, yt_video_id: str, metrics=("views", "videoThumbnailImpressions",
                                                 "videoThumbnailImpressionsClickRate", "estimatedMinutesWatched",
                                                 "averageViewDuration")) -> dict:
    pub = conn.execute("select published_at from publication where yt_video_id = %s", (yt_video_id,)).fetchone()
    if pub is None or pub["published_at"] is None:
        return {"yt_video_id": yt_video_id, "days": [], "status": "not published or publish time unknown"}
    d0 = analytics.publish_day(pub["published_at"])
    rows = conn.execute("select period_start, metric, value, provisional from metric_value where yt_video_id = %s and"
                        " grain = 'day' and metric = any(%s) order by period_start", (yt_video_id, list(metrics))).fetchall()
    days: dict[int, dict] = {}
    for r in rows:
        d = days.setdefault((r["period_start"] - d0).days, {"day": (r["period_start"] - d0).days,
                                                             "date_pt": r["period_start"].isoformat(), "provisional": False})
        d[r["metric"]] = r["value"]
        d["provisional"] = d["provisional"] or r["provisional"]
    out = [days[k] for k in sorted(days)]
    return {"yt_video_id": yt_video_id, "publish_day_pt": d0.isoformat(), "days": out,
            "missing_metrics": [m for m in metrics if not any(m in d for d in out)], "source": analytics.SOURCE,
            "note": "Day 0 is the Pacific-time day of publication, usually a partial day."}


def compare(conn, yt_video_ids: list[str], metric: str = "views") -> dict:
    """Line curves up by hour since publication, only as far as every video has really been measured."""
    curves = {v: hourly_curve(conn, v) for v in yt_video_ids}
    usable = {v: c for v, c in curves.items() if c["status"] in ("complete", "gaps")}
    excluded = {v: c["status"] for v, c in curves.items() if v not in usable}
    if len(usable) < 2:
        return {"metric": metric, "horizon_hours": None, "series": {}, "excluded": excluded,
                "status": "need at least two videos with launch data"}
    horizon = min(c["last_hour"] for c in usable.values())
    hours = [h for h in range(0, horizon + 1)
             if all(any(p["hour"] == h and p[metric] is not None for p in c["points"]) for c in usable.values())]
    series = {v: [next(p[metric] for p in c["points"] if p["hour"] == h) for h in hours] for v, c in usable.items()}
    return {"metric": metric, "horizon_hours": horizon, "hours": hours, "series": series, "excluded": excluded,
            "skipped_hours": [h for h in range(0, horizon + 1) if h not in hours],
            "status": "ok", "note": "Only hours measured for every video are compared; nothing is interpolated."}


def live_views(conn, channel_id) -> list[dict]:
    """Near-live public view counts per published video, from the hourly and 6-hourly snapshots. These are YouTube's
    public counters (what the watch page shows), not settled analytics: they can run ahead of the daily figures."""
    out = []
    for p in conn.execute("select yt_video_id, title, published_at from publication where channel_id = %s and yt_video_id is not null"
                          " and published_at is not null order by published_at desc", (channel_id,)).fetchall():
        rows = conn.execute("select taken_at, views from stat_snapshot where yt_video_id = %s and views is not null and"
                            " taken_at > now() - interval '7 days' order by taken_at", (p["yt_video_id"],)).fetchall()
        if not rows:
            out.append({**p, "views": None, "taken_at": None, "change_24h": None, "series": []})
            continue
        last = rows[-1]
        before = [r for r in rows if r["taken_at"] <= last["taken_at"] - dt.timedelta(hours=23)]
        out.append({**p, "views": last["views"], "taken_at": last["taken_at"],
                    "change_24h": (last["views"] - before[-1]["views"]) if before else None,
                    "series": [r["views"] for r in rows]})
    return out
