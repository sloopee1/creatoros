"""The upload queue and the upload worker.

A job is a row; every status change is an event in the same transaction (the database refuses one without it).
The worker runs through the existing task broker: a job is queued as a `publish.upload` task that only a
registered gateway worker may lease. The worker commits after every step, so a crash leaves a recorded state,
and every run starts by reconciling with YouTube:
- a stored resumable session is asked how many bytes arrived, and the upload resumes from there;
- an expired session, or a run whose outcome is unknown, is never followed by a fresh upload until the channel's
  uploads have been searched for the job's marker tag. A found video is adopted, never uploaded twice.
An HTTP success is not taken as proof: the video is read back and compared with the package.
"""
from __future__ import annotations

import datetime as dt
import secrets

from psycopg.types.json import Jsonb

from .. import audit, broker, db, notifications, policy, youtube
from ..review import common as C
from . import controls, gates, packages as PK
from .gateway import Gateway, Interrupted, NeedsReauth, QuotaExhausted, YouTubeError

GW = ("step", "publish.gateway")
CHUNK = 256 * 1024                        # resumable chunks must be multiples of 256 KiB, except the last
TAGS = ["youtube_gateway"]
FINAL = ("published", "scheduled", "uploaded", "cancelled", "failed")
RESUMABLE = ("queued", "uploading", "uploaded", "verifying")


def finished(job) -> bool:
    """'uploaded' is both a step on the way and the end state of a private upload: it is only the end once verified."""
    if job["status"] == "uploaded":
        return (job["steps"] or {}).get("verification", {}).get("status") == "ok"
    return job["status"] in FINAL


def _event(conn, job, to, actor, note="", evidence=None):
    conn.execute("insert into upload_event (workspace_id, job_id, from_status, to_status, note, evidence, author_kind,"
                 " author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s)",
                 (job["id"], job["status"], to, note[:2000], Jsonb(evidence or {}), *actor))


def move(conn, job, to, actor, note="", evidence=None, **fields):
    _event(conn, job, to, actor, note, evidence)
    sets = ", ".join(f"{k} = %s" for k in fields)
    conn.execute(f"update upload_job set status = %s, status_reason = %s{', ' + sets if sets else ''} where id = %s",
                 (to, note[:500], *fields.values(), job["id"]))
    audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action=f"publish.job_{to}", subject=str(job["id"]),
                 detail={"from": job["status"], "note": note[:300]})
    return get(conn, job["id"])


def get(conn, job_id):
    r = conn.execute("select * from upload_job where id = %s", (job_id,)).fetchone()
    if r is None:
        raise C.ReviewError("no such upload job")
    return r


def _fields(conn, job, **f):
    conn.execute(f"update upload_job set {', '.join(k + ' = %s' for k in f)} where id = %s", (*f.values(), job["id"]))


def create(conn, package_id, *, target, actor) -> str:
    """Put a package on the queue. Asking twice gives the same job."""
    pkg = PK.get(conn, package_id)
    if target not in ("youtube", "simulator"):
        raise C.ReviewError("target is youtube or simulator")
    C.ask(conn, "publish.job.create", actor, channel_id=pkg["channel_id"], subject_id=str(package_id), target=target)
    old = conn.execute("select id from upload_job where package_id = %s and target = %s and status not in ('failed', 'cancelled')",
                       (package_id, target)).fetchone()
    if old:
        return str(old["id"])
    ch = conn.execute("select youtube_channel_id from channel where id = %s", (pkg["channel_id"],)).fetchone()
    if not ch["youtube_channel_id"]:
        raise C.ReviewError("the channel's YouTube identity is not confirmed; connect the channel first")
    marker = "cos-" + secrets.token_hex(6)
    jid = conn.execute("insert into upload_job (workspace_id, package_id, production_id, channel_id, target, status,"
                       " expected_youtube_channel, marker, author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s,"
                       " 'draft', %s, %s, %s, %s) returning id",
                       (package_id, pkg["production_id"], pkg["channel_id"], target, ch["youtube_channel_id"], marker,
                        *actor)).fetchone()["id"]
    conn.execute("insert into upload_event (workspace_id, job_id, from_status, to_status, note, author_kind, author_ref) values"
                 " (app_workspace(), %s, '', 'draft', 'created', %s, %s)", (jid, *actor))
    audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action="publish.job_created", subject=str(jid),
                 detail={"package": str(package_id), "target": target})
    refresh(conn, jid)
    return str(jid)


