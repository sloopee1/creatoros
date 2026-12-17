# CreatorOS Phase 0, test G: one PRIVATE upload through the YouTube Data API. Test code, not product code.
# Runs inside a throwaway container. Reads the OAuth client file from /secrets (outside the shared phase 0 folder).
# Writes one evidence file with no secrets in it. The access token is never saved and is revoked at the end.
import json, os, sys, time, datetime, urllib.request, urllib.parse
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload
from googleapiclient.errors import HttpError

SCOPES = ["https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube.readonly"]
SECRETS, RESULTS, CLIP = "/secrets", "/results", "/results/g_test_clip.mp4"
ev = {"test": "G", "started_utc": datetime.datetime.utcnow().isoformat() + "Z", "steps": []}
def step(name, **kw):
    ev["steps"].append({"step": name, "at_utc": datetime.datetime.utcnow().isoformat() + "Z", **kw}); print(f"[{name}]", kw, flush=True)
def save():
    with open(f"{RESULTS}/g_upload_evidence.json", "w") as f: json.dump(ev, f, indent=1)

clients = [f for f in os.listdir(SECRETS) if f.startswith("client_secret") and f.endswith(".json")]
if len(clients) != 1: sys.exit("Expected exactly one client_secret*.json file in the secrets folder. Nothing was uploaded.")
if not os.path.exists(CLIP): sys.exit("The test clip is missing. Nothing was uploaded.")
flow = InstalledAppFlow.from_client_secrets_file(f"{SECRETS}/{clients[0]}", SCOPES)
print("\nOpen the link below in the browser profile signed in to the Character Trial account, approve, then come back here.\n", flush=True)
creds = flow.run_local_server(host="localhost", bind_addr="0.0.0.0", port=8765, open_browser=False, access_type="online", prompt="consent")
step("authorised", scopes=sorted(creds.scopes or []), refresh_token_issued=bool(creds.refresh_token))
yt = build("youtube", "v3", credentials=creds, cache_discovery=False)
try:
    me = yt.channels().list(part="snippet,status", mine=True).execute()["items"]
    if len(me) != 1: raise SystemExit(f"Expected one channel on this sign-in, found {len(me)}. Nothing was uploaded.")
    ch = me[0]; step("channel", id=ch["id"], title=ch["snippet"]["title"], long_uploads=ch.get("status", {}).get("longUploadsStatus"))
    want = os.environ.get("EXPECTED_CHANNEL_TITLE", "").strip().lower()
    if want and want != ch["snippet"]["title"].strip().lower():
        raise SystemExit(f"Wrong channel: signed in to '{ch['snippet']['title']}', expected '{want}'. Nothing was uploaded.")
    if input(f"\nUpload ONE PRIVATE 10-second test clip to '{ch['snippet']['title']}'? Type YES to go ahead: ").strip() != "YES":
        raise SystemExit("Not confirmed. Nothing was uploaded.")
    title = "CreatorOS API test " + datetime.datetime.utcnow().strftime("%Y-%m-%d %H:%M") + " (private, safe to delete)"
    body = {"snippet": {"title": title, "description": "Automated private test upload. Colour bars and a tone. Safe to delete.", "categoryId": "22"},
            "status": {"privacyStatus": "private", "selfDeclaredMadeForKids": False}}
    t0 = time.time()
    req = yt.videos().insert(part="snippet,status", body=body, notifySubscribers=False, media_body=MediaFileUpload(CLIP, chunksize=-1, resumable=True))
    resp = None
    while resp is None: _, resp = req.next_chunk()
    vid = resp["id"]; step("uploaded", video_id=vid, seconds=round(time.time() - t0, 1), returned_status=resp.get("status"))
    for i in range(6):
        time.sleep(20)
        v = yt.videos().list(part="status,processingDetails", id=vid).execute()["items"]
        if not v: step("poll", n=i + 1, found=False); continue
        step("poll", n=i + 1, status=v[0].get("status"), processing=v[0].get("processingDetails", {}).get("processingStatus"))
        if v[0].get("status", {}).get("uploadStatus") in ("processed", "rejected", "failed"): break
    ev["result"] = "uploaded"; ev["video_id"] = vid
    print(f"\nDone. Now open YouTube Studio > Content and read the Visibility column for '{title}'.\nTell Claude exactly what it says: 'Private' or 'Private (locked)', and any notice shown.", flush=True)
except HttpError as e:
    step("api_error", http_status=e.resp.status, reason=str(e)[:600]); ev["result"] = "api_error"; print("API error. See the evidence file.", flush=True)
except SystemExit as e:
    step("stopped", why=str(e)); ev["result"] = "stopped"; print(str(e), flush=True)
finally:
    try:
        urllib.request.urlopen(urllib.request.Request("https://oauth2.googleapis.com/revoke", data=urllib.parse.urlencode({"token": creds.token}).encode(), headers={"Content-Type": "application/x-www-form-urlencoded"}), timeout=20)
        step("token_revoked")
    except Exception as e:
        step("token_revoke_failed", why=repr(e)[:200])
    ev["finished_utc"] = datetime.datetime.utcnow().isoformat() + "Z"; save()
