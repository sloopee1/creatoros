"""Publications, the prediction ledger and performance autopsies (Phase 2).

Publications: every video that went out, by any route. Most so far were uploaded by hand.

Predictions are written before publication and never changed: the database stamps them with its
own clock, refuses a new prediction once the video is out, and accepts afterwards only a correction
that names the prediction it replaces and says why. Each prediction says what kind it is (rule,
model or a person's estimate). A range is given only with a statement of what the range is; when
there is too little history, the prediction is recorded as unknown rather than guessed.

Autopsies are transparent rules over stored figures. Every finding carries the figures it rests on.
They report what happened and what it coincided with; they do not claim causes. They never use
the footage-description model. The first finding is the diagnosis (creatoros/diagnosis.py): the first step that was
clearly weak, or that nobody can tell yet.

Comparisons with a channel's earlier videos (medians, ratios, weighted averages) are CreatorOS
calculations made when asked, shown as such, and not YouTube metrics.
"""
from __future__ import annotations

import datetime as dt
import logging
import statistics
from zoneinfo import ZoneInfo

from psycopg.types.json import Jsonb

from . import analytics, audit
from .opportunity.common import wilson

RULE_VERSION = "baseline-median@1"
AUTOPSY_VERSION = "autopsy-rules@2"
DISCLOSURE = "Medians, ratios and weighted averages are CreatorOS calculations from your own YouTube figures, not YouTube metrics."
MIN_HISTORY = 3
# (metric, horizon hours, where the actual comes from)
DEFAULT_TARGETS = [("views", 48, "snapshot"), ("views", 168, "snapshot"), ("videoThumbnailImpressions", 168, "daily_sum"),
                   ("videoThumbnailImpressionsClickRate", 168, "daily_ctr"), ("estimatedMinutesWatched", 168, "daily_sum"),
                   ("averageViewDuration", 168, "daily_avd")]
SOURCE_OF = {(m, h): s for m, h, s in DEFAULT_TARGETS}
SYDNEY = ZoneInfo("Australia/Sydney")
REACH = "videoThumbnailImpressions"
CTR = "videoThumbnailImpressionsClickRate"


# -- publications ---------------------------------------------------------------------

def register_manual(conn, *, channel_id, title: str, actor: str, yt_video_id: str | None = None,
                    published_at: dt.datetime | None = None, description: str | None = None,
                    thumbnail_ref: str | None = None, production: dict | None = None, video_id=None):
    """Record a video uploaded by hand. No YouTube permission is needed or used."""
    if published_at is not None and published_at.tzinfo is None:
        raise ValueError("give the publish time with its time zone")
    row = conn.execute(
        "insert into publication (workspace_id, channel_id, video_id, yt_video_id, title, description, thumbnail_ref,"
        " published_at, published_at_source, method, production, tracking, source, author_kind, author_ref) values"
        " (app_workspace(), %s, %s, %s, %s, %s, %s, %s, %s, 'manual', %s, %s, 'person', 'person', %s) returning id",
        (channel_id, video_id, yt_video_id, title, description, thumbnail_ref, published_at,
         "person" if published_at else None, Jsonb(production or {}),
         "tracking" if yt_video_id else "awaiting_video_id", actor)).fetchone()
    audit.append(conn, actor_kind="person", actor_ref=actor, action="publication.manual", subject=str(row["id"]),
                 detail={"channel": str(channel_id), "yt_video_id": yt_video_id, "title": title})
    return row["id"]


def plan(conn, *, channel_id, title: str, actor: str, video_id=None, production: dict | None = None, author_kind: str = "person",
         source: str = "person"):
    """A video not yet out, so predictions can be made for it."""
    return conn.execute(
        "insert into publication (workspace_id, channel_id, video_id, title, method, production, tracking, source,"
        " author_kind, author_ref) values (app_workspace(), %s, %s, %s, 'unknown', %s, 'awaiting_video_id', %s,"
        " %s, %s) returning id", (channel_id, video_id, title, Jsonb(production or {}), source, author_kind, actor)).fetchone()["id"]


