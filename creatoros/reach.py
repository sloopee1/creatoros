"""Thumbnail impressions and impressions CTR from YouTube's Reporting API (approved 18 Dec 2026).

The Analytics API does not serve these two figures. YouTube writes them into daily CSV files
("reach basic" report) once a reporting job exists on the channel. Switching on creates that job;
switching off deletes it at Google. Each fetch imports any new files. A new job also brings YouTube's
files for the 30 days before it was created. Files are kept by YouTube for 30 to 60 days, so each is
imported once and recorded.

Rows for another channel are skipped. Figures are stored as YouTube gives them, as day figures per
video, with the Reporting API named as the source; nothing is computed here.
"""
from __future__ import annotations

import csv
import datetime as dt
import io

from . import audit
from .analytics import Run, store
from .youtube import REPORTING_API, GoogleAPI, OAuthApp, YouTubeError, access_token

REPORT_TYPE = "channel_reach_basic_a1"
SOURCE = "YouTube Reporting API v1 (channel_reach_basic_a1)"
COLUMNS = {"video_thumbnail_impressions": "videoThumbnailImpressions",
           "video_thumbnail_impressions_ctr": "videoThumbnailImpressionsClickRate"}


class ReachError(Exception):
    pass


def _grant(conn, channel_id):
    g = conn.execute("select * from youtube_grant where channel_id = %s and access = 'read' and status = 'active'",
                     (channel_id,)).fetchone()
    if g is None:
        raise ReachError("connect this channel to YouTube first")
    return g


def job(conn, channel_id):
    return conn.execute("select * from reach_job where channel_id = %s and status = 'on'", (channel_id,)).fetchone()


def switch_on(conn, app: OAuthApp, api: GoogleAPI, channel_id, *, user: dict) -> dict:
    """Owner only. Reuses a reach job already on the channel at Google rather than making a second."""
    if user["role"] != "owner":
        raise ReachError("only the owner can switch the impressions report on")
    if (j := job(conn, channel_id)) is not None:
        return {"status": "already on", "since": j["created_at"].isoformat()}
    g = _grant(conn, channel_id)
    tok = access_token(conn, app, g)
    existing = [x for x in api.get(REPORTING_API + "jobs", {}, token=tok).get("jobs", [])
                if x.get("reportTypeId") == REPORT_TYPE]
    if existing:
        gid, made = existing[0]["id"], False
    else:
        gid, made = api.reporting_job("POST", token=tok, body={"reportTypeId": REPORT_TYPE,
                                                               "name": "CreatorOS reach"})["id"], True
    row = conn.execute("insert into reach_job (workspace_id, channel_id, report_type, google_job_id, author_kind,"
                       " author_ref) values (app_workspace(), %s, %s, %s, 'person', %s) returning *",
                       (channel_id, REPORT_TYPE, gid, str(user["user_id"]))).fetchone()
    audit.append(conn, actor_kind="person", actor_ref=str(user["user_id"]), action="youtube.reach.on",
                 subject=str(channel_id), detail={"google_job_id": gid, "created_at_google": made,
                                                  "youtube_channel_id": g["youtube_channel_id"]})
    return {"status": "on", "created_at_google": made, "since": row["created_at"].isoformat()}


def switch_off(conn, app: OAuthApp, api: GoogleAPI, channel_id, *, user: dict) -> dict:
    if user["role"] != "owner":
        raise ReachError("only the owner can switch the impressions report off")
    j = job(conn, channel_id)
    if j is None:
        return {"status": "already off"}
    deleted = False
    try:
        tok = access_token(conn, app, _grant(conn, channel_id))
        api.reporting_job("DELETE", token=tok, job_id=j["google_job_id"])
        deleted = True
    except (YouTubeError, ReachError) as e:     # still switch off here; say what happened at Google
        why = str(e)
    conn.execute("update reach_job set status = 'off', switched_off_at = now() where id = %s", (j["id"],))
    audit.append(conn, actor_kind="person", actor_ref=str(user["user_id"]), action="youtube.reach.off",
                 subject=str(channel_id), detail={"google_job_id": j["google_job_id"], "deleted_at_google": deleted,
                                                  **({} if deleted else {"why": why})})
    return {"status": "off", "deleted_at_google": deleted}