def refresh(conn, job_id) -> dict:
    """Move a not-yet-queued job between draft, awaiting approval and approved as its approvals and consent change."""
    job = get(conn, job_id)
    if job["status"] not in ("draft", "awaiting_approval", "approved"):
        return job
    pkg = PK.get(conn, job["package_id"])
    item, _ = controls.consent_for(conn, pkg)
    from ..review import readiness
    ready = pkg["status"] == "approved" and readiness.compute(conn, job["production_id"])["state"] == "approved"
    to = "approved" if ready and item else "awaiting_approval" if pkg["status"] == "approved" else "draft"
    if to != job["status"]:
        job = move(conn, job, to, ("step", "publish.queue"), "approvals and consent re-checked",
                   **({"consent_item_id": item["id"]} if item and to == "approved" else {}))
    elif item and job["consent_item_id"] is None and to == "approved":
        _fields(conn, job, consent_item_id=item["id"])
    return get(conn, job_id)


def queue(conn, job_id, *, actor) -> str:
    """Hand an approved job to the gateway worker. Every gate is checked here and again when it runs."""
    job = refresh(conn, job_id)
    d = policy.enforce(conn, action="publish.job.queue", actor_kind=actor[0], actor_ref=actor[1],
                       context={"channel_id": job["channel_id"], "job_id": str(job["id"]), "target": job["target"],
                                "subject_id": str(job["id"])})
    tid = broker.enqueue(conn, kind="publish.upload", payload={"job_id": str(job["id"])}, needs=TAGS, max_attempts=50,
                         idempotency_key=f"publish:{job['id']}:{job['attempts']}", channel_id=job["channel_id"], actor=actor)
    move(conn, job, "queued", actor, "queued for the gateway worker", {"policy_decision": d.id}, task_id=tid)
    return str(tid)


def cancel(conn, job_id, *, actor, reason):
    job = get(conn, job_id)
    if job["status"] in ("published", "scheduled", "cancelled"):
        raise C.ReviewError(f"a {job['status']} job cannot be cancelled")
    C.ask(conn, "publish.job.cancel", actor, channel_id=job["channel_id"], subject_id=str(job_id))
    move(conn, job, "cancelled", actor, reason)
    if job["yt_video_id"]:
        controls.manual(conn, task="Decide what to do with the private upload of a cancelled job", kind="final_review",
                        reason=f"the job was cancelled after YouTube video {job['yt_video_id']} was created",
                        instructions="Open YouTube Studio, find the video by its id, and keep it private or delete it."
                                     " CreatorOS will not delete videos.", channel_id=job["channel_id"], job_id=job["id"],
                        production_id=job["production_id"], dedupe=f"cancelled:{job['id']}")


def requeue_due(conn) -> list[str]:
    """Give the gateway worker a fresh task for each started job whose retry time has come. Only jobs a person
    already queued are continued; every gate is checked again when the task runs."""
    out = []
    for j in conn.execute("select * from upload_job where status = any(%s) and (next_attempt_at is null or next_attempt_at"
                          " <= now()) and not exists (select 1 from task t where t.id = upload_job.task_id and t.status in"
                          " ('queued', 'leased'))", (list(RESUMABLE),)).fetchall():
        tid = broker.enqueue(conn, kind="publish.upload", payload={"job_id": str(j["id"])}, needs=TAGS, max_attempts=50,
                             idempotency_key=f"publish:{j['id']}:{j['attempts']}", channel_id=j["channel_id"], actor=GW)
        _fields(conn, j, task_id=tid, next_attempt_at=None)
        audit.append(conn, actor_kind=GW[0], actor_ref=GW[1], action="publish.job_requeued", subject=str(j["id"]),
                     detail={"task": str(tid), "status": j["status"]})
        out.append(str(j["id"]))
    return out


