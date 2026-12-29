"""A stand-in for Google's OAuth server, the YouTube Data API and the YouTube Analytics API.

It answers in Google's response shapes and can be told to misbehave (refuse a metric, fail with
5xx, run out of quota, grant the wrong scopes or the wrong channel, refuse refreshes). Results from
tests against it are mocked results, not proof that the real APIs behave the same way.
"""
import datetime as dt
import secrets
import urllib.parse

import httpx

READ = "https://www.googleapis.com/auth/youtube.readonly https://www.googleapis.com/auth/yt-analytics.readonly"


class FakeGoogle:
    def __init__(self, channel="UC" + "c" * 22):
        self.channel, self.uploads = channel, "UU" + channel[2:]
        self.codes, self.access, self.refresh = {}, set(), set()
        self.revoked, self.calls = [], []
        self.granted_scope, self.give_refresh, self.refresh_ok = READ, True, True
        self.mine_channel = channel
        self.refuse, self.fail_5xx, self.quota_out, self.hidden = set(), 0, False, set()
        self.videos = {}      # id -> {"title", "published_at"}
        self.daily = {}       # (video id, date) -> {metric: value}
        self.traffic, self.retention, self.geo, self.counters = {}, {}, {}, {}
        self.competitors = {}  # channel id -> {"title", "subs", "videos": [(id, title, views, published)]}
        self.api_key = "fake-api-key"
        self.owner_of = {}    # video id -> owning channel, for videos the stand-in should vouch for
        self.senders = {}     # video id -> {sending video id: {"views", "estimatedMinutesWatched"}}
        self.reach_empty = False
        self.reach_jobs = {}  # Reporting API job id -> {"reportTypeId", "name"}
        self.reach_files = []  # {"id", "start", "end", "created", "rows": [(yyyymmdd, channel, video, impr, ctr)]}

    def add_reach_file(self, day: dt.date, rows, created: dt.datetime | None = None, header: str | None = None):
        start = dt.datetime.combine(day, dt.time(8), dt.timezone.utc)
        self.reach_files.append({"id": f"r{len(self.reach_files) + 1}", "start": start, "end": start + dt.timedelta(days=1),
                                 "created": created or start + dt.timedelta(days=2), "rows": rows, "header": header})

    def client(self):
        return httpx.Client(transport=httpx.MockTransport(self.handle))

    # -- helpers for tests ---------------------------------------------------------------
    def code(self):
        c = secrets.token_hex(8)
        self.codes[c] = True
        return c

    def add_video(self, vid, title, published_at):
        self.videos[vid] = {"title": title, "published_at": published_at}

    # -- the handler ---------------------------------------------------------------------
    def handle(self, req: httpx.Request) -> httpx.Response:
        url = req.url
        self.calls.append((req.method, url.host, url.path, dict(url.params)))
        if req.method != "GET" and url.host == "www.googleapis.com":
            return httpx.Response(405)
        if url.host == "oauth2.googleapis.com" and url.path == "/token":
            form = dict(urllib.parse.parse_qsl(req.content.decode()))
            if form["grant_type"] == "authorization_code":
                if not self.codes.pop(form.get("code"), None):
                    return httpx.Response(400, json={"error": "invalid_grant"})
                a, r = "ya29." + secrets.token_hex(8), "1//" + secrets.token_hex(12)
                self.access.add(a)
                self.refresh.add(r)
                body = {"access_token": a, "expires_in": 3599, "scope": self.granted_scope, "token_type": "Bearer"}
                if self.give_refresh:
                    body["refresh_token"] = r
                return httpx.Response(200, json=body)
            if form["grant_type"] == "refresh_token":
                if not self.refresh_ok or form["refresh_token"] not in self.refresh:
                    return httpx.Response(400, json={"error": "invalid_grant"})
                a = "ya29." + secrets.token_hex(8)
                self.access.add(a)
                return httpx.Response(200, json={"access_token": a, "expires_in": 3599, "scope": READ})
        if url.host == "oauth2.googleapis.com" and url.path == "/revoke":
            tok = dict(urllib.parse.parse_qsl(req.content.decode()))["token"]
            self.revoked.append(tok)
            self.refresh.discard(tok)
            return httpx.Response(200)
        p = dict(url.params)
        key = p.get("key")
        bearer = req.headers.get("authorization", "").removeprefix("Bearer ")
        if key is None and bearer not in self.access:
            return httpx.Response(401, json={"error": {"errors": [{"reason": "authError"}], "message": "Invalid Credentials"}})
        if key is not None and key != self.api_key:
            return httpx.Response(400, json={"error": {"errors": [{"reason": "keyInvalid"}]}})
        if self.quota_out:
            return httpx.Response(403, json={"error": {"errors": [{"reason": "quotaExceeded"}]}})
        if self.fail_5xx:
            self.fail_5xx -= 1
            return httpx.Response(503, json={"error": {"errors": [{"reason": "backendError"}]}})
        if url.host == "www.googleapis.com":
            return self.data_api(url.path.rsplit("/", 1)[1], p, key)
        if url.host == "youtubereporting.googleapis.com":
            return self.reporting(req)
        if url.host == "youtubeanalytics.googleapis.com":
            return self.analytics(p)
        return httpx.Response(404)

    def data_api(self, ep, p, key):
        if ep == "channels":
            if key:
                c = self.competitors[p["id"]]
                return httpx.Response(200, json={"items": [{"id": p["id"], "snippet": {"title": c["title"]},
                    "statistics": {"subscriberCount": str(c["subs"]), "videoCount": str(len(c["videos"]))},
                    "contentDetails": {"relatedPlaylists": {"uploads": "UU" + p["id"][2:]}}}]})
            return httpx.Response(200, json={"items": [{"id": self.mine_channel, "snippet": {"title": "Character Trial"},
                "contentDetails": {"relatedPlaylists": {"uploads": self.uploads}}}]})
        if ep == "playlistItems":
            if key:
                c = self.competitors["UC" + p["playlistId"][2:]]
                return httpx.Response(200, json={"items": [{"contentDetails": {"videoId": v[0]}} for v in c["videos"]]})
            return httpx.Response(200, json={"items": [
                {"contentDetails": {"videoId": vid, "videoPublishedAt": v["published_at"].isoformat().replace("+00:00", "Z")},
                 "snippet": {"title": v["title"]}} for vid, v in self.videos.items()]})
        if ep == "videos":
            ids = p["id"].split(",")
            if key:
                allv = {v[0]: v for c in self.competitors.values() for v in c["videos"]}
                return httpx.Response(200, json={"items": [{"id": i, "snippet": {"title": allv[i][1],
                    "publishedAt": allv[i][3]}, "statistics": {"viewCount": str(allv[i][2])}} for i in ids if i in allv]})
            return httpx.Response(200, json={"items": [{"id": i, "statistics": self.counters.get(i, {}),
                                                        "snippet": {"channelId": self.owner_of.get(i, self.channel)}}
                                                       for i in ids if i in self.videos or i in self.owner_of]})
        return httpx.Response(404)

    def reporting(self, req):
        path, iso = req.url.path, lambda t: t.isoformat().replace("+00:00", "Z")
        if path == "/v1/jobs" and req.method == "GET":
            return httpx.Response(200, json={"jobs": [{"id": k, **v} for k, v in self.reach_jobs.items()]})
        if path == "/v1/jobs" and req.method == "POST":
            import json
            body = json.loads(req.content)
            jid = "job" + secrets.token_hex(4)
            self.reach_jobs[jid] = body
            return httpx.Response(200, json={"id": jid, **body})
        if path.startswith("/v1/jobs/") and req.method == "DELETE":
            jid = path.rsplit("/", 1)[1]
            return httpx.Response(200, json={}) if self.reach_jobs.pop(jid, None) else httpx.Response(404)
        if path.endswith("/reports") and req.method == "GET":
            jid = path.split("/")[3]
            if jid not in self.reach_jobs:
                return httpx.Response(404, json={"error": {"status": "NOT_FOUND"}})
            return httpx.Response(200, json={"reports": [
                {"id": f["id"], "jobId": jid, "startTime": iso(f["start"]), "endTime": iso(f["end"]),
                 "createTime": iso(f["created"]), "downloadUrl": f"https://youtubereporting.googleapis.com/v1/media/{f['id']}?alt=media"}
                for f in self.reach_files]})
        if path.startswith("/v1/media/") and req.method == "GET":
            if req.url.params.get("alt") != "media" or self.reach_empty:
                return httpx.Response(200, text="")         # what the real service gave 46 times when the address lost its "?alt=media"
            f = next(x for x in self.reach_files if x["id"] == path.rsplit("/", 1)[1])
            lines = [f.get("header") or "date,channel_id,video_id,video_thumbnail_impressions,video_thumbnail_impressions_ctr"]
            lines += [",".join(str(c) for c in r) for r in f["rows"]]
            return httpx.Response(200, text="\n".join(lines) + "\n")
        return httpx.Response(405)

    def analytics(self, p):
        metrics = p["metrics"].split(",")
        dims = p.get("dimensions", "").split(",")
        filt = p.get("filters", "").split(";")
        named = set(metrics) | set(dims) | ({"views_total"} if dims == ["video"] else set())
        if any(m.startswith("videoThumbnail") for m in metrics) or self.refuse & named:
            return httpx.Response(400, json={"error": {"errors": [{"reason": "badRequest"}],
                                                       "message": "Unknown identifier (videoThumbnailImpressions)"}})
        dims = p.get("dimensions", "").split(",")
        start, end = dt.date.fromisoformat(p["startDate"]), dt.date.fromisoformat(p["endDate"])
        vids = filt[0].removeprefix("video==").split(",") if "filters" in p else None
        heads = [{"name": d, "columnType": "DIMENSION"} for d in dims] + [{"name": m, "columnType": "METRIC"} for m in metrics]
        rows = []
        if dims == ["day"]:
            days = sorted({d for (_, d) in self.daily if start <= d <= end})
            for d in days:
                row = [d.isoformat()]
                for m in metrics:
                    vals = [v.get(m) for (vid, dd), v in self.daily.items() if dd == d and v.get(m) is not None]
                    row.append(sum(vals) if vals else None)
                rows.append(row)
        elif dims == ["day", "video"]:
            for (vid, d), v in sorted(self.daily.items()):
                if vid in vids and start <= d <= end and any(m in v for m in metrics) and (vid, d) not in self.hidden:
                    rows.append([d.isoformat(), vid] + [v.get(m) for m in metrics])
        elif dims == ["video"]:
            tot = sum(v.get("views", 0) for (vid, d), v in self.daily.items() if vid in vids and start <= d <= end)
            rows = [[vids[0], tot]] if tot else []      # like YouTube: no activity, no row
        elif dims == ["insightTrafficSourceType"]:
            rows = [[k, *[val.get(m) for m in metrics]] for k, val in self.traffic.get(vids[0], {}).items()]
        elif dims == ["insightTrafficSourceDetail"]:
            assert filt[1:] == ["insightTrafficSourceType==RELATED_VIDEO"] and int(p["maxResults"]) <= 25
            got = sorted(self.senders.get(vids[0], {}).items(), key=lambda kv: -kv[1]["views"])[:int(p["maxResults"])]
            rows = [[k, *[val.get(m) for m in metrics]] for k, val in got]
        elif dims == ["elapsedVideoTimeRatio"]:
            rows = [[r, a, b] for r, a, b in self.retention.get(vids[0], [])]
        elif dims == ["country"]:
            rows = [[k, *[val.get(m) for m in metrics]] for k, val in self.geo.get(vids[0], {}).items()]
        return httpx.Response(200, json={"kind": "youtubeAnalytics#resultTable", "columnHeaders": heads, "rows": rows})
