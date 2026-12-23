"""Clip store catalogue: what is held, and which official uploads are not held yet. Reads YouTube's official API for
public titles and lengths only. It downloads no video and prints no key.  Usage: python3 catalogue.py HQ_FOLDER"""
import csv, datetime as dt, glob, hashlib, json, os, re, subprocess, sys, urllib.parse, urllib.request
HQ, HERE = sys.argv[1], os.path.dirname(os.path.abspath(__file__))
SHOWS = {"dexter": ["UU4_hHPcj6BTsn1-gn9oeCDg"], "avatar": ["UU5UxQbRoUOSlDfE6PXpIz0g"], "invincible": ["UUt_oxmyp8l2huSAIGhkekFA"]}
keys = [k for f in ("youtube-api-key.txt", "youtube-api-key-2.txt") if os.path.exists(f"{HQ}/{f}") for k in re.findall(r"AIza[\w-]{30,}", open(f"{HQ}/{f}").read())]
def api(path, **a):
    err = None
    for k in keys:
        try: return json.load(urllib.request.urlopen(f"https://www.googleapis.com/youtube/v3/{path}?" + urllib.parse.urlencode({**a, "key": k}), timeout=30))
        except urllib.error.HTTPError as e: err = f"HTTP {e.code}"
        except OSError as e: err = type(e).__name__
    raise SystemExit(f"YouTube API: {path}: {err}")
def secs(s):
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", s or ""); return sum(int(x or 0) * y for x, y in zip(m.groups(), (86400, 3600, 60, 1))) if m else 0
def details(ids):
    out = {}
    for i in range(0, len(ids), 50):
        for v in api("videos", part="snippet,contentDetails,status", id=",".join(ids[i:i + 50]))["items"]:
            c = v["contentDetails"]; rr = c.get("regionRestriction", {})
            out[v["id"]] = dict(id=v["id"], title=v["snippet"]["title"], channel=v["snippet"]["channelTitle"], published=v["snippet"]["publishedAt"][:10], seconds=secs(c.get("duration")),
                hd=c.get("definition") == "hd", age=c.get("contentRating", {}).get("ytRating") == "ytAgeRestricted", au_ok=("AU" not in rr.get("blocked", [])) and ("allowed" not in rr or "AU" in rr["allowed"]), public=v["status"]["privacyStatus"] == "public")
    return out
held, dup = {}, []
for f in sorted(glob.glob(f"{HQ}/tvclips/**/*.mp4", recursive=True)):
    m = re.fullmatch(r"([\w-]{11})\.mp4", os.path.basename(f))
    if not m or os.path.getsize(f) < 50000 or not re.search(r"/(src|library)[^/]*/|/library/", f): continue
    if m[1] in held: dup.append(f); continue
    held[m[1]] = f
info, official = details(list(held)), {}
for show, lists in SHOWS.items():
    ids = []
    for pl in lists:
        tok = ""
        while True:
            r = api("playlistItems", part="contentDetails", playlistId=pl, maxResults=50, **({"pageToken": tok} if tok else {}))
            ids += [x["contentDetails"]["videoId"] for x in r["items"]]; tok = r.get("nextPageToken", "")
            if not tok: break
    official[show] = details(ids)
json.dump({"checked": dt.datetime.now(dt.timezone.utc).isoformat(), "held": {k: {**info.get(k, {"id": k, "title": "(no longer listed)"}), "file": os.path.relpath(v, HQ)} for k, v in held.items()}, "official": official, "duplicates": [os.path.relpath(x, HQ) for x in dup]}, open(f"{HERE}/catalogue.json", "w"), indent=1)
print("held", len(held), "duplicates", len(dup), "no longer listed", len(set(held) - set(info)))
for s, o in official.items():
    n = [v for v in o.values() if v["id"] not in held]
    print(s, "official", len(o), "| held", len(o) - len(n), "| not held", len(n), "| of those 60 s or longer:", sum(v["seconds"] >= 60 for v in n), f'{sum(v["seconds"] for v in n) // 3600} h', "| age-restricted", sum(v["age"] for v in n), "| blocked in AU", sum(not v["au_ok"] for v in n))
