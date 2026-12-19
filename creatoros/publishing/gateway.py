"""The YouTube write gateway: every publishing request to Google goes through here, and each one is written to the
quota ledger with its documented cost before the answer is used.

Quota costs (developers.google.com/youtube/v3/determine_quota_cost, read 19 Dec 2026): videos.insert has its own
bucket (100 calls a day, 1 unit a call); all other methods share 10,000 units a day; quotas reset at midnight
Pacific time; even an invalid request costs at least one unit. The upload's data and status requests on the
session URI are part of videos.insert and carry no separate documented cost; they are recorded at 0 units with
basis 'no_quota_cost'. A request whose cost would exceed today's configured quota is not sent at all.
"""
from __future__ import annotations

import json
import uuid

import httpx
from psycopg.types.json import Jsonb

from .. import youtube
from ..youtube import NeedsReauth, QuotaExhausted, YouTubeError

API = "https://www.googleapis.com/youtube/v3/"
UPLOAD = "https://www.googleapis.com/upload/youtube/v3/"
COST = {"videos.insert": ("video_uploads", 1), "videos.list": ("default", 1), "videos.update": ("default", 50),
        "thumbnails.set": ("default", 50), "captions.insert": ("default", 400), "captions.update": ("default", 450),
        "captions.list": ("default", 50), "playlists.list": ("default", 1), "playlistItems.list": ("default", 1),
        "playlistItems.insert": ("default", 50), "channels.list": ("default", 1), "upload.data": ("default", 0),
        "upload.status": ("default", 0)}
DEFAULT_LIMITS = {"default": (10000, "units"), "video_uploads": (100, "calls")}
DOC = "developers.google.com/youtube/v3/determine_quota_cost (read 19 Dec 2026)"


class Interrupted(YouTubeError):
    """The connection dropped before an answer arrived: the outcome is unknown and must be reconciled."""


def limit(conn, bucket) -> tuple[int, str]:
    r = conn.execute("select daily_limit, source from quota_config where bucket = %s order by created_at desc limit 1",
                     (bucket,)).fetchone()
    return (r["daily_limit"], r["source"]) if r else (DEFAULT_LIMITS[bucket][0], f"Google's documented default ({DOC})")


def used_today(conn, bucket, target) -> int:
    return conn.execute("select coalesce(sum(units), 0) as u from quota_call where day_pt = %s and bucket = %s and target = %s",
                        (youtube.today_pt(), bucket, target)).fetchone()["u"]


def record(conn, *, method, target, outcome, status=None, channel_id=None, job_id=None, retry_of=None,
           actor=("step", "publish.gateway")) -> str:
    bucket, units = COST.get(method, ("default", 1))
    basis = "no_quota_cost" if units == 0 else "documented_cost"
    return str(conn.execute(
        "insert into quota_call (workspace_id, day_pt, channel_id, job_id, method, bucket, units, basis, target, outcome,"
        " http_status, retry_of, author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,"
        " %s, %s, %s) returning id", (youtube.today_pt(), channel_id, job_id, method, bucket, units, basis, target, outcome,
                                       status, retry_of, *actor)).fetchone()["id"])


