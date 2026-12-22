"""The outside sources CreatorOS may ask, and the only way it asks them.

Both are free public interfaces whose operators offer them for finding and reusing openly licensed media: the
Wikimedia Commons API (video and stills) and the Openverse API (stills). No key, account or payment. Requests go one
at a time, spaced out, only to the hosts listed here, with redirects re-checked. A refusal pauses the source.
"""
from __future__ import annotations

import datetime as dt
import html
import os
import re
import shutil
import time
import urllib.parse

import httpx

AGENT = "CreatorOS/0.1 (https://github.com/sloopee1/creatoros) python-httpx"
HOSTS = frozenset({"commons.wikimedia.org", "upload.wikimedia.org", "api.openverse.org", "live.staticflickr.com"})
MAX_BYTES = {"video": 200_000_000, "image": 40_000_000}
SPACING = 1.0
PAUSE_AFTER_LIMIT, PAUSE_AFTER_REFUSAL = dt.timedelta(hours=1), dt.timedelta(hours=24)
REFUSALS_TO_TRIP = 2
RETRYABLE = frozenset({"network", "server_error", "corrupt_download"})
_last = [0.0]


class SourceError(Exception):
    def __init__(self, cls, detail, retry_after=None):
        super().__init__(f"{cls}: {detail}")
        self.cls, self.detail, self.retry_after = cls, detail, retry_after


def _transport():                 # tests replace this; production uses the real network
    return None


def _check(url: str) -> None:
    u = urllib.parse.urlparse(url)
    if u.scheme != "https" or u.hostname not in HOSTS or u.username or u.port not in (None, 443):
        raise SourceError("host_not_allowed", f"{u.scheme}://{u.hostname} is not an approved source")


def _open(url, params=None):
    """A streaming GET that follows redirects itself, so every hop is checked against the host list."""
    for _ in range(4):
        _check(url)
        wait = _last[0] + SPACING - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _last[0] = time.monotonic()
        c = httpx.Client(transport=_transport(), timeout=httpx.Timeout(30, connect=15), headers={"User-Agent": AGENT}, trust_env=True)
        try:
            r = c.send(c.build_request("GET", url, params=params), stream=True)
        except httpx.HTTPError as e:
            c.close()
            raise SourceError("network", f"{type(e).__name__}: {e}"[:300]) from None
        if r.status_code in (301, 302, 303, 307, 308):
            url, params = urllib.parse.urljoin(str(r.url), r.headers.get("location", "")), None
            r.close()
            c.close()
            continue
        if r.status_code == 200:
            return c, r
        s = r.status_code
        ra = r.headers.get("retry-after", "")
        r.close()
        c.close()
        cls = ("rate_limited" if s == 429 else "access_refused" if s in (401, 403, 451) else "deleted" if s in (404, 410)
               else "server_error" if s >= 500 else "unknown")
        raise SourceError(cls, f"HTTP {s}", int(ra) if ra.isdigit() else None)
    raise SourceError("unknown", "too many redirects")


def _json(url, params) -> dict:
    c, r = _open(url, params)
    try:
        return __import__("json").loads(r.read())
    except (httpx.HTTPError, ValueError) as e:
        raise SourceError("network", f"unreadable answer: {e}"[:200]) from None
    finally:
        r.close()
        c.close()


def download(url: str, path: str, kind: str) -> int:
    """Save a file, whole or not at all."""
    if shutil.disk_usage(os.path.dirname(path)).free < 2_000_000_000:
        raise SourceError("disk_full", "less than 2 GB free")
    c, r = _open(url)
    n, want = 0, r.headers.get("content-length")
    try:
        with open(path + ".part", "wb") as f:
            for b in r.iter_bytes(1 << 16):
                n += len(b)
                if n > MAX_BYTES[kind]:
                    raise SourceError("too_large", f"over {MAX_BYTES[kind] // 1_000_000} MB")
                f.write(b)
    except httpx.HTTPError as e:
        raise SourceError("network", f"{type(e).__name__} while downloading") from None
    finally:
        r.close()
        c.close()
    if want and want.isdigit() and "content-encoding" not in r.headers and int(want) != n:
        raise SourceError("corrupt_download", f"got {n} of {want} bytes")
    os.replace(path + ".part", path)
    return n


def _text(x) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", str(x or "")))).strip()