def import_published_from_control_room(conn, *, actor: str) -> dict:
    """Video cards from the control room that carry a YouTube id were uploaded by hand: record them so.
    Their publish time is the card's schedule slot (Sydney time, as shown in the control room) until
    the read connection replaces it with YouTube's own."""
    made = 0
    for v in conn.execute("select v.id, v.channel_id, v.youtube_video_id, v.title, v.data from video v where"
                          " v.source = 'control_room' and v.youtube_video_id is not null").fetchall():
        if conn.execute("select 1 from publication where yt_video_id = %s", (v["youtube_video_id"],)).fetchone():
            continue
        d = v["data"]
        slot = d.get("slot")
        when = dt.datetime.strptime(slot, "%Y-%m-%d %H:%M").replace(tzinfo=SYDNEY) if slot else None
        prod = {"control_room_card": d.get("id"), "studio": d.get("studio"), "media": d.get("media"),
                "planned_title": v["title"], "episode": d.get("n")}
        conn.execute(
            "insert into publication (workspace_id, channel_id, video_id, yt_video_id, title, published_at,"
            " published_at_source, method, production, tracking, source, author_kind, author_ref) values (app_workspace(),"
            " %s, %s, %s, %s, %s, %s, 'manual', %s, 'tracking', 'control_room', 'step', %s)",
            (v["channel_id"], v["id"], v["youtube_video_id"], v["title"], when, "control_room_slot" if when else None,
             Jsonb({k: x for k, x in prod.items() if x is not None}), actor))
        made += 1
    return {"recorded": made}


def _pub(conn, publication_id):
    p = conn.execute("select * from publication where id = %s", (publication_id,)).fetchone()
    if p is None:
        raise ValueError("no such publication")
    return p


# -- actual outcomes ------------------------------------------------------------------

def click_rate_scale(conn) -> float:
    """YouTube's page does not say whether its files write 4% as 0.04 or as 4. A share cannot be above 1, so one that is settles it."""
    top = conn.execute("select max(value) as m from metric_value where metric = %s", (CTR,)).fetchone()["m"]
    return 0.01 if top is not None and top > 1 else 1.0


def _no_views_confirmed(conn, vid: str, d0: dt.date, until: dt.date) -> bool:
    """Whether YouTube's own total says that the days it left out up to `until` had no views."""
    t = conn.execute("select value, period_end from metric_value where yt_video_id = %s and grain = 'window' and dimension = %s and metric = 'views'"
                     " order by period_end desc limit 1", (vid, analytics.SETTLED_TOTAL)).fetchone()
    if t is None or t["period_end"] < until:
        return False
    held = conn.execute("select coalesce(sum(value), 0) as v from metric_value where yt_video_id = %s and grain = 'day' and metric = 'views' and"
                        " period_start between %s and %s", (vid, d0, t["period_end"])).fetchone()["v"]
    return round(held) == round(t["value"])


def _reach_days(conn, channel_id) -> set[dt.date]:
    """The days whose impressions file was really read. A video missing from such a file was not shown that day."""
    return {r["start_time"].astimezone(analytics.PT).date() for r in conn.execute(
        "select r.start_time from reach_report r join reach_job j on j.id = r.reach_job_id where j.channel_id = %s and r.file_bytes > 0", (channel_id,))}


NAMES = {REACH: "showings", CTR: "click rate", "estimatedMinutesWatched": "minutes watched", "averageViewDuration": "time per view"}


def plain(why: str | None) -> str:
    """A reason with YouTube's own names for its figures put into words."""
    for k in sorted(NAMES, key=len, reverse=True):
        why = (why or "").replace(k, NAMES[k])
    return why or ""


