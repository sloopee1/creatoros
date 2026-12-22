"""Stand-ins for the Wikimedia Commons and Openverse APIs, answering in their documented form. No network."""
import json
import subprocess
import urllib.parse

import httpx

CC = "https://creativecommons.org/licenses/"


def clip(path, seconds=9, size="1280x720", seed=0):
    # three different moving scenes, so the shot finder has real cuts to find
    parts = [f"testsrc2=size={size}:rate=24:duration={seconds / 3},hue=h={h + seed}" for h in (0, 120, 240)]
    args = sum((["-f", "lavfi", "-i", p] for p in parts), [])
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args, "-filter_complex", "[0][1][2]concat=n=3:v=1", "-c:v", "libx264", "-preset", "ultrafast", str(path)], check=True)
    return path.read_bytes()


def still(path, colour="teal", size="1600x900"):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size={size}:duration=1,hue=h=40", "-frames:v", "1", str(path)], check=True)
    return path.read_bytes()


class World:
    """files: list of dicts. fail: {host-or-url-part: status or exception}. Every request is kept in `asked`."""

    def __init__(self):
        self.files, self.fail, self.asked, self.data = [], {}, [], {}

    def add(self, source, ref, body, *, title, kind="video", lic="by", ver="4.0", owner="A. Maker", seconds=9.0, w=1280, h=720, restrictions="", text="", lic_url=None, lic_name=None):
        host = "upload.wikimedia.org" if source == "commons" else "live.staticflickr.com"
        url = f"https://{host}/{ref}.{'webm' if kind == 'video' else 'jpg'}"
        self.data[url] = body
        lu = lic_url if lic_url is not None else (f"{CC}{lic}/{ver}/" if lic not in ("cc0", "pdm") else "https://creativecommons.org/publicdomain/" + ("zero" if lic == "cc0" else "mark") + "/1.0/")
        self.files.append(dict(source=source, ref=ref, url=url, title=title, kind=kind, lic=lic, lic_url=lu, owner=owner, seconds=seconds, w=w, h=h, restrictions=restrictions, text=text,
                               lic_name=lic_name or {"cc0": "CC0", "pdm": "Public domain"}.get(lic, f"CC {lic.upper()} {ver}"), size=len(body)))
        return url

    def requests(self, part):
        return [u for u in self.asked if part in u]

    def handler(self, req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        self.asked.append(url)
        for part, what in self.fail.items():
            if part in url:
                if isinstance(what, Exception):
                    raise what
                if isinstance(what, bytes):
                    return httpx.Response(200, content=what)
                return httpx.Response(what)
        q = dict(urllib.parse.parse_qsl(req.url.query.decode()))
        if req.url.host == "commons.wikimedia.org":
            assert q.get("prop") == "imageinfo" and "extmetadata" in q["iiprop"]
            media = "video" if "filetype:video" in q["gsrsearch"] else "image"
            want = [w.lower() for w in q["gsrsearch"].split()[1:]]
            pages = [{"pageid": n + 1, "ns": 6, "title": f"File:{f['title']}.webm" if media == "video" else f"File:{f['title']}.jpg", "index": n + 1,
                      "imageinfo": [{"size": f["size"], "width": f["w"], "height": f["h"], **({"duration": f["seconds"]} if media == "video" else {}), "url": f["url"],
                                     "descriptionurl": f"https://commons.wikimedia.org/wiki/File:{f['ref']}", "mime": "video/webm" if media == "video" else "image/jpeg",
                                     "extmetadata": {k: {"value": v, "source": "commons-desc-page"} for k, v in {
                                         "LicenseShortName": f["lic_name"], "LicenseUrl": f["lic_url"], "Artist": f"<a href=\"//x\">{f['owner']}</a>", "Restrictions": f["restrictions"],
                                         "ImageDescription": f"<p>{f['text']}</p>", "Categories": "Videos|Uploaded media"}.items() if v or k == "Restrictions"}}]}
                     for n, f in enumerate(x for x in self.files if x["source"] == "commons" and x["kind"] == media and any(w[:5] in (x["title"] + x["text"]).lower() for w in want))]
            return httpx.Response(200, json={"batchcomplete": True, **({"query": {"pages": pages}} if pages else {})})
        if req.url.host == "api.openverse.org":
            want = q["q"].lower().split()
            rs = [{"id": f["ref"], "title": f["title"], "url": f["url"], "foreign_landing_url": f"https://www.flickr.com/photos/x/{f['ref']}", "creator": f["owner"], "license": f["lic"],
                   "license_version": "2.0", "license_url": f["lic_url"], "width": f["w"], "height": f["h"], "filesize": None, "tags": [{"name": t} for t in f["text"].split()]}
                  for f in self.files if f["source"] == "openverse" and any(w[:5] in (f["title"] + f["text"]).lower() for w in want)]
            return httpx.Response(200, json={"result_count": len(rs), "page_count": 1, "results": rs})
        if url in self.data:
            return httpx.Response(200, content=self.data[url], headers={"content-length": str(len(self.data[url]))})
        return httpx.Response(404, content=json.dumps({"error": "no such file"}).encode())