def _t(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


def import_new(run: Run, api: GoogleAPI, token: str, channel_id, youtube_channel_id: str) -> dict:
    """Import every report file not yet imported, oldest first so a regenerated file wins."""
    conn = run.conn
    j = job(conn, channel_id)
    if j is None:
        return {"files": 0}
    reports, page = [], None
    for _ in range(20):
        res = api.get(REPORTING_API + f"jobs/{j['google_job_id']}/reports", {**({"pageToken": page} if page else {})},
                      token=token)
        reports += res.get("reports", [])
        page = res.get("nextPageToken")
        if not page:
            break
    # A file imported before its contents were recorded (file_bytes null) is checked again. So is one of zero bytes: YouTube
    # writes a heading line even for a day without data, so an empty file means it was not really read.
    seen = {r["google_report_id"]: r for r in conn.execute(
        "select id, google_report_id, file_bytes, start_time, google_created from reach_report where reach_job_id = %s", (j["id"],))}
    newest = {}                                      # the newest file really read, for each period
    for r in seen.values():
        if r["file_bytes"]:
            newest[r["start_time"]] = max(r["google_created"], newest.get(r["start_time"], r["google_created"]))
    files = rechecked = 0
    unread = []
    for rep in sorted(reports, key=lambda r: r["createTime"]):
        old = seen.get(rep["id"])
        if old is not None and old["file_bytes"]:
            continue
        got_file = api.get(rep["downloadUrl"], {}, token=token, raw=True)
        text = got_file["text"]
        if not text:
            unread.append(f'{got_file["status"]}, {got_file["type"]}')
        late = _t(rep["createTime"]) < newest.get(_t(rep["startTime"]), _t(rep["createTime"]))   # YouTube replaced it: its figures are out of date
        lines = [ln for ln in text.splitlines() if ln.strip()]
        stored = skipped = unmatched = 0
        for row in csv.DictReader(io.StringIO(text)):
            if row.get("channel_id") != youtube_channel_id or not row.get("video_id"):
                skipped += 1
                continue
            if late:
                continue
            day = dt.datetime.strptime(row["date"], "%Y%m%d").date()
            got = 0
            for col, metric in COLUMNS.items():
                if row.get(col) not in (None, ""):
                    store(run, channel_id=channel_id, yt_video_id=row["video_id"], grain="day", start=day, end=day,
                          metric=metric, value=float(row[col]), source=SOURCE)
                    stored += 1
                    got += 1
            if not got:
                unmatched += 1                    # a row for this channel whose columns we do not recognise
        info = (len(text.encode()), (lines[0][:500] if lines else ""), max(0, len(lines) - 1), unmatched)
        if old is not None:
            conn.execute("update reach_report set rows_stored = %s, rows_skipped = %s, file_bytes = %s, header = %s,"
                         " data_lines = %s, rows_unmatched = %s where id = %s", (stored, skipped, *info, old["id"]))
            rechecked += 1
            continue
        conn.execute("insert into reach_report (workspace_id, reach_job_id, google_report_id, start_time, end_time,"
                     " google_created, rows_stored, rows_skipped, file_bytes, header, data_lines, rows_unmatched,"
                     " author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,"
                     " 'step', 'reach')",
                     (j["id"], rep["id"], _t(rep["startTime"]), _t(rep["endTime"]), _t(rep["createTime"]), stored, skipped, *info))
        files += 1
    if unread:                                       # said with what YouTube answered, never guessed at
        run.error("impressions files", YouTubeError(f"{len(unread)} file(s) came back with 0 bytes (answer: {'; '.join(sorted(set(unread))[:3])})"))
    return {"files": files, "rechecked": rechecked, "unread": len(unread)}


def status(conn, channel_id) -> dict:
    j = job(conn, channel_id)
    if j is None:
        return {"on": False}
    last = conn.execute("select max(end_time) as upto, count(*) as files, count(*) filter (where rows_stored > 0) as with_rows,"
                        " count(*) filter (where file_bytes > 0 and data_lines = 0) as empty,"
                        " count(*) filter (where file_bytes = 0) as unread,"
                        " count(*) filter (where file_bytes is null) as unchecked, coalesce(sum(rows_unmatched), 0) as unmatched"
                        " from reach_report where reach_job_id = %s", (j["id"],)).fetchone()
    return {"on": True, "since": j["created_at"], "files": last["files"], "data_up_to": last["upto"],
            "files_with_figures": last["with_rows"], "empty_files": last["empty"], "unread_files": last["unread"], "unchecked_files": last["unchecked"],
            "unrecognised_rows": last["unmatched"]}