def _how(metric: str, horizon_hours: int) -> str:
    if (metric, horizon_hours) in SOURCE_OF:
        return SOURCE_OF[(metric, horizon_hours)]
    if metric in ("views", "likes", "comments") or horizon_hours % 24:
        return "snapshot"
    return {CTR: "daily_ctr", "averageViewDuration": "daily_avd"}.get(metric, "daily_sum")


def actual(conn, publication_id, metric: str, horizon_hours: int) -> dict:
    """The measured outcome at a horizon, or why there is none yet."""
    p = _pub(conn, publication_id)
    if p["published_at"] is None or p["yt_video_id"] is None:
        return {"value": None, "why": "not published yet"}
    due = p["published_at"] + dt.timedelta(hours=horizon_hours)
    if due > dt.datetime.now(dt.timezone.utc):
        return {"value": None, "why": f"horizon not reached until {due.isoformat()}"}
    how = _how(metric, horizon_hours)
    if how == "snapshot":
        r = conn.execute("select views, likes, comments, taken_at from stat_snapshot where yt_video_id = %s and"
                         " taken_at >= %s and taken_at < %s + interval '1 hour' order by taken_at limit 1",
                         (p["yt_video_id"], due, due)).fetchone()
        if r is not None and r.get(metric) is not None:
            return {"value": float(r[metric]), "source": "hourly snapshot", "measured_at": r["taken_at"].isoformat()}
        if metric != "views" or horizon_hours < 168 or horizon_hours % 24:
            return {"value": None, "why": f"no hourly snapshot in hour {horizon_hours}"}
        how = "daily_sum"                             # the PC was off in that hour: from a week on, YouTube's own daily figures are close enough
    days = horizon_hours // 24
    d0 = analytics.publish_day(p["published_at"])
    rows = conn.execute("select period_start, metric, value, provisional from metric_value where yt_video_id = %s and"
                        " grain = 'day' and period_start >= %s and period_start < %s and metric = any(%s)",
                        (p["yt_video_id"], d0, d0 + dt.timedelta(days=days),
                         ["videoThumbnailImpressions", "videoThumbnailImpressionsClickRate", "views",
                          "estimatedMinutesWatched", "averageViewDuration", metric])).fetchall()
    by = {}
    for r in rows:
        by.setdefault(r["period_start"], {})[r["metric"]] = r
    need = [d0 + dt.timedelta(days=i) for i in range(days)]
    zero = None
    for d in need:                                    # a day YouTube left out: nothing happened, or we do not have it. Only the first counts as none
        if metric in (REACH, CTR):
            if REACH not in by.get(d, {}):
                zero = _reach_days(conn, p["channel_id"]) if zero is None else zero
                if d in zero:
                    by[d] = {**by.get(d, {}), REACH: {"value": 0.0, "provisional": False}, CTR: {"value": 0.0, "provisional": False}}
        elif d not in by or "views" not in by[d]:
            zero = _no_views_confirmed(conn, p["yt_video_id"], d0, need[-1]) if zero is None else zero
            if zero:
                by[d] = {**by.get(d, {}), **{m: {"value": 0.0, "provisional": False} for m in {"views", "estimatedMinutesWatched", metric}}}
    base = {"videoThumbnailImpressionsClickRate": "videoThumbnailImpressions", "averageViewDuration": "views"}.get(metric, metric)
    if any(d not in by or base not in by[d] for d in need):
        return {"value": None, "why": f"{base} missing for some of the first {days} days"}
    # an impressions file is read once, so its rows keep the mark they came with: for those the day's age decides
    if (any(analytics.provisional(d) for d in need) if metric in (REACH, CTR) else
            any(r["provisional"] for d in need for m, r in by[d].items() if m not in (REACH, CTR))):
        return {"value": None, "why": "some of those days are still provisional at YouTube"}
    if how == "daily_sum":
        return {"value": sum(by[d][metric]["value"] for d in need), "source": analytics.SOURCE, "days": days,
                **({"calculated": f"YouTube's first {days} days, Pacific time"} if metric == "views" else {})}
    if how == "daily_ctr":
        imp = sum(by[d]["videoThumbnailImpressions"]["value"] for d in need)
        if imp == 0 or any("videoThumbnailImpressionsClickRate" not in by[d] for d in need):
            return {"value": None, "why": "no impressions or click-through rate for some days"}
        clicks = sum(by[d]["videoThumbnailImpressions"]["value"] * by[d]["videoThumbnailImpressionsClickRate"]["value"]
                     for d in need)
        return {"value": clicks / imp * click_rate_scale(conn), "source": analytics.SOURCE, "calculated": "impression-weighted over days",
                "impressions": imp, "daily": [(by[d][REACH]["value"], by[d][CTR]["value"] * click_rate_scale(conn)) for d in need]}
    if how == "daily_avd":
        views = sum(by[d]["views"]["value"] for d in need)
        if views == 0 or any("estimatedMinutesWatched" not in by[d] for d in need):
            return {"value": None, "why": "no views or watch time for some days"}
        return {"value": sum(by[d]["estimatedMinutesWatched"]["value"] for d in need) * 60 / views,
                "source": analytics.SOURCE, "calculated": "watch time divided by views"}
    return {"value": None, "why": "unknown measure"}