class Gateway:
    def __init__(self, conn, http: httpx.Client, *, target: str, token: str, channel_id=None, job_id=None):
        if target not in ("youtube", "simulator"):
            raise ValueError("unknown target")
        if target == "youtube" and conn.execute("select publishing_locked() as l").fetchone()["l"]:
            raise PermissionError("publishing is locked; no request may be sent to YouTube")
        self.conn, self.http, self.target, self.token = conn, http, target, token
        self.channel_id, self.job_id = channel_id, job_id

    def _check(self, method):
        bucket, units = COST[method]
        lim, _ = limit(self.conn, bucket)
        if units and used_today(self.conn, bucket, self.target) + units > lim:
            raise QuotaExhausted(f"{method} needs {units} unit(s) but today's {bucket} quota ({lim}) would be exceeded;"
                                 " it resets at midnight Pacific time", 403, "quotaExceeded")

    def send(self, method: str, verb: str, url: str, *, params=None, headers=None, content=None, json_body=None,
             ok=(200, 201)) -> httpx.Response:
        self._check(method)
        h = {"Authorization": f"Bearer {self.token}", **(headers or {})}
        try:
            r = self.http.request(verb, url, params=params, headers=h, content=content, json=json_body, timeout=120)
        except httpx.HTTPError as e:
            record(self.conn, method=method, target=self.target, outcome="network_error", channel_id=self.channel_id,
                   job_id=self.job_id)
            raise Interrupted(f"{method}: connection lost ({type(e).__name__}); outcome unknown", None, "network") from e
        reason = youtube._reason(r)
        quota = r.status_code == 403 and ("quotaExceeded" in reason or "dailyLimitExceeded" in reason)
        record(self.conn, method=method, target=self.target, channel_id=self.channel_id, job_id=self.job_id,
               outcome="ok" if r.status_code in ok or r.status_code == 308 else "quota_error" if quota else "error",
               status=r.status_code)
        if r.status_code in ok or r.status_code == 308:
            return r
        if r.status_code == 401:
            raise NeedsReauth(f"{method}: Google refused the access token", 401, reason)
        if quota:
            raise QuotaExhausted(f"{method}: YouTube says the daily quota is used up", 403, reason)
        raise YouTubeError(f"{method}: YouTube answered {r.status_code} ({reason})", r.status_code, reason)

    # -- the calls publishing uses -------------------------------------------------------------------------------
    def my_channel(self) -> dict:
        items = self.send("channels.list", "GET", API + "channels",
                          params={"part": "id,contentDetails", "mine": "true"}).json().get("items") or []
        if len(items) != 1:
            raise YouTubeError(f"the grant reaches {len(items)} channels, not exactly one")
        return items[0]

    def start_upload(self, body: dict, size: int, mime="video/mp4") -> str:
        r = self.send("videos.insert", "POST", UPLOAD + "videos",
                      params={"uploadType": "resumable", "part": ",".join(k for k in body if k != "id")},
                      headers={"X-Upload-Content-Length": str(size), "X-Upload-Content-Type": mime}, json_body=body,
                      ok=(200,))
        loc = r.headers.get("location")
        if not loc or not loc.startswith(UPLOAD):
            raise YouTubeError("YouTube did not return an upload session")
        return loc

    def session_status(self, uri: str, size: int) -> tuple[str, object]:
        """('done', video) | ('partial', next_byte) | ('expired', None). Raises Interrupted when unknown."""
        try:
            r = self.send("upload.status", "PUT", uri, headers={"Content-Range": f"bytes */{size}", "Content-Length": "0"},
                          ok=(200, 201))
        except YouTubeError as e:
            if e.status == 404:
                return "expired", None
            raise
        if r.status_code in (200, 201):
            return "done", r.json()
        rng = r.headers.get("range")
        return "partial", int(rng.split("-")[1]) + 1 if rng else 0

    def send_chunk(self, uri: str, data: bytes, start: int, size: int) -> tuple[str, object]:
        end = start + len(data) - 1
        r = self.send("upload.data", "PUT", uri, headers={"Content-Range": f"bytes {start}-{end}/{size}"}, content=data,
                      ok=(200, 201))
        if r.status_code in (200, 201):
            return "done", r.json()
        rng = r.headers.get("range")
        return "partial", int(rng.split("-")[1]) + 1 if rng else 0

    def video(self, vid: str, parts="snippet,status,localizations,processingDetails") -> dict | None:
        items = self.send("videos.list", "GET", API + "videos", params={"part": parts, "id": vid}).json().get("items") or []
        return items[0] if items else None

    def find_by_marker(self, uploads_playlist: str, marker: str, look=50) -> str | None:
        """Reconciliation: is a video carrying this job's marker already on the channel?"""
        items = self.send("playlistItems.list", "GET", API + "playlistItems",
                          params={"part": "snippet", "playlistId": uploads_playlist, "maxResults": look}).json()
        ids = [i["snippet"]["resourceId"]["videoId"] for i in items.get("items", [])]
        if not ids:
            return None
        vids = self.send("videos.list", "GET", API + "videos", params={"part": "snippet", "id": ",".join(ids)}).json()
        for v in vids.get("items", []):
            if marker in (v.get("snippet", {}).get("tags") or []):
                return v["id"]
        return None

    def set_thumbnail(self, vid: str, data: bytes, mime: str) -> dict:
        return self.send("thumbnails.set", "POST", UPLOAD + "thumbnails/set", params={"videoId": vid},
                         headers={"Content-Type": mime}, content=data).json()

    def put_caption(self, vid: str, language: str, name: str, srt: bytes, existing_id: str | None = None) -> dict:
        boundary = "cos" + uuid.uuid4().hex
        meta = {"id": existing_id} if existing_id else {"snippet": {"videoId": vid, "language": language, "name": name,
                                                                    "isDraft": False}}
        body = (f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{json.dumps(meta)}\r\n"
                f"--{boundary}\r\nContent-Type: application/octet-stream\r\n\r\n").encode() + srt + f"\r\n--{boundary}--".encode()
        method = "captions.update" if existing_id else "captions.insert"
        return self.send(method, "PUT" if existing_id else "POST", UPLOAD + "captions",
                         params={"part": "snippet", "uploadType": "multipart"},
                         headers={"Content-Type": f"multipart/related; boundary={boundary}"}, content=body).json()

    def captions(self, vid: str) -> list[dict]:
        return self.send("captions.list", "GET", API + "captions", params={"part": "snippet", "videoId": vid}).json().get("items", [])

    def playlist(self, pid: str) -> dict | None:
        items = self.send("playlists.list", "GET", API + "playlists", params={"part": "snippet", "id": pid}).json().get("items")
        return items[0] if items else None

    def in_playlist(self, pid: str, vid: str) -> bool:
        r = self.send("playlistItems.list", "GET", API + "playlistItems",
                      params={"part": "snippet", "playlistId": pid, "videoId": vid})
        return bool(r.json().get("items"))

    def add_to_playlist(self, pid: str, vid: str) -> dict:
        return self.send("playlistItems.insert", "POST", API + "playlistItems", params={"part": "snippet"},
                         json_body={"snippet": {"playlistId": pid, "resourceId": {"kind": "youtube#video", "videoId": vid}}}).json()