# -- the worker -------------------------------------------------------------------------------------------------------

def register_gateway(conn) -> tuple:
    wid, secret = broker.register_worker(conn, name=f"youtube-gateway-{secrets.token_hex(3)}", kind="cloud",
                                         actor_ref="publish.gateway")
    broker.record_probe(conn, wid, {"role": "youtube gateway", "holds": "sealed tokens; no files"}, TAGS)
    return wid, secret


def run_once(conn, store, ws, worker_id, *, http_for, app_for, lease_seconds=300, chunk=CHUNK) -> dict | None:
    """Lease one publishing task and run its job. `http_for(target)` and `app_for(target)` give the HTTP client and
    OAuth app for that target; the real one is never built while publishing is locked."""
    with db.tenant(conn, ws):
        t = broker.lease(conn, worker_id=worker_id, lease_seconds=lease_seconds)
    if t is None:
        return None
    if t["kind"] != "publish.upload":
        with db.tenant(conn, ws):
            broker.fail(conn, task_id=t["id"], lease_token=t["lease_token"], error="not a publishing task")
        return {"task": str(t["id"]), "skipped": True}
    try:
        out = run_job(conn, store, ws, t["payload"]["job_id"], http_for=http_for, app_for=app_for, chunk=chunk)
    except Exception as e:                   # an unexpected crash: the job keeps its recorded state for the next run
        with db.tenant(conn, ws):
            broker.fail(conn, task_id=t["id"], lease_token=t["lease_token"], error=f"{type(e).__name__}: {e}"[:500])
        raise
    with db.tenant(conn, ws):
        if out.get("retry_at"):
            # The job keeps its state and its own retry time; requeue_due hands it out again then, so waiting for
            # the quota reset does not burn the task's attempts or loop the worker.
            broker.complete(conn, task_id=t["id"], lease_token=t["lease_token"], result=out, output_hash="retry_later")
        elif out["status"] in FINAL or out["status"] in ("needs_attention",) or out.get("refused"):
            broker.complete(conn, task_id=t["id"], lease_token=t["lease_token"], result=out, output_hash=out["status"])
        else:
            broker.fail(conn, task_id=t["id"], lease_token=t["lease_token"], error=out.get("reason", "will retry"))
    return out