def _history(conn, p, metric, horizon_hours) -> list[tuple[str, float]]:
    """This channel's earlier videos with a settled outcome at the same horizon."""
    cutoff = p["published_at"] or dt.datetime.now(dt.timezone.utc)
    out = []
    for q in conn.execute("select id, title from publication where channel_id = %s and id <> %s and published_at < %s"
                          " and yt_video_id is not null order by published_at", (p["channel_id"], p["id"], cutoff)):
        a = actual(conn, q["id"], metric, horizon_hours)
        if a["value"] is not None:
            out.append((q["title"], a["value"]))
    return out


# -- predictions --------------------------------------------------------------------------

def predict(conn, publication_id, *, kind: str, metric: str, horizon_hours: int, value: float | None, actor: str,
            low: float | None = None, high: float | None = None, range_basis: str | None = None,
            evidence: dict | None = None, rule_version: str = "person", supersedes=None, correction_reason=None,
            author_kind: str | None = None):
    author_kind = author_kind or ("person" if kind == "person" else "step")
    row = conn.execute(
        "insert into prediction (workspace_id, publication_id, metric, horizon_hours, kind, value, low, high, range_basis,"
        " evidence, rule_version, supersedes, correction_reason, author_kind, author_ref) values (app_workspace(), %s,"
        " %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) returning id, created_at, made_after_publication",
        (publication_id, metric, horizon_hours, kind, value, low, high, range_basis, Jsonb(evidence or {}),
         rule_version, supersedes, correction_reason, author_kind, actor)).fetchone()
    audit.append(conn, actor_kind=author_kind, actor_ref=actor, action="prediction.add",
                 subject=str(row["id"]), detail={"publication": str(publication_id), "metric": metric,
                                                 "horizon_hours": horizon_hours, "value": value,
                                                 "correction_of": str(supersedes) if supersedes else None})
    return row


def baseline_predictions(conn, publication_id, *, actor: str = "baseline") -> list[dict]:
    """Rule v1: the median of this channel's earlier videos at the same horizon, with their min and max
    as the range. Fewer than three earlier videos: recorded as unknown."""
    p = _pub(conn, publication_id)
    out = []
    for metric, horizon, _ in DEFAULT_TARGETS:
        hist = _history(conn, p, metric, horizon)
        vals = [v for _, v in hist]
        ev = {"method": "median of earlier videos on this channel", "earlier_videos": [{"title": t, "value": v} for t, v in hist],
              "disclosure": DISCLOSURE}
        if len(vals) < MIN_HISTORY:
            ev["unknown_because"] = f"only {len(vals)} earlier video(s) with a settled figure; the rule needs {MIN_HISTORY}"
            out.append(predict(conn, publication_id, kind="rule", metric=metric, horizon_hours=horizon, value=None,
                               actor=actor, evidence=ev, rule_version=RULE_VERSION))
            continue
        out.append(predict(conn, publication_id, kind="rule", metric=metric, horizon_hours=horizon,
                           value=statistics.median(vals), low=min(vals), high=max(vals),
                           range_basis=f"lowest and highest of {len(vals)} earlier videos; not a probability interval",
                           actor=actor, evidence=ev, rule_version=RULE_VERSION))
    return out


