"""Competitor tracking within YouTube's limits for Non-Authorized Data (Phase 2).

Kept for good: the channel id, our own label, and our own written observations about titles,
thumbnails and formats. Observations may not carry API figures: the database refuses text that
reads like a count, a percentage or a score.

Kept for at most 30 days: whatever the API returns (counts, titles, publish times), and anything
calculated from it. Each statistic is unreadable after 29 days (expires_at), anything derived
from it dies with it, and the retention job deletes both.

Figures are fetched on demand with an API key (public data, no sign-in). The key is the
environment variable CREATOROS_YT_API_KEY and is never stored.
"""
from __future__ import annotations

import datetime as dt
import os
import re

from psycopg.types.json import Jsonb

from . import audit
from .youtube import DATA_API, GoogleAPI

TTL_DAYS = 29
FIGURE = re.compile(r"[0-9][0-9.,]*\s*(k|m|b|views?|subs|subscribers|likes|comments|%|x|score|ctr|per\s+(day|hour))(?![a-z])"
                    r"|\b(views?|subs|subscribers|likes|comments|ctr|score|impressions)\b\W{0,3}[0-9]", re.I)


class ObservationRefused(ValueError):
    pass


def track(conn, *, yt_channel_id: str, label: str, actor: str):
    row = conn.execute("insert into competitor (workspace_id, yt_channel_id, label, author_kind, author_ref) values"
                       " (app_workspace(), %s, %s, 'person', %s) on conflict (workspace_id, yt_channel_id) do update"
                       " set label = excluded.label returning id", (yt_channel_id, label, actor)).fetchone()
    audit.append(conn, actor_kind="person", actor_ref=actor, action="competitor.track", subject=yt_channel_id,
                 detail={"label": label})
    return row["id"]


def observe(conn, competitor_id, *, aspect: str, body: str, actor: str, yt_video_id: str | None = None):
    """A written note in our own words. Refused if it carries API-style figures."""
    if FIGURE.search(body):
        raise ObservationRefused("observations are kept for good, so they may not contain view counts, subscriber "
                                 "counts, percentages or scores; those expire after 30 days")
    return conn.execute("insert into competitor_observation (workspace_id, competitor_id, yt_video_id, aspect, body,"
                        " author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, 'person', %s) returning id",
                        (competitor_id, yt_video_id, aspect, body, actor)).fetchone()["id"]


def fetch_now(conn, competitor_id, api: GoogleAPI, *, api_key: str | None = None, latest: int = 10) -> dict:
    """Read the competitor's current public figures, keep them for at most 29 days, and return them."""
    api_key = api_key or os.environ["CREATOROS_YT_API_KEY"]
    c = conn.execute("select * from competitor where id = %s", (competitor_id,)).fetchone()
    if c is None:
        raise ValueError("no such competitor")
    ch = api.get(DATA_API + "channels", {"part": "snippet,statistics,contentDetails", "id": c["yt_channel_id"]},
                 api_key=api_key)["items"][0]
    expires = "now() + make_interval(days => %s)"
    stat_id = conn.execute(
        f"insert into competitor_stat (workspace_id, competitor_id, expires_at, payload, author_kind, author_ref) values"
        f" (app_workspace(), %s, {expires}, %s, 'step', 'competitors') returning id",
        (competitor_id, TTL_DAYS, Jsonb({"title": ch["snippet"].get("title"), "statistics": ch.get("statistics", {})}))
    ).fetchone()["id"]
    uploads = ch["contentDetails"]["relatedPlaylists"]["uploads"]
    ids = [i["contentDetails"]["videoId"] for i in api.get(DATA_API + "playlistItems", {
        "part": "contentDetails", "playlistId": uploads, "maxResults": latest}, api_key=api_key).get("items", [])]
    videos = api.get(DATA_API + "videos", {"part": "snippet,statistics", "id": ",".join(ids)},
                     api_key=api_key).get("items", []) if ids else []
    now = dt.datetime.now(dt.timezone.utc)
    out = []
    for v in videos:
        st = v.get("statistics", {})
        sid = conn.execute(
            f"insert into competitor_stat (workspace_id, competitor_id, yt_video_id, expires_at, payload, author_kind,"
            f" author_ref) values (app_workspace(), %s, %s, {expires}, %s, 'step', 'competitors') returning id",
            (competitor_id, v["id"], TTL_DAYS, Jsonb({"title": v["snippet"].get("title"),
                                                     "published_at": v["snippet"].get("publishedAt"), "statistics": st}))
        ).fetchone()["id"]
        row = {"yt_video_id": v["id"], "title": v["snippet"].get("title"), "views": int(st["viewCount"]) if "viewCount" in st else None,
               "published_at": v["snippet"].get("publishedAt")}
        if row["views"] is not None and row["published_at"]:
            age_days = max((now - dt.datetime.fromisoformat(row["published_at"].replace("Z", "+00:00"))).total_seconds()
                           / 86400, 1 / 24)
            row["views_per_day"] = row["views"] / age_days     # derived: lives and dies with its source
            conn.execute("insert into competitor_derived (workspace_id, competitor_stat_id, kind, value, expires_at,"
                         " author_kind, author_ref) values (app_workspace(), %s, 'views_per_day', %s, now(), 'step',"
                         " 'competitors')", (sid, row["views_per_day"]))
        out.append(row)
    st = ch.get("statistics", {})
    return {"competitor": c["label"], "channel_title": ch["snippet"].get("title"), "fetched_at": now.isoformat(),
            "subscribers": int(st["subscriberCount"]) if "subscriberCount" in st and not st.get("hiddenSubscriberCount") else None,
            "videos": out, "stat_id": str(stat_id), "keep_until": (now + dt.timedelta(days=TTL_DAYS)).isoformat(),
            "source": "YouTube Data API v3, public data (Non-Authorized Data: kept 29 days at most)"}


def readable_stats(conn, competitor_id) -> list[dict]:
    """Only statistics still inside the retention window are ever returned."""
    return conn.execute(
        "select s.id, s.yt_video_id, s.fetched_at, s.expires_at, s.payload, d.kind as derived_kind, d.value as derived_value"
        " from competitor_stat s left join competitor_derived d on d.competitor_stat_id = s.id and d.expires_at > now()"
        " where s.competitor_id = %s and s.expires_at > now() order by s.fetched_at desc", (competitor_id,)).fetchall()