class Commons:
    id, label, media = "wikimedia_commons", "Wikimedia Commons", ("video", "image")
    last: dict = {}                                # shape of the newest answer, for the self-test
    terms = "https://commons.wikimedia.org/wiki/Commons:Reusing_content_outside_Wikimedia"

    def search(self, terms: list[str], media: str) -> list[dict]:
        kind = "filetype:video" if media == "video" else "filetype:bitmap"
        j = _json("https://commons.wikimedia.org/w/api.php", {
            "action": "query", "format": "json", "formatversion": "2", "generator": "search", "gsrnamespace": "6", "gsrlimit": "20",
            "gsrsearch": f"{kind} {' '.join(terms)}", "prop": "imageinfo", "iiprop": "url|size|mime|extmetadata"})
        self.last = {"keys": sorted(j), "warnings": str(j.get("warnings") or "")[:300], "pages": len((j.get("query") or {}).get("pages") or [])}
        if "error" in j:                           # Wikimedia reports faults with HTTP 200
            e = j["error"]
            code = str(e.get("code", ""))
            raise SourceError("rate_limited" if code == "ratelimited" else "server_error" if code in ("maxlag", "readonly") or re.search("busy|timeout|internal_api|backend", code) else "bad_request",
                              f"{code}: {e.get('info', '')}"[:300])
        out = []
        for p in sorted((j.get("query") or {}).get("pages") or [], key=lambda p: p.get("index", 0)):
            i = (p.get("imageinfo") or [{}])[0]
            x = {k: _text((v or {}).get("value")) for k, v in (i.get("extmetadata") or {}).items()}
            mime = i.get("mime", "")
            if not i.get("url") or not (mime.startswith("video/") or mime == "application/ogg" if media == "video" else mime in ("image/jpeg", "image/png")):
                continue
            title = re.sub(r"^File:|\.\w+$", "", p.get("title", ""))
            out.append({"ref": p.get("title", ""), "title": title, "text": " ".join([title, x.get("ImageDescription", ""), x.get("Categories", "").replace("|", " ")]),
                        "media": media, "seconds": float(i.get("duration") or 0), "width": i.get("width") or 0, "height": i.get("height") or 0,
                        "bytes": i.get("size") or 0, "file_url": i["url"], "source_url": i.get("descriptionurl", ""),
                        "licence_name": x.get("LicenseShortName", ""), "licence_url": x.get("LicenseUrl", ""), "owner": x.get("Artist", ""),
                        "restrictions": x.get("Restrictions", "")})
        return out


class Openverse:
    id, label, media = "openverse", "Openverse", ("image",)
    terms = "https://docs.openverse.org/terms_of_service.html"
    NAMES = {"by": "CC BY", "cc0": "CC0", "pdm": "Public Domain Mark"}

    def search(self, terms: list[str], media: str) -> list[dict]:
        j = _json("https://api.openverse.org/v1/images/", {"q": " ".join(terms), "license": "cc0,by,pdm", "page_size": "20", "mature": "false"})
        out = []
        for r in j.get("results") or []:
            if urllib.parse.urlparse(r.get("url") or "").hostname not in HOSTS:
                continue                       # only file hosts on the approved list
            out.append({"ref": r["id"], "title": _text(r.get("title")) or "Untitled",
                        "text": " ".join([_text(r.get("title"))] + [t.get("name", "") for t in r.get("tags") or [] if isinstance(t, dict)]),
                        "media": "image", "seconds": 0.0, "width": r.get("width") or 0, "height": r.get("height") or 0, "bytes": r.get("filesize") or 0,
                        "file_url": r["url"], "source_url": r.get("foreign_landing_url") or "", "licence_name": self.NAMES.get(r.get("license"), r.get("license") or ""),
                        "licence_url": r.get("license_url") or "", "owner": _text(r.get("creator")), "restrictions": ""})
        return out


SOURCES = {s.id: s for s in (Commons(), Openverse())}
# Said out loud on the page, so nobody assumes a source is being searched when it is not.
NOT_AVAILABLE = [
    ("Official footage from the rights holder", "No rights holder has given permission or a delivery route yet."),
    ("Paid stock libraries", "No subscription, and the spending cap is US$0."),
    ("AI image or video generation", "No local model is connected; paid ones are refused at the US$0 cap."),
    ("YouTube and streaming services", "Not an approved source. A public upload is not permission to download or reuse it."),
]