def current_predictions(conn, publication_id) -> list[dict]:
    """The latest prediction of each kind for each metric and horizon (a correction replaces its original)."""
    return conn.execute(
        "select * from prediction p where publication_id = %s and not exists (select 1 from prediction q where"
        " q.supersedes = p.id) order by metric, horizon_hours, created_at", (publication_id,)).fetchall()


def compare(conn, publication_id) -> list[dict]:
    """Each prediction beside what happened. `counts`: whether it may be scored. One written down here after the video went out
    may not, whatever it says about itself."""
    rows, out_at = [], _pub(conn, publication_id)["published_at"]
    for pr in current_predictions(conn, publication_id):
        a = actual(conn, publication_id, pr["metric"], pr["horizon_hours"])
        r = {"prediction_id": str(pr["id"]), "metric": pr["metric"], "horizon_hours": pr["horizon_hours"],
             "kind": pr["kind"], "predicted": pr["value"], "low": pr["low"], "high": pr["high"],
             "range_basis": pr["range_basis"], "made_at": pr["created_at"].isoformat(),
             "made_after_publication": pr["made_after_publication"], "actual": a["value"], "source": a.get("source"),
             "counts": not pr["made_after_publication"] and (out_at is None or pr["created_at"] < out_at)}
        if pr["value"] is None:
            r["status"] = "no prediction (unknown)"
        elif a["value"] is None:
            r["status"] = f"waiting: {a['why']}"
        else:
            r["status"] = "measured"
            r["error"] = a["value"] - pr["value"]
            r["ratio"] = a["value"] / pr["value"] if pr["value"] else None
            r["within_range"] = (pr["low"] <= a["value"] <= pr["high"]) if pr["low"] is not None else None
        rows.append(r)
    return rows


# -- autopsies ------------------------------------------------------------------------------

# YouTube's own names for where viewers came from, in words. SUBSCRIBER is the Home and Subscriptions feeds, not our subscribers.
SOURCE_NAMES = {"SUBSCRIBER": "Home and subscriptions feed", "RELATED_VIDEO": "Suggested videos", "YT_SEARCH": "YouTube search", "YT_CHANNEL": "Channel pages", "EXT_URL": "Other sites and apps",
                "NO_LINK_OTHER": "Direct or unknown", "NO_LINK_EMBEDDED": "Embedded players", "NOTIFICATION": "Notifications", "PLAYLIST": "Playlists", "YT_PLAYLIST_PAGE": "Playlist pages",
                "YT_OTHER_PAGE": "Other YouTube pages", "END_SCREEN": "End screens", "ANNOTATION": "Cards and annotations", "SHORTS": "Shorts feed", "HASHTAGS": "Hashtag pages",
                "CAMPAIGN_CARD": "Campaign cards", "ADVERTISING": "Adverts", "PROMOTED": "Promotions", "SOUND_PAGE": "Sound pages", "LIVE_REDIRECT": "Live redirects", "PRODUCT_PAGE": "Product pages"}


def source_name(k: str) -> str:
    return SOURCE_NAMES.get(k, k.replace("_", " ").capitalize())


def _median_hist(conn, p, metric, horizon):
    hist = _history(conn, p, metric, horizon)
    return (statistics.median([v for _, v in hist]) if len(hist) >= MIN_HISTORY else None), len(hist)