def run_job(conn, store, ws, job_id, *, http_for, app_for, chunk=CHUNK) -> dict:
    # 1. the central gate (recorded either way)
    with db.tenant(conn, ws):
        job = get(conn, job_id)
        if finished(job):
            return {"job": str(job_id), "status": job["status"], "reason": "already finished"}
        if job["next_attempt_at"] and job["next_attempt_at"] > dt.datetime.now(dt.timezone.utc):
            return {"job": str(job_id), "status": job["status"], "reason": "waiting", "retry_at": str(job["next_attempt_at"])}
        d = policy.decide(conn, action="publish.execute", actor_kind=GW[0], actor_ref=GW[1],
                          context={"channel_id": job["channel_id"], "job_id": str(job_id), "target": job["target"],
                                   "subject_id": str(job_id)})
        if d.outcome != policy.ALLOW:
            return {"job": str(job_id), "status": job["status"], "refused": True, "reason": "; ".join(d.reasons)}
        if job["status"] not in RESUMABLE:
            return {"job": str(job_id), "status": job["status"], "refused": True, "reason": f"the job is {job['status']}"}
        _fields(conn, job, attempts=job["attempts"] + 1)
        pkg = PK.get(conn, job["package_id"])
        grant = conn.execute("select * from youtube_grant where channel_id = %s and access = 'publish' and simulated = %s and"
                             " status = 'active'", (job["channel_id"], job["target"] == "simulator")).fetchone()
    http, app = http_for(job["target"]), app_for(job["target"])

    def gw(c):
        return Gateway(c, http, target=job["target"], token=token, channel_id=job["channel_id"], job_id=job["id"])

    # 2. a working token, then the channel it really reaches
    with db.tenant(conn, ws):
        job = get(conn, job_id)
        try:
            token = youtube.access_token(conn, app, dict(grant))
        except NeedsReauth as e:
            _needs_reauth(conn, job, str(e))
            return {"job": str(job_id), "status": "needs_attention", "reason": str(e)}
        except YouTubeError as e:
            return _soft_fail(conn, job, f"token refresh failed: {e}")
    with db.tenant(conn, ws):
        job = get(conn, job_id)
        try:
            me = gw(conn).my_channel()
        except (Interrupted, YouTubeError) as e:
            return _handle(conn, job, e)
        if me["id"] != job["expected_youtube_channel"] or me["id"] != grant["youtube_channel_id"]:
            move(conn, job, "cancelled", GW, f"wrong channel: the publishing token reaches {me['id']}, but this job is for"
                 f" {job['expected_youtube_channel']}; nothing was uploaded", {"reached": me["id"]})
            conn.execute("update youtube_grant set status = 'error', last_error = %s where id = %s",
                         (f"reaches {me['id']}, expected {job['expected_youtube_channel']}", grant["id"]))
            notifications.emit(conn, kind="security", severity="problem", title="Upload cancelled: wrong YouTube channel",
                               body=f"The publishing connection reaches {me['id']}, not {job['expected_youtube_channel']}.",
                               channel_id=job["channel_id"])
            return {"job": str(job_id), "status": "cancelled", "reason": "wrong channel"}
        uploads = me["contentDetails"]["relatedPlaylists"]["uploads"]

    # 3. the upload itself, resumable and reconciled
    if job["yt_video_id"] is None:
        res = _upload(conn, store, ws, job_id, pkg, gw, uploads, chunk)
        if res is not None:
            return res
    # 4. read it back and check it is what was approved
    with db.tenant(conn, ws):
        job = get(conn, job_id)
        if job["status"] != "verifying":
            job = move(conn, job, "verifying", GW, "reading the video back from YouTube")
        try:
            v = gw(conn).video(job["yt_video_id"])
        except (Interrupted, YouTubeError) as e:
            return _handle(conn, job, e)
        bad = _compare(v, pkg, job)
        steps = dict(job["steps"])
        steps["verification"] = {"status": "ok" if not bad else "failed", "problems": bad,
                                 "privacy": (v or {}).get("status", {}).get("privacyStatus"),
                                 "publishAt": (v or {}).get("status", {}).get("publishAt")}
        steps["localizations"] = {"status": "ok" if pkg["localizations"] and not [b for b in bad if "localiz" in b]
                                  else "not_requested" if not pkg["localizations"] else "failed",
                                  "languages": sorted((v or {}).get("localizations", {}))}
        _fields(conn, job, steps=Jsonb(steps))
        if bad:
            move(conn, job, "needs_attention", GW, "the video on YouTube does not match what was approved: " + "; ".join(bad))
            controls.manual(conn, task="Check the uploaded video's settings in YouTube Studio", kind="metadata_confirmation",
                            reason="; ".join(bad)[:500], instructions="Open the video in YouTube Studio and compare it with"
                            " the approved details in CreatorOS. Fix it there or tell CreatorOS what you found. CreatorOS"
                            " never changes visibility on its own.", channel_id=job["channel_id"], job_id=job["id"],
                            production_id=job["production_id"], dedupe=f"verify:{job['id']}")
            return {"job": str(job_id), "status": "needs_attention", "reason": "; ".join(bad)}
    # 5. thumbnail, captions, playlist: each verified or recorded as failed
    for step in (_thumbnail, _captions, _playlist):
        with db.tenant(conn, ws):
            job = get(conn, job_id)
            out = step(conn, store, ws, job, pkg, gw(conn))
            steps = dict(job["steps"])
            steps[step.__name__.strip("_")] = out
            _fields(conn, job, steps=Jsonb(steps))
            if out.get("retry"):
                return _soft_fail(conn, job, out["error"], quota=out.get("quota", False))
    # 6. the end state
    with db.tenant(conn, ws):
        job = get(conn, job_id)
        failed = [k for k, s in job["steps"].items() if isinstance(s, dict) and s.get("status") == "failed"]
        if failed:
            move(conn, job, "needs_attention", GW, "uploaded, but " + ", ".join(failed) + " failed; see the manual steps")
            return {"job": str(job_id), "status": "needs_attention", "failed": failed}
        end = {"scheduled": "scheduled", "public": "published", "unlisted": "published", "private": "uploaded"}[pkg["visibility"]]
        move(conn, job, end, GW, f"verified on YouTube ({job['yt_video_id']})", {"steps": job["steps"]})
        if job["target"] == "youtube":
            conn.execute("insert into publication (workspace_id, channel_id, yt_video_id, title, description, published_at,"
                         " published_at_source, method, tracking, source, author_kind, author_ref) values (app_workspace(), %s,"
                         " %s, %s, %s, %s, 'youtube_api', 'creatoros', 'tracking', 'youtube_api', 'step', 'publish.gateway')"
                         " on conflict do nothing", (job["channel_id"], job["yt_video_id"], pkg["title"], pkg["description"],
                                                     pkg["publish_at"] if end == "scheduled" else None))
        return {"job": str(job_id), "status": end, "yt_video_id": job["yt_video_id"]}


