"""A built-in stand-in for Google's OAuth server and the YouTube Data API write methods.

It answers at Google's own addresses in Google's response shapes, so the publishing code is the same code that
would talk to YouTube; only the transport differs. It never touches the network. It can be told to fail the
ways the real service can: dropped connections mid-upload, a lost final response (the upload finished but the
caller never heard), expired upload sessions, quota exhaustion, 5xx errors, refused refreshes, a token that
belongs to another channel, refused custom thumbnails, missing or foreign playlists.

Results from it are simulated results, not proof that YouTube behaves the same way.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import secrets
import urllib.parse

import httpx

UPLOAD_SCOPE = "https://www.googleapis.com/auth/youtube.upload"
FORCE_SSL = "https://www.googleapis.com/auth/youtube.force-ssl"


def _err(status, reason, message=""):
    return httpx.Response(status, json={"error": {"code": status, "message": message or reason,
                                                  "errors": [{"reason": reason, "message": message or reason}]}})


class SimYouTube:
    def __init__(self):
        self.access, self.refresh, self.codes = {}, {}, {}   # token -> (channel, scopes)
        self.videos, self.sessions, self.playlists, self.captions = {}, {}, {}, {}
        self.calls, self.revoked = [], []
        self.blobs = {}                # video id -> the bytes that arrived
        self.drop_at = None            # byte offset: the connection drops once when the upload passes it
        self.lose_final_response = False
        self.expire_sessions = False
        self.quota_out = set()         # method names answering quotaExceeded
        self.fail_5xx = {}             # method name -> how many 503s to give first
        self.refresh_ok = True
        self.thumbnail_forbidden = False
        self.channel_of_token = {}     # override: token -> another channel (a wrong-account sign-in)
        self.granted_scope = f"{FORCE_SSL} {UPLOAD_SCOPE}"

    def client(self):
        return httpx.Client(transport=httpx.MockTransport(self.handle))

    # -- helpers for tests and demos ----------------------------------------------------------------------
    def issue(self, channel, scopes=None):
        # Tokens carry their channel, so a simulator in another process (the gateway worker) recognises them too.
        a, r = f"sim-at.{channel}.{secrets.token_hex(8)}", f"sim-rt.{channel}.{secrets.token_hex(10)}"
        sc = tuple(sorted((scopes or self.granted_scope).split()))
        self.access[a] = (channel, sc)
        self.refresh[r] = (channel, sc)
        return {"access_token": a, "refresh_token": r, "expires_in": 3599, "scope": " ".join(sc)}

    def uploaded_bytes(self, vid):
        return self.blobs.get(vid, b"")

    def _decode(self, tok, prefix):
        parts = (tok or "").split(".")
        if (tok or "").startswith(prefix) and len(parts) == 3 and parts[1].startswith("UC") and tok not in self.revoked:
            return (parts[1], tuple(sorted(self.granted_scope.split())))
        return None

    def code(self, channel):
        c = secrets.token_hex(8)
        self.codes[c] = channel
        return c

    def add_playlist(self, pid, channel, title="Playlist"):
        self.playlists[pid] = {"channel": channel, "title": title, "items": []}

    def method_of(self, req: httpx.Request) -> str:
        p = req.url.path
        if "/upload/youtube/v3/videos" in p:
            return "upload.status" if req.method == "PUT" else "videos.insert"
        for name in ("thumbnails", "captions", "playlistItems", "playlists", "videos", "channels"):
            if f"/{name}" in p:
                verb = {"GET": "list", "POST": "insert", "PUT": "update", "DELETE": "delete"}[req.method]
                return f"{name}.set" if name == "thumbnails" else f"{name}.{verb}"
        return p

    # -- the handler -----------------------------------------------------------------------------------------
    def handle(self, req: httpx.Request) -> httpx.Response:
        u = req.url
        self.calls.append((req.method, u.path, dict(u.params)))
        if u.host == "oauth2.googleapis.com":
            form = dict(urllib.parse.parse_qsl(req.content.decode()))
            if u.path == "/revoke":
                self.revoked.append(form.get("token"))
                self.refresh.pop(form.get("token"), None)
                return httpx.Response(200)
            if form.get("grant_type") == "authorization_code":
                ch = self.codes.pop(form.get("code"), None)
                if ch is None:
                    return httpx.Response(400, json={"error": "invalid_grant"})
                return httpx.Response(200, json={**self.issue(ch), "token_type": "Bearer"})
            if form.get("grant_type") == "refresh_token":
                got = self.refresh.get(form.get("refresh_token")) or self._decode(form.get("refresh_token"), "sim-rt.")
                if not self.refresh_ok or got is None:
                    return httpx.Response(400, json={"error": "invalid_grant"})
                a = f"sim-at.{got[0]}.{secrets.token_hex(8)}"
                self.access[a] = got
                return httpx.Response(200, json={"access_token": a, "expires_in": 3599, "scope": " ".join(got[1])})
            return httpx.Response(400, json={"error": "unsupported_grant_type"})
        if u.host != "www.googleapis.com":
            return httpx.Response(404)
        tok = req.headers.get("authorization", "").removeprefix("Bearer ").strip()
        if tok not in self.access and self._decode(tok, "sim-at."):
            self.access[tok] = self._decode(tok, "sim-at.")
        if tok not in self.access:
            return _err(401, "authError", "Invalid Credentials")
        channel, scopes = self.access[tok]
        channel = self.channel_of_token.get(tok, channel)
        m = self.method_of(req)
        if m in self.quota_out:
            return _err(403, "quotaExceeded", "The request cannot be completed because you have exceeded your quota.")
        if self.fail_5xx.get(m, 0) > 0:
            self.fail_5xx[m] -= 1
            return _err(503, "backendError")
        if m not in ("channels.list", "videos.list", "playlists.list", "playlistItems.list") and not (
                set(scopes) & {UPLOAD_SCOPE, FORCE_SSL}):
            return _err(403, "insufficientPermissions", "Request had insufficient authentication scopes.")
        p = dict(u.params)
        if m == "channels.list":
            return httpx.Response(200, json={"items": [{"id": channel, "contentDetails": {"relatedPlaylists":
                                                                                          {"uploads": "UU" + channel[2:]}}}]})
        if m == "videos.insert":
            body = json.loads(req.content or b"{}")
            st = body.get("status", {})
            if st.get("publishAt") and st.get("privacyStatus") != "private":
                return _err(400, "invalidPublishAt", "publishAt can only be set on private videos")
            sid = secrets.token_hex(10)
            self.sessions[sid] = {"channel": channel, "body": body, "total": int(req.headers["x-upload-content-length"]),
                                  "data": b"", "video": None}
            loc = f"https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&upload_id={sid}"
            return httpx.Response(200, headers={"Location": loc})
        if m == "upload.status":
            s = self.sessions.get(p.get("upload_id"))
            if s is None or self.expire_sessions:
                return _err(404, "notFound", "upload session expired")
            rng = req.headers.get("content-range", "")
            if rng.startswith("bytes */"):
                return self._finished(s) if s["video"] else self._partial(s)
            a, b, total = map(int, re.match(r"bytes (\d+)-(\d+)/(\d+)", rng).groups())
            if a != len(s["data"]):
                return self._partial(s)
            chunk = req.content
            if self.drop_at is not None and len(s["data"]) < self.drop_at <= len(s["data"]) + len(chunk):
                s["data"] += chunk[: self.drop_at - len(s["data"])]
                self.drop_at = None
                raise httpx.ReadError("connection reset by peer (simulated)")
            s["data"] += chunk
            if len(s["data"]) < s["total"]:
                return self._partial(s)
            vid = "sim" + secrets.token_hex(4)
            self.blobs[vid] = bytes(s["data"])
            body = s["body"]
            st = dict(body.get("status", {}))
            self.videos[vid] = {"channel": s["channel"], "snippet": {**body.get("snippet", {}), "channelId": s["channel"]},
                                "status": {**st, "uploadStatus": "uploaded"}, "localizations": body.get("localizations", {}),
                                "paidProductPlacementDetails": body.get("paidProductPlacementDetails", {}),
                                "sha256": hashlib.sha256(s["data"]).hexdigest(), "thumbnail": None,
                                "created": dt.datetime.now(dt.timezone.utc)}
            s["video"] = vid
            if self.lose_final_response:
                self.lose_final_response = False
                raise httpx.ReadError("the response was lost (simulated)")
            return self._finished(s)
        if m == "videos.list":
            out = []
            for vid in (p.get("id") or "").split(","):
                v = self.videos.get(vid)
                if v is None:
                    continue
                item = {"id": vid, "snippet": dict(v["snippet"]), "status": {k: x for k, x in v["status"].items()
                                                                              if k != "containsSyntheticMedia"},
                        "localizations": v["localizations"], "processingDetails": {"processingStatus": "succeeded"}}
                if v["channel"] != channel:
                    item["snippet"].pop("tags", None)
                if v["thumbnail"]:
                    item["snippet"]["thumbnails"] = {"maxres": {"url": f"https://i.ytimg.com/vi/{vid}/custom-{v['thumbnail'][:12]}.png"}}
                out.append(item)
            return httpx.Response(200, json={"items": out})
        if m == "thumbnails.set":
            v = self.videos.get(p.get("videoId"))
            if v is None or v["channel"] != channel:
                return _err(403, "forbidden", "not your video")
            if self.thumbnail_forbidden:
                return _err(403, "forbidden", "The authenticated user doesn't have permissions for uploading and setting"
                                              " custom thumbnails for the current video.")
            v["thumbnail"] = hashlib.sha256(req.content).hexdigest()
            return httpx.Response(200, json={"items": [{"maxres": {"url": f"https://i.ytimg.com/vi/{p['videoId']}/"
                                                                          f"custom-{v['thumbnail'][:12]}.png"}}]})
        if m in ("captions.insert", "captions.update"):
            parts = req.content.split(b"\r\n\r\n", 2)
            meta = json.loads(parts[1].split(b"\r\n--", 1)[0])
            text = parts[2].rsplit(b"\r\n--", 1)[0]
            if m == "captions.update":
                c = self.captions.get(meta.get("id"))
                if c is None:
                    return _err(404, "captionNotFound")
                c["text"] = text
                return httpx.Response(200, json={"id": meta["id"], "snippet": c["snippet"]})
            sn = meta["snippet"]
            v = self.videos.get(sn.get("videoId"))
            if v is None or v["channel"] != channel:
                return _err(403, "forbidden")
            cid = "cap" + secrets.token_hex(4)
            self.captions[cid] = {"snippet": {"videoId": sn["videoId"], "language": sn["language"], "name": sn.get("name", "")},
                                  "text": text}
            return httpx.Response(200, json={"id": cid, "snippet": self.captions[cid]["snippet"]})
        if m == "captions.list":
            return httpx.Response(200, json={"items": [{"id": k, "snippet": c["snippet"]} for k, c in self.captions.items()
                                                       if c["snippet"]["videoId"] == p.get("videoId")]})
        if m == "playlists.list":
            pl = self.playlists.get(p.get("id"))
            return httpx.Response(200, json={"items": [{"id": p["id"], "snippet": {"channelId": pl["channel"],
                                                                                    "title": pl["title"]}}] if pl else []})
        if m == "playlistItems.list":
            pid = p.get("playlistId", "")
            if pid.startswith("UU"):
                own = sorted((v for v in self.videos.items() if v[1]["channel"] == "UC" + pid[2:]),
                             key=lambda x: x[1]["created"], reverse=True)
                return httpx.Response(200, json={"items": [{"snippet": {"resourceId": {"videoId": k}}} for k, _ in own]})
            pl = self.playlists.get(pid)
            if pl is None:
                return _err(404, "playlistNotFound")
            items = [i for i in pl["items"] if not p.get("videoId") or i == p["videoId"]]
            return httpx.Response(200, json={"items": [{"snippet": {"resourceId": {"videoId": i}}} for i in items]})
        if m == "playlistItems.insert":
            body = json.loads(req.content)
            pl = self.playlists.get(body["snippet"]["playlistId"])
            if pl is None:
                return _err(404, "playlistNotFound")
            if pl["channel"] != channel:
                return _err(403, "playlistItemsNotAccessible")
            pl["items"].append(body["snippet"]["resourceId"]["videoId"])
            return httpx.Response(200, json={"id": "pli" + secrets.token_hex(4), "snippet": body["snippet"]})
        return _err(400, "unsupported", f"the simulator does not answer {m}")

    def _partial(self, s):
        n = len(s["data"])
        return httpx.Response(308, headers={"Range": f"bytes=0-{n - 1}"} if n else {})

    def _finished(self, s):
        v = self.videos[s["video"]]
        return httpx.Response(201, json={"id": s["video"], "snippet": v["snippet"], "status": v["status"]})