def _window(conn, yt_video_id, dimension) -> dict:
    return {r["dim_value"]: r for r in conn.execute(
        "select dim_value, metric, value, period_start, period_end, provisional, retrieved_at from metric_value where"
        " yt_video_id = %s and grain = 'window' and dimension = %s and metric = 'views'", (yt_video_id, dimension))}


def autopsy(conn, publication_id, *, actor: str = "autopsy") -> dict:
    p = _pub(conn, publication_id)
    findings, unsure = [], []
    if p["published_at_source"] != "youtube_api":
        unsure.append(f"Publish time comes from {p['published_at_source'] or 'nowhere'}, not from YouTube; hour-based figures may be offset.")

    def ev(metric, value, period, source=analytics.SOURCE):
        return {"metric": metric, "value": value, "period": period, "source": source}

    # 0. The diagnosis: the first weak step, or that nobody can tell.
    from . import diagnosis
    dx = diagnosis.diagnose(conn, publication_id)
    findings.append({"topic": "diagnosis", "strength": dx["code"], "claim": f"{dx['title']}. {dx['why']}", "evidence": [{"diagnosis": dx}]})

    # 1. What was predicted and what happened.
    for c in compare(conn, publication_id):
        if c["status"] == "measured":
            word = "inside" if c["within_range"] else ("outside" if c["within_range"] is False else "with no range for")
            findings.append({"topic": "prediction", "strength": "measured",
                             "claim": f"{c['metric']} at {c['horizon_hours']} h: predicted {c['predicted']:.4g}, actual "
                                      f"{c['actual']:.4g} ({word} the predicted range).",
                             "evidence": [ev(c["metric"], c["actual"], f"first {c['horizon_hours']} h"),
                                          {"prediction_id": c["prediction_id"], "made_at": c["made_at"],
                                           "kind": c["kind"]}]})
        else:
            unsure.append(f"{c['metric']} at {c['horizon_hours']} h: {c['status']}.")

    # 2. Launch strength against this channel's own earlier launches.
    a48 = actual(conn, publication_id, "views", 48)
    med, n = _median_hist(conn, p, "views", 48)
    if a48["value"] is None:
        unsure.append(f"Launch strength: {a48['why']}.")
    elif med is None:
        unsure.append(f"Launch strength: only {n} earlier video(s) with 48-hour views; need {MIN_HISTORY} to compare.")
    else:
        ratio = a48["value"] / med if med else None
        verdict = "strong" if ratio and ratio >= 1.5 else "weak" if ratio is not None and ratio <= 0.67 else "typical"
        findings.append({"topic": "launch", "strength": "comparison",
                         "claim": f"Launch was {verdict} for this channel: {a48['value']:.0f} views at 48 h against a median of "
                                  f"{med:.0f} over {n} earlier videos.",
                         "evidence": [ev("views", a48["value"], "first 48 h", "hourly snapshot"),
                                      {"channel_median": med, "videos": n, "calculated_by": "CreatorOS"}]})

    # 3. Showings, click rate and view length as measured. Whether any of it is weak is for the diagnosis, which weighs the sample.
    ctr = actual(conn, publication_id, CTR, 168)
    imp = actual(conn, publication_id, REACH, 168)
    ctr_med, n_ctr = _median_hist(conn, p, CTR, 168)
    if ctr["value"] is None or imp["value"] is None:
        unsure.append(f"Click-through rate: {ctr.get('why') or imp.get('why')}.")
    else:
        lo, hi = wilson(round(ctr["value"] * imp["value"]), round(imp["value"]))
        findings.append({"topic": "ctr", "strength": "measured",
                         "claim": f"Shown {imp['value']:,.0f} times in 7 days and {ctr['value']:.1%} clicked; counts this size fit a true rate of {lo:.1%} to {hi:.1%}."
                                  + (f" The middle of {n_ctr} earlier videos is {ctr_med:.1%}." if ctr_med is not None else f" Only {n_ctr} earlier video(s) to set it beside."),
                         "evidence": [ev(CTR, ctr["value"], "first 7 days"), ev(REACH, imp["value"], "first 7 days"),
                                      {"channel_median_ctr": ctr_med, "range_95": [lo, hi], "calculated_by": "CreatorOS"}]})

    # 4. How long people watched.
    avd = actual(conn, publication_id, "averageViewDuration", 168)
    avd_med, n_avd = _median_hist(conn, p, "averageViewDuration", 168)
    if avd["value"] is None:
        unsure.append(f"Retention: {avd['why']}.")
    else:
        findings.append({"topic": "retention", "strength": "measured",
                         "claim": f"Average view duration was {avd['value']:.0f} s"
                                  + (f"; the middle of {n_avd} earlier videos is {avd_med:.0f} s." if avd_med is not None else f"; too few earlier videos ({n_avd}) to set it beside.")
                                  + " Viewers from Suggested and from Home watch differently, so read each source alone.",
                         "evidence": [ev("averageViewDuration", avd["value"], "first 7 days"), {"channel_median_avd": avd_med, "calculated_by": "CreatorOS"}]})

    # 5. Where the views came from.
    srcs = _window(conn, p["yt_video_id"], "insightTrafficSourceType") if p["yt_video_id"] else {}
    total = sum(r["value"] for r in srcs.values())
    if total > 0:
        top = sorted(srcs.items(), key=lambda kv: -kv[1]["value"])[:3]
        r0 = top[0][1]
        findings.append({"topic": "traffic", "strength": "measured",
                         "claim": "Views came mostly from " + ", ".join(f"{source_name(k)} ({v['value'] / total:.0%})" for k, v in top)
                                  + ". Where views came from describes the launch; it does not explain it.",
                         "evidence": [ev(f"views by insightTrafficSourceType={k}", v["value"],
                                         f"{v['period_start']} to {v['period_end']} (Pacific)") for k, v in top]})
        if r0["provisional"]:
            unsure.append("Traffic-source figures include provisional days.")
    else:
        unsure.append("Traffic sources: none stored yet.")

    unsure.append("Autopsies describe what happened and what it coincided with. They do not prove causes.")
    record = conn.execute(
        "insert into autopsy (workspace_id, publication_id, rule_version, data_cutoff, findings, uncertainties,"
        " author_kind, author_ref) values (app_workspace(), %s, %s, now(), %s, %s, 'step', %s) returning id, created_at",
        (publication_id, AUTOPSY_VERSION, Jsonb(findings), Jsonb(unsure), actor)).fetchone()
    return {"autopsy_id": str(record["id"]), "publication_id": str(publication_id), "title": p["title"],
            "rule_version": AUTOPSY_VERSION, "findings": findings, "uncertainties": unsure, "disclosure": DISCLOSURE}


def review_due(conn, channel_id) -> int:
    """Run the day-7 and the day-28 look on every video that has reached them, once each. Called after a fetch. A look waits for the
    impressions figures, at most a week longer, since without them the first step cannot be read."""
    from . import diagnosis
    made = 0
    for p in conn.execute("select id, yt_video_id from publication where channel_id = %s and yt_video_id is not null and published_at is not null", (channel_id,)).fetchall():
        try:
            with conn.transaction():
                day, settled = diagnosis.stage(conn, p["id"])
                if day is None:
                    continue
                if any(x["day"] == day for x in diagnosis.kept(conn, p["id"])):
                    continue
                if actual(conn, p["id"], REACH, day * 24)["value"] is None and settled < day + 7:
                    continue
                autopsy(conn, p["id"], actor="day-7 and day-28 look")
                made += 1
        except Exception:  # noqa: BLE001 - a fetch must not be lost over a look at one video
            logging.getLogger("creatoros.ledger").exception("the look at %s failed", p["yt_video_id"])
    return made
