"""Fetch one channel's PUBLIC YouTube data into a snapshot file for CreatorOS to import.

Read only: it sends GET requests to three YouTube Data API v3 list endpoints (channels,
playlistItems, videos) with an API key. No OAuth, no sign-in, no write access of any kind.
The key is read from a file and is never printed, logged or written into the snapshot.

    python youtube_fetch.py --key-file C:\\path\\youtube-api-key.txt --handle @name --out snapshot.json

Standard library only, so it runs on any PC with Python 3.10+.
Quota: about 1 + (videos / 50) * 2 units per run, out of 10,000 a day.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import pathlib
import sys
import urllib.error
import urllib.parse
import urllib.request

API = "https://www.googleapis.com/youtube/v3/"
ALLOWED = {"channels", "playlistItems", "videos"}


class FetchError(RuntimeError):
    pass


def _http_get(url: str) -> dict:
    req = urllib.request.Request(url, method="GET", headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            reason = json.loads(e.read())["error"]["errors"][0]["reason"]
        except Exception:
            reason = "unknown"
        raise FetchError(f"YouTube answered {e.code} ({reason})") from None  # the URL holds the key: never shown


def fetch(*, key: str, handle: str | None = None, channel_id: str | None = None, get=_http_get,
          max_videos: int = 5000) -> dict:
    def call(endpoint: str, **params) -> dict:
        assert endpoint in ALLOWED
        return get(API + endpoint + "?" + urllib.parse.urlencode({**params, "key": key}))

    sel = {"forHandle": handle} if handle else {"id": channel_id}
    found = call("channels", part="snippet,statistics,contentDetails", **sel).get("items") or []
    if not found:
        raise FetchError("no such channel")
    channel = found[0]
    uploads = channel["contentDetails"]["relatedPlaylists"]["uploads"]
    ids, token = [], None
    while len(ids) < max_videos:
        page = call("playlistItems", part="contentDetails", playlistId=uploads, maxResults=50,
                    **({"pageToken": token} if token else {}))
        ids += [i["contentDetails"]["videoId"] for i in page.get("items", [])]
        token = page.get("nextPageToken")
        if not token:
            break
    videos = []
    for i in range(0, len(ids), 50):
        videos += call("videos", part="snippet,contentDetails,statistics", id=",".join(ids[i:i + 50])).get("items", [])
    return {"fetched_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "source": "YouTube Data API v3 (public data, API key)", "channel": channel, "videos": videos}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--key-file", required=True)
    who = ap.add_mutually_exclusive_group(required=True)
    who.add_argument("--handle")
    who.add_argument("--channel-id")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    key = pathlib.Path(a.key_file).read_text().strip()
    try:
        snap = fetch(key=key, handle=a.handle, channel_id=a.channel_id)
    except FetchError as e:
        print(f"failed: {e}", file=sys.stderr)
        return 1
    pathlib.Path(a.out).write_text(json.dumps(snap, indent=1))
    print(f"saved {len(snap['videos'])} videos from {snap['channel']['snippet']['title']} to {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