def _upload(conn, store, ws, job_id, pkg, gw, uploads, chunk):
    with db.tenant(conn, ws):
        job = get(conn, job_id)
        video = C.artefact(conn, job["production_id"], "assemble", "video")
        if video is None:
            move(conn, job, "failed", GW, "the render has no final video file")
            return {"job": str(job_id), "status": "failed"}
        size = int(video["size_bytes"])
        uri = None
        if job["session_ciphertext"] is not None:
            uri = youtube.unseal({"id": f"session:{job['id']}", "workspace_id": job["workspace_id"],
                                  "token_nonce": job["session_nonce"], "token_ciphertext": job["session_ciphertext"]})["uri"]
        try:
            g = gw(conn)
            nxt = 0
            if uri:
                state, val = g.session_status(uri, size)
                if state == "done":
                    return _uploaded(conn, job, val, "the earlier session had finished; adopted its video")
                if state == "partial":
                    nxt = val
                else:
                    uri = None                              # expired: reconcile before anything else
            if uri is None:
                if job["attempts"] > 1 or job["status"] in ("uploading",):
                    found = g.find_by_marker(uploads, job["marker"])
                    if found:
                        return _uploaded(conn, job, {"id": found}, "found on the channel by its marker; not uploaded again",
                                         reconciled=True)
                uri = g.start_upload(PK.youtube_body(pkg, job["marker"]), size)
                sealed, nonce = youtube.seal(f"session:{job['id']}", job["workspace_id"], {"uri": uri})
                fields = {"session_ciphertext": sealed, "session_nonce": nonce, "bytes_total": size, "bytes_confirmed": 0}
                if job["status"] != "uploading":
                    move(conn, job, "uploading", GW, "resumable session opened", **fields)
                else:
                    _fields(conn, job, **fields)
        except (Interrupted, YouTubeError) as e:
            return _handle(conn, job, e)
    with store.open(ws, video["sha256"]) as f:
        while True:
            with db.tenant(conn, ws):
                job = get(conn, job_id)
                if job["status"] == "cancelled":
                    return {"job": str(job_id), "status": "cancelled"}
                f.seek(nxt)
                data = f.read(chunk)
                try:
                    state, val = gw(conn).send_chunk(uri, data, nxt, size)
                except (Interrupted, YouTubeError) as e:
                    return _handle(conn, job, e)
                if state == "done":
                    return _uploaded(conn, job, val, "upload finished")
                nxt = val
                _fields(conn, job, bytes_confirmed=nxt)