def report(conn, *, target="youtube", days=7) -> dict:
    """Which operations used the most quota, today's use against the configured limits, failures and retries."""
    today = youtube.today_pt()
    by = conn.execute("select method, bucket, count(*) as calls, sum(units) as units, count(*) filter (where outcome <> 'ok')"
                      " as failed, count(*) filter (where outcome = 'quota_error') as quota_errors, count(*) filter"
                      " (where retry_of is not null) as retries from quota_call where target = %s and day_pt > %s"
                      " group by method, bucket order by units desc, calls desc",
                      (target, today - __import__("datetime").timedelta(days=days))).fetchall()
    out = {"target": target, "day_pt": str(today), "buckets": {}, "by_method": [dict(r) for r in by],
           "costs_source": DOC, "note": "units are Google's documented costs per request sent; Google's own console"
                                       " is the confirmed figure"}
    for b in ("default", "video_uploads"):
        lim, src = limit(conn, b)
        used = used_today(conn, b, target)
        out["buckets"][b] = {"used": used, "limit": lim, "remaining": max(0, lim - used), "limit_source": src,
                             "unit": DEFAULT_LIMITS[b][1]}
    return out


def set_limit(conn, bucket, daily_limit, *, person, source):
    from ..review.common import ask
    ask(conn, "publish.quota.config", ("person", person), subject_id=bucket)
    conn.execute("insert into quota_config (workspace_id, bucket, daily_limit, unit, source, author_kind, author_ref)"
                 " values (app_workspace(), %s, %s, %s, %s, 'person', %s)",
                 (bucket, daily_limit, DEFAULT_LIMITS[bucket][1], source, person))


__all__ = ["Gateway", "Interrupted", "NeedsReauth", "QuotaExhausted", "YouTubeError", "Jsonb"]