def _uploaded(conn, job, video, note, reconciled=False):
    ev = {"yt_video_id": video["id"], "reconciled": reconciled,
          "echo": {k: video.get("status", {}).get(k) for k in ("privacyStatus", "publishAt", "containsSyntheticMedia")}}
    steps = dict(job["steps"])
    steps["disclosure"] = {"status": "ok" if "containsSyntheticMedia" in (video.get("status") or {}) else "not_echoed",
                           "sent": None, "echoed": ev["echo"].get("containsSyntheticMedia"),
                           "note": "YouTube echoes containsSyntheticMedia in the insert response only; videos.list does"
                                   " not return it"}
    move(conn, job, "uploaded", GW, note, ev, yt_video_id=video["id"], steps=Jsonb(steps), session_ciphertext=None,
         session_nonce=None)
    return None


def _compare(v, pkg, job) -> list[str]:
    if v is None:
        return ["YouTube has no video with that id"]
    bad = []
    sn, st = v.get("snippet", {}), v.get("status", {})
    if sn.get("channelId") != job["expected_youtube_channel"]:
        bad.append(f"the video is on channel {sn.get('channelId')}, not {job['expected_youtube_channel']}")
    if sn.get("title") != pkg["title"]:
        bad.append("the title differs")
    if job["marker"] not in (sn.get("tags") or []):
        bad.append("the marker tag is missing")
    want = "private" if pkg["visibility"] == "scheduled" else pkg["visibility"]
    if st.get("privacyStatus") != want:
        bad.append(f"visibility is {st.get('privacyStatus')}, approved {want}")
    if pkg["publish_at"] is not None:
        got = st.get("publishAt")
        want_at = pkg["publish_at"].astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")
        if not got or dt.datetime.fromisoformat(got.replace("Z", "+00:00")) != pkg["publish_at"]:
            bad.append(f"scheduled time is {got}, approved {want_at}")
    if st.get("uploadStatus") in ("failed", "rejected", "deleted"):
        bad.append(f"YouTube says the upload {st['uploadStatus']}")
    for lang in pkg["localizations"]:
        if lang not in (v.get("localizations") or {}):
            bad.append(f"the {lang} localization is missing")
    return bad


def _thumbnail(conn, store, ws, job, pkg, g):
    if job["steps"].get("thumbnail", {}).get("status") == "ok":
        return job["steps"]["thumbnail"]
    data = C.read_bytes(store, ws, pkg["thumbnail_sha256"])
    try:
        meta = PK.check_thumbnail_file(data)
    except PK.PackageError as e:
        return {"status": "failed", "error": str(e)}
    try:
        res = g.set_thumbnail(job["yt_video_id"], data, meta["mime"])
    except QuotaExhausted as e:
        return {"status": "pending", "retry": True, "quota": True, "error": str(e)}
    except Interrupted as e:
        return {"status": "pending", "retry": True, "error": str(e)}
    except YouTubeError as e:
        if (e.status or 0) >= 500:                     # YouTube's side failed: try again later, never substitute
            return {"status": "pending", "retry": True, "error": str(e)}
        controls.manual(conn, task="Allow custom thumbnails, then retry", kind="account_action",
                        reason=f"YouTube refused the thumbnail: {e}", instructions="YouTube allows custom thumbnails"
                        " only on verified channels. Verify the channel at youtube.com/verify, then reopen this job in"
                        " CreatorOS. CreatorOS will not substitute another thumbnail.", channel_id=job["channel_id"],
                        job_id=job["id"], production_id=job["production_id"], dedupe=f"thumb:{job['id']}")
        return {"status": "failed", "error": str(e), "sha256": pkg["thumbnail_sha256"]}
    urls = [x.get("url") for i in res.get("items", []) for x in i.values() if isinstance(x, dict)]
    after = g.video(job["yt_video_id"], parts="snippet") or {}
    seen = [x.get("url") for x in (after.get("snippet", {}).get("thumbnails") or {}).values()]
    ok = bool(urls) and any(u in seen for u in urls)
    return {"status": "ok" if ok else "failed", "sha256": pkg["thumbnail_sha256"], "urls": urls,
            "verified": "the video now reports the uploaded thumbnail" if ok else "YouTube did not report the new thumbnail"}


def _captions(conn, store, ws, job, pkg, g):
    if job["steps"].get("captions", {}).get("status") == "ok":
        return job["steps"]["captions"]
    if pkg["caption_artefact_id"] is None:
        return {"status": "not_requested"}
    if job["steps"].get("captions", {}).get("status") == "ok":
        return job["steps"]["captions"]
    a = conn.execute("select * from artefact where id = %s", (pkg["caption_artefact_id"],)).fetchone()
    if a is None or a["production_id"] != job["production_id"]:
        return {"status": "failed", "error": "the caption file belongs to a different render; refused"}
    srt = C.read_bytes(store, ws, a["sha256"])
    plan = C.plan(conn, store, ws, job["production_id"]) or {}
    try:
        cues = PK.parse_srt(srt.decode(), plan.get("duration"))
    except PK.PackageError as e:
        return {"status": "failed", "error": str(e)}
    prev = conn.execute("select yt_caption_id from caption_upload where job_id = %s and language = %s and outcome = 'ok'"
                        " order by created_at desc limit 1", (job["id"], pkg["caption_language"])).fetchone()
    try:
        existing = {c["id"]: c for c in g.captions(job["yt_video_id"])}
        rid = prev["yt_caption_id"] if prev and prev["yt_caption_id"] in existing else None
        if rid is None:
            same = [k for k, c in existing.items() if c["snippet"]["language"] == pkg["caption_language"]
                    and c["snippet"].get("name", "") == pkg["caption_name"]]
            if same:                                     # sent before, answer lost: adopt, do not add a second track
                rid = same[0]
                res = {"id": rid}
                op = "adopted"
            else:
                res = g.put_caption(job["yt_video_id"], pkg["caption_language"], pkg["caption_name"], srt)
                op = "insert"
        else:
            res = g.put_caption(job["yt_video_id"], pkg["caption_language"], pkg["caption_name"], srt, existing_id=rid)
            op = "update"
        listed = g.captions(job["yt_video_id"])
    except QuotaExhausted as e:
        return {"status": "pending", "retry": True, "quota": True, "error": str(e)}
    except Interrupted as e:
        return {"status": "pending", "retry": True, "error": str(e)}
    except YouTubeError as e:
        if (e.status or 0) >= 500:
            return {"status": "pending", "retry": True, "error": str(e)}
        conn.execute("insert into caption_upload (workspace_id, job_id, artefact_id, sha256, language, name, operation, outcome,"
                     " detail, author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, 'insert', 'failed', %s,"
                     " 'step', 'publish.gateway')", (job["id"], a["id"], a["sha256"], pkg["caption_language"],
                                                     pkg["caption_name"], Jsonb({"error": str(e)})))
        return {"status": "failed", "error": str(e)}
    ok = any(c["id"] == res["id"] and c["snippet"]["language"] == pkg["caption_language"] for c in listed)
    conn.execute("insert into caption_upload (workspace_id, job_id, artefact_id, sha256, language, name, yt_caption_id, operation,"
                 " outcome, detail, author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s, %s, %s, 'step',"
                 " 'publish.gateway')", (job["id"], a["id"], a["sha256"], pkg["caption_language"], pkg["caption_name"],
                                         res["id"], "update" if op == "update" else "insert", "ok" if ok else "failed",
                                         Jsonb({"cues": len(cues), "how": op})))
    return {"status": "ok" if ok else "failed", "track": res["id"], "language": pkg["caption_language"], "cues": len(cues),
            "operation": op}


def _playlist(conn, store, ws, job, pkg, g):
    pid = pkg["playlist_yt_id"]
    if not pid:
        return {"status": "not_requested"}
    if job["steps"].get("playlist", {}).get("status") == "ok":
        return job["steps"]["playlist"]
    try:
        pl = g.playlist(pid)
        if pl is None:
            controls.manual(conn, task="Fix the playlist for this video", kind="platform_setting",
                            reason=f"playlist {pid} does not exist or cannot be seen", instructions="Check the playlist id"
                            " in YouTube Studio and correct the publishing details, or add the video to the playlist by"
                            " hand. CreatorOS never creates playlists.", channel_id=job["channel_id"], job_id=job["id"],
                            dedupe=f"playlist:{job['id']}")
            return {"status": "failed", "error": f"playlist {pid} was not found"}
        if pl["snippet"]["channelId"] != job["expected_youtube_channel"]:
            return {"status": "failed", "error": f"playlist {pid} belongs to another channel; refused"}
        if not g.in_playlist(pid, job["yt_video_id"]):
            g.add_to_playlist(pid, job["yt_video_id"])
        ok = g.in_playlist(pid, job["yt_video_id"])
    except QuotaExhausted as e:
        return {"status": "pending", "retry": True, "quota": True, "error": str(e)}
    except Interrupted as e:
        return {"status": "pending", "retry": True, "error": str(e)}
    except YouTubeError as e:
        if (e.status or 0) >= 500:
            return {"status": "pending", "retry": True, "error": str(e)}
        return {"status": "failed", "error": str(e)}
    return {"status": "ok" if ok else "failed", "playlist": pid}


def _needs_reauth(conn, job, why):
    move(conn, job, "needs_attention", GW, f"publishing permission lost: {why}")
    controls.manual(conn, task="Reconnect publishing for this channel", kind="permission_troubleshooting",
                    reason=why[:400], instructions="Google no longer accepts CreatorOS's publishing access (it expired or"
                    " was withdrawn). Reconnect publishing from the channel page, then requeue the job.",
                    channel_id=job["channel_id"], job_id=job["id"], dedupe=f"reauth:{job['channel_id']}")


def _soft_fail(conn, job, why, quota=False):
    """A temporary failure: keep everything, try again later. Quota waits for the Pacific-time reset."""
    if quota:
        nxt = dt.datetime.combine(youtube.today_pt() + dt.timedelta(days=1), dt.time(0, 5), youtube.PT)
    else:
        nxt = dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=min(60, 2 ** min(job["attempts"], 6)))
    conn.execute("insert into upload_event (workspace_id, job_id, from_status, to_status, note, author_kind, author_ref) values"
                 " (app_workspace(), %s, %s, %s, %s, 'step', 'publish.gateway')", (job["id"], job["status"], job["status"],
                                                                                   f"will retry after {nxt:%Y-%m-%d %H:%M %Z}: {why}"[:2000]))
    _fields(conn, job, next_attempt_at=nxt, status_reason=why[:500])
    audit.append(conn, actor_kind="step", actor_ref="publish.gateway", action="publish.job_retry_later", subject=str(job["id"]),
                 detail={"why": why[:300], "quota": quota})
    return {"job": str(job["id"]), "status": job["status"], "reason": why, "retry_at": str(nxt)}


def _handle(conn, job, e):
    if isinstance(e, NeedsReauth):
        _needs_reauth(conn, job, str(e))
        return {"job": str(job["id"]), "status": "needs_attention", "reason": str(e)}
    if isinstance(e, QuotaExhausted):
        return _soft_fail(conn, job, str(e), quota=True)
    if isinstance(e, Interrupted) or (e.status or 0) >= 500:
        return _soft_fail(conn, job, str(e))
    move(conn, job, "failed", GW, f"YouTube refused: {e}", {"status": e.status, "reason": e.reason})
    return {"job": str(job["id"]), "status": "failed", "reason": str(e)}


def history(conn, job_id):
    return conn.execute("select * from upload_event where job_id = %s order by created_at", (job_id,)).fetchall()
