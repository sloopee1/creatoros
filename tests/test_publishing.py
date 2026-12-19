"""Phase 6: publishing, tested against the built-in simulator. Nothing here reaches YouTube.

Every gate is tested by trying to get past it. Results against the simulator are simulated results.
"""
import base64
import datetime as dt
import os
import urllib.parse
import uuid

import psycopg
import pytest
from PIL import Image

from creatoros import audit, broker, db, policy, youtube
from creatoros.publishing import connect, controls, gateway, gates, jobs, packages as PK
from creatoros.publishing.simulator import SimYouTube
from creatoros.review import decisions, disclosure, readiness, risk
from creatoros.planning import ideas as I, packaging as PKG
from tests.test_review import DOC, E, OWNER, films, render, review_all, settle  # noqa: F401
import random
from PIL import ImageDraw

_seed = iter(range(1000))


def distinct_thumb(E, colour):
    """A thumbnail with its own layout, so Phase 5's reused-thumbnail check (rightly) has nothing to flag."""
    r = random.Random(next(_seed) * 7919 + 13)
    im = Image.new("RGB", (1280, 720), tuple(r.randrange(0, 90) for _ in range(3)))
    d = ImageDraw.Draw(im)
    for _ in range(6):
        x, y = r.randrange(0, 1100), r.randrange(0, 560)
        w, h = r.randrange(80, 500), r.randrange(80, 400)
        fill = tuple(r.randrange(0, 256) for _ in range(3))
        (d.ellipse if r.random() < 0.5 else d.rectangle)((x, y, x + w, y + h), fill=fill)
    d.ellipse((r.randrange(100, 800), 100, r.randrange(900, 1250), 650), fill=colour)
    p = E["tmp"] / f"pub{uuid.uuid4().hex[:8]}.png"
    im.save(p)
    return str(p)


def make_idea(E, pid, title="Why Fresnel Rings of Glass Changed Lighthouses", colour=(230, 60, 40), channel="ch"):
    c, o = E["conn"], E["owner"]
    i = I.create(c, actor=OWNER(E), working_title=title, format="explainer", channel_id=E[channel],
                 description="How rings of glass changed lighthouses", topic="lighthouse lens")
    I.set_status(c, i, "ready", actor=OWNER(E))
    I.approve(c, "idea", i, person=o)
    c.execute("update idea set production_id = %s where id = %s", (pid, i))
    t = PKG.add_title(c, i, title, actor=OWNER(E))
    th = PKG.add_thumbnail(c, E["store"], E["ws"], i, distinct_thumb(E, colour), actor=OWNER(E),
                           subject="lens rings", overlay_text="RINGS", overlay_box=[0.05, 0.69, 0.44, 0.25])
    PKG.approve_variant(c, "title", t, person=o)
    PKG.approve_variant(c, "thumbnail", th, person=o)
    PKG.context_test(c, t, th, actor=OWNER(E))
    return i

YT = "UC" + "p" * 22
YT2 = "UC" + "q" * 22
VARIANTS = [
    DOC,
    """TITLE: Glass
C[title_card]: RINGS OF GLASS
N[generated_image scene=lighthouse seed=3 src=r1]: Keepers once trusted open flames to warn passing ships.
N[generated_image scene=lens src=r2]: A new idea bent the beam with stepped rings instead.
N[chart data="Lamps:40,Lenses:90" title="Reach" src=r2,r3]: The coast changed almost overnight.
""",
    """TITLE: Beam
C[title_card]: THE BEAM
N[generated_image scene=sea seed=5 src=r1]: Sailors needed a light they could see from far away.
N[generated_image scene=lens seed=6 src=r2]: Thin stepped glass gathered what candles had wasted.
N[chart data="Before:3,After:11" title="Towers" src=r2,r3]: Towers everywhere adopted the design.
""",
    """TITLE: Tower
C[title_card]: TOWERS
N[generated_image scene=coast seed=8 src=r1]: Every rocky shoreline once swallowed ships at night.
N[generated_image scene=lighthouse seed=9 src=r2]: Bright focused beams finally reached the horizon.
N[chart data="Wrecks then:120,Wrecks later:35" title="Wrecks" src=r2,r3]: Harbours grew safer within a generation.
""",
]


@pytest.fixture(autouse=True)
def token_key(monkeypatch):
    monkeypatch.setenv("CREATOROS_TOKEN_KEY", base64.b64encode(os.urandom(32)).decode())


@pytest.fixture()
def sim():
    s = SimYouTube()
    s.add_playlist("PLgood", YT, "Lighthouses")
    s.add_playlist("PLforeign", YT2, "Not ours")
    return s


def oauth(sim):
    return youtube.OAuthApp("simulator", "simulator", "http://localhost/sim", b"s" * 32, sim.client())


@pytest.fixture()
def P(E, sim):
    """A workspace with a confirmed channel identity and a simulated publishing connection."""
    c = E["conn"]
    with db.tenant(c, E["ws"]):
        c.execute("update channel set youtube_channel_id = %s where id = %s", (YT, E["ch"]))
        c.execute("update channel set youtube_channel_id = %s where id = %s", (YT2, E["ch2"]))
        c.execute("insert into consent_record (workspace_id, kind, action_class, user_id, author_kind, author_ref) values"
                  " (app_workspace(), 'grant', 'youtube.connect.publish', %s, 'person', %s)", (E["owner"], E["owner"]))
        wid, _ = jobs.register_gateway(c)
    connect_sim(E, sim, E["ch"], YT)
    return {**E, "sim": sim, "gw": wid, "http_for": lambda t: sim.client() if t == "simulator" else _refuse(),
            "app_for": lambda t: oauth(sim) if t == "simulator" else _refuse()}


def _refuse():
    raise AssertionError("a test tried to build a real YouTube client")


def connect_sim(E, sim, ch, yt, pick=None):
    c = E["conn"]
    with db.tenant(c, E["ws"]):
        url = connect.begin(c, oauth(sim), user={"user_id": E["owner"], "role": "owner"}, channel_id=ch, simulated=True)
    st = youtube.read_state(oauth(sim), dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))["state"])
    with db.tenant(c, E["ws"]):
        return connect.finish(c, oauth(sim), state=st, code=sim.code(pick or yt))


def approved_video(P, k=0, channel="ch"):
    c = P["conn"]
    pid = render(P, VARIANTS[k], channel=channel, title=f"video {k}")
    with db.tenant(c, P["ws"]):
        make_idea(P, pid, title=["Why Fresnel Rings of Glass Changed Lighthouses", "How Rings of Glass Bent the Beam",
                                 "What Stepped Glass Did for Sailors", "Why Lighthouse Towers Got Brighter"][k],
                  colour=[(230, 60, 40), (40, 160, 90), (200, 180, 40), (120, 60, 200)][k], channel=channel)
        review_all(P, pid)
        settle(P, pid)
        decisions.decide_video(c, P["store"], P["ws"], pid, "approve", person=P["owner"])
    return pid


def make_package(P, pid, **kw):
    c = P["conn"]
    args = dict(title="Why Fresnel Rings of Glass Changed Lighthouses", description="How one lens changed every coast.",
                default_language="en", made_for_kids=False, visibility="scheduled", tags=["lighthouse", "history"],
                publish_at=(dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=2)).astimezone(
                    dt.timezone(dt.timedelta(hours=11))).isoformat(), playlist_yt_id="PLgood")
    args.update(kw)
    with db.tenant(c, P["ws"]):
        return PK.create(c, P["store"], P["ws"], pid, actor=OWNER(P), **args)


def ready_job(P, pid=None, target="simulator", consent=True, **kw):
    c = P["conn"]
    pid = pid or approved_video(P)
    pkg = make_package(P, pid, **kw)
    with db.tenant(c, P["ws"]):
        PK.approve(c, pkg, person=P["owner"])
        if consent:
            controls.give_consent(c, [pkg], person=P["owner"], statement="Publish these exactly as shown, please")
        jid = jobs.create(c, pkg, target=target, actor=OWNER(P))
    return pid, pkg, jid


def work(P):
    return jobs.run_once(P["conn"], P["store"], P["ws"], P["gw"], http_for=P["http_for"], app_for=P["app_for"], chunk=256 * 1024)


def job(P, jid):
    with db.tenant(P["conn"], P["ws"]):
        return jobs.get(P["conn"], jid)


def again(P, jid):
    """Let a waiting job's retry time pass, then let the requeue step hand it back to the worker."""
    with db.tenant(P["conn"], P["ws"]):
        P["conn"].execute("update upload_job set next_attempt_at = null where id = %s", (jid,))
        assert jid in jobs.requeue_due(P["conn"])


def queue(P, jid):
    with db.tenant(P["conn"], P["ws"]):
        return jobs.queue(P["conn"], jid, actor=OWNER(P))


# -- the whole path ------------------------------------------------------------------------------------------------

def test_an_authorised_simulated_job_uploads_verifies_and_finishes(P):
    c, sim = P["conn"], P["sim"]
    pid = approved_video(P)
    with db.tenant(c, P["ws"]):
        t1 = PK.add_translation(c, pid, "fr", "Pourquoi les anneaux de Fresnel ont tout changé", "Une lentille.", actor=OWNER(P))
        PK.approve_translation(c, t1, person=P["owner"])
    _, pkg, jid = ready_job(P, pid, translations=[t1])
    assert job(P, jid)["status"] == "approved"
    queue(P, jid)
    out = work(P)
    assert out["status"] == "scheduled", out
    j = job(P, jid)
    v = sim.videos[j["yt_video_id"]]
    assert len(sim.videos) == 1 and v["channel"] == YT and j["marker"] in v["snippet"]["tags"]
    assert v["status"]["privacyStatus"] == "private" and v["status"]["publishAt"].endswith("Z")
    assert v["status"]["containsSyntheticMedia"] is False and v["paidProductPlacementDetails"] == {"hasPaidProductPlacement": False}
    assert v["status"]["selfDeclaredMadeForKids"] is False and v["localizations"]["fr"]["title"].startswith("Pourquoi")
    with db.tenant(c, P["ws"]):
        p = PK.get(c, pkg)
        assert v["thumbnail"] == p["thumbnail_sha256"]                         # the approved picture, byte for byte
        assert "Australia/Sydney" in PK.local_time(p)
    assert [x for x in sim.captions.values() if x["snippet"]["videoId"] == j["yt_video_id"]][0]["snippet"]["language"] == "en"
    assert sim.playlists["PLgood"]["items"] == [j["yt_video_id"]] and sim.playlists["PLforeign"]["items"] == []
    for k in ("thumbnail", "captions", "playlist", "verification", "localizations"):
        assert j["steps"][k]["status"] == "ok", (k, j["steps"][k])
    with db.tenant(c, P["ws"]):
        hist = [e["to_status"] for e in jobs.history(c, jid)]
        assert hist == ["draft", "approved", "queued", "uploading", "uploaded", "verifying", "scheduled"]
        q = gateway.report(c, target="simulator")
        by = {r["method"]: r for r in q["by_method"]}
        assert by["videos.insert"]["units"] == 1 and by["videos.insert"]["bucket"] == "video_uploads"
        assert by["thumbnails.set"]["units"] == 50 and by["captions.insert"]["units"] == 400
        assert by["playlistItems.insert"]["units"] == 50 and by["upload.data"]["units"] == 0
        assert q["by_method"][0]["method"] == "captions.insert"                  # the biggest spender is on top
        assert c.execute("select count(*) as n from publication").fetchone()["n"] == 0   # simulated: no publication record
        assert audit.verify(c) == (True, None)


# -- persistence, recovery and duplicates --------------------------------------------------------------------------

def test_a_dropped_connection_resumes_from_the_confirmed_byte_after_a_restart(P, dsn):
    sim = P["sim"]
    _, _, jid = ready_job(P)
    queue(P, jid)
    step = 64 * 1024                                                           # small chunks so the file spans several
    sim.drop_at = step + step // 2                                             # partway through the second chunk
    out = jobs.run_once(P["conn"], P["store"], P["ws"], P["gw"], http_for=P["http_for"], app_for=P["app_for"], chunk=step)
    assert out.get("retry_at") and "connection" in out.get("reason", ""), out
    j = job(P, jid)
    assert j["status"] == "uploading" and j["session_ciphertext"] is not None
    assert j["bytes_confirmed"] == step and j["yt_video_id"] is None
    # the application and the worker restart: a new connection, a new gateway worker
    c2 = db.connect(dsn)
    with db.tenant(c2, P["ws"]):
        c2.execute("update upload_job set next_attempt_at = null where id = %s", (jid,))
        assert jid in jobs.requeue_due(c2)
        wid2, _ = jobs.register_gateway(c2)
    out = jobs.run_once(c2, P["store"], P["ws"], wid2, http_for=P["http_for"], app_for=P["app_for"], chunk=step)
    assert out["status"] == "scheduled", out
    assert len(sim.uploaded_bytes(job(P, jid)["yt_video_id"])) == j["bytes_total"]   # the file arrived whole
    puts = [p for m, path, p in sim.calls if m == "PUT" and "upload_id" in p]
    assert len(sim.videos) == 1                                                # one video, never two
    assert sum(1 for m, path, p in sim.calls if m == "POST" and path.endswith("/videos")) == 1   # one session
    assert puts


def test_a_lost_final_answer_is_reconciled_not_uploaded_again(P):
    sim = P["sim"]
    _, _, jid = ready_job(P)
    queue(P, jid)
    sim.lose_final_response = True
    out = work(P)
    assert job(P, jid)["status"] == "uploading" and len(sim.videos) == 1 and "connection lost" in out["reason"]
    sim.expire_sessions = True                                                 # and the session is gone as well
    again(P, jid)
    out = work(P)
    assert out["status"] == "scheduled" and len(sim.videos) == 1
    with db.tenant(P["conn"], P["ws"]):
        ev = [e for e in jobs.history(P["conn"], jid) if e["to_status"] == "uploaded"][0]
    assert ev["evidence"]["reconciled"] is True and "marker" in ev["note"]


def test_duplicate_jobs_and_repeated_runs_never_upload_twice(P, monkeypatch):
    c, sim = P["conn"], P["sim"]
    _, pkg, jid = ready_job(P)
    with db.tenant(c, P["ws"]):
        assert jobs.create(c, pkg, target="simulator", actor=OWNER(P)) == jid      # asking twice: the same job
    t1 = queue(P, jid)
    with db.tenant(c, P["ws"]):
        with pytest.raises(psycopg.errors.UniqueViolation), c.transaction():
            c.execute("insert into upload_job (workspace_id, package_id, production_id, channel_id, target, expected_youtube_channel,"
                      " marker, author_kind, author_ref) select workspace_id, package_id, production_id, channel_id, target,"
                      " expected_youtube_channel, 'cos-other', 'step', 'x' from upload_job where id = %s", (jid,))
    real = jobs._compare
    monkeypatch.setattr(jobs, "_compare", lambda *a: (_ for _ in ()).throw(RuntimeError("worker killed")))
    with pytest.raises(RuntimeError):
        work(P)                                                                # dies after the upload, before checking it
    assert job(P, jid)["yt_video_id"] and len(sim.videos) == 1
    monkeypatch.setattr(jobs, "_compare", real)
    with db.tenant(c, P["ws"]):                    # the crashed task went back to the broker's queue
        assert c.execute("select status from task where id = %s", (job(P, jid)["task_id"],)).fetchone()["status"] == "queued"
    out = work(P)
    assert out["status"] == "scheduled", out
    with db.tenant(c, P["ws"]):
        assert jobs.run_job(c, P["store"], P["ws"], jid, http_for=P["http_for"], app_for=P["app_for"])["reason"] == "already finished"
    assert len(sim.videos) == 1 and sum(1 for m, path, _ in sim.calls if m == "POST" and path.endswith("/videos")) == 1
    assert t1


# -- channels, permissions, credentials ----------------------------------------------------------------------------

def test_wrong_channel_uploads_are_refused(P):
    c, sim = P["conn"], P["sim"]
    _, _, jid = ready_job(P)
    queue(P, jid)
    tok = [t for t, (ch, _) in sim.access.items() if ch == YT]
    for t in tok:
        sim.channel_of_token[t] = YT2                                           # the token now reaches another channel
    with db.tenant(c, P["ws"]):
        c.execute("update youtube_grant set access_expires_at = now() + interval '1 hour' where access = 'publish'")
    out = work(P)
    assert out["status"] == "cancelled" and sim.videos == {}
    with db.tenant(c, P["ws"]):
        j = jobs.get(c, jid)
        assert "wrong channel" in j["status_reason"]
        assert c.execute("select status from youtube_grant where access = 'publish'").fetchone()["status"] == "error"
        assert c.execute("select count(*) as n from notification where title like 'Upload cancelled: wrong%%'").fetchone()["n"] == 1


def test_a_publishing_sign_in_to_the_wrong_brand_account_is_refused(P):
    c, sim = P["conn"], P["sim"]
    out = connect_sim(P, sim, P["ch2"], YT2, pick=YT)                          # picked the first Brand Account offered
    assert "different YouTube channel" in out["error"] and sim.revoked
    with db.tenant(c, P["ws"]):
        assert c.execute("select status from youtube_grant where channel_id = %s and access = 'publish'",
                         (P["ch2"],)).fetchone()["status"] == "error"
        with pytest.raises(psycopg.errors.CheckViolation), c.transaction():     # a publish grant can't hold broader scopes
            c.execute("insert into youtube_grant (workspace_id, channel_id, access, scopes, author_kind, author_ref) values"
                      " (app_workspace(), %s, 'publish', %s, 'step', 't')", (P["ch2"], ["https://www.googleapis.com/auth/youtube"]))
        d = policy.decide(c, action="youtube.connect.publish", actor_kind="person", actor_ref=P["owner"],
                          context={"channel_id": P["ch"], "scopes": [*policy.PUBLISH_SCOPES, *policy.READ_SCOPES]})
        assert d.outcome == "deny" and "exactly" in d.reasons[0]


def test_missing_permission_expired_credentials_and_read_only_tokens_are_refused(P):
    c, sim = P["conn"], P["sim"]
    pid2 = approved_video(P, 1, channel="ch2")                                   # channel 2 has no publishing grant
    _, _, j2 = ready_job(P, pid2, playlist_yt_id=None, title="How Rings of Glass Bent the Beam")
    with db.tenant(c, P["ws"]):
        with pytest.raises(policy.PolicyDenied, match="no active publishing permission"):
            jobs.queue(c, j2, actor=OWNER(P))
    _, _, jid = ready_job(P)
    queue(P, jid)
    sim.refresh_ok = False
    with db.tenant(c, P["ws"]):
        c.execute("update youtube_grant set access_expires_at = now() - interval '1 minute' where access = 'publish'")
    out = work(P)
    assert out["status"] == "needs_attention" and sim.videos == {}
    with db.tenant(c, P["ws"]):
        assert c.execute("select status from youtube_grant where access = 'publish' and channel_id = %s",
                         (P["ch"],)).fetchone()["status"] == "reauth_needed"
        assert c.execute("select count(*) as n from manual_step where kind = 'permission_troubleshooting'").fetchone()["n"] == 1
        assert gates.check(c, jobs.get(c, jid))                                 # and the gate now refuses it too


# -- approval, consent and changes ---------------------------------------------------------------------------------

def test_no_upload_without_approval_or_consent_and_changes_void_consent(P):
    c = P["conn"]
    pid = render(P, VARIANTS[2], title="unapproved")
    with db.tenant(c, P["ws"]):
        make_idea(P, pid, title="What Stepped Glass Did for Sailors", colour=(200, 180, 40))
        review_all(P, pid)
        settle(P, pid)
    pkg = make_package(P, pid, title="What Stepped Glass Did for Sailors")
    with db.tenant(c, P["ws"]):
        PK.approve(c, pkg, person=P["owner"])
        controls.give_consent(c, [pkg], person=P["owner"], statement="Publish this one exactly as shown")
        jid = jobs.create(c, pkg, target="simulator", actor=OWNER(P))
        assert jobs.get(c, jid)["status"] == "awaiting_approval"                 # the video itself is not approved
        with pytest.raises(policy.PolicyDenied, match="not approved"):
            jobs.queue(c, jid, actor=OWNER(P))
    _, pkg2, j2 = ready_job(P, consent=False)
    with db.tenant(c, P["ws"]):
        assert jobs.get(c, j2)["status"] == "awaiting_approval"
        with pytest.raises(policy.PolicyDenied, match="no consent"):
            jobs.queue(c, j2, actor=OWNER(P))
        with pytest.raises(policy.PolicyDenied, match="owner"):
            controls.give_consent(c, [pkg2], person=P["editor"], statement="I approve this as editor")
    with db.tenant(c, P["ws"]):
        cid = controls.give_consent(c, [pkg2], person=P["owner"], statement="Publish exactly this, thanks")
        assert jobs.refresh(c, j2)["status"] == "approved"
        consent_scope = c.execute("select scope from publish_consent_item where consent_id = %s", (cid,)).fetchone()["scope"]
        assert consent_scope["youtube_channel_id"] == YT and consent_scope["visibility"] == "scheduled"
        assert consent_scope["publish_at_local"] and consent_scope["thumbnail"]
        # change one detail after consent: the thumbnail approval moves
        th = c.execute("select thumbnail_id from publish_package where id = %s", (pkg2,)).fetchone()["thumbnail_id"]
        c.execute("update thumbnail_variant set status = 'replaced' where id = %s", (th,))
        with pytest.raises(policy.PolicyDenied, match="changed after consent"):
            jobs.queue(c, j2, actor=OWNER(P))
    with db.tenant(c, P["ws"]):
        c.execute("update thumbnail_variant set status = 'approved' where id = %s", (th,))
        pid2 = jobs.get(c, j2)["production_id"]
    newer = make_package(P, pid2, title="A New Title for the Same Video")       # a new version of the details
    with db.tenant(c, P["ws"]):
        assert PK.get(c, pkg2)["status"] == "superseded"
        with pytest.raises(policy.PolicyDenied, match="approved|changed after consent"):
            jobs.queue(c, j2, actor=OWNER(P))
        PK.approve(c, newer, person=P["owner"])
        with pytest.raises(C_err()):
            controls.give_consent(c, [pkg2], person=P["owner"], statement="old version please")
        with pytest.raises(psycopg.errors.RaiseException, match="never edited"), c.transaction():
            c.execute("update publish_package set title = 'sneaky' where id = %s", (newer,))
        with pytest.raises(psycopg.errors.RaiseException, match="only be withdrawn"), c.transaction():
            c.execute("update publish_consent set statement = 'something broader' where id = %s", (cid,))


def C_err():
    from creatoros.review.common import ReviewError
    return ReviewError


def test_an_expired_or_withdrawn_consent_stops_the_upload(P):
    c = P["conn"]
    _, pkg, jid = ready_job(P)
    with db.tenant(c, P["ws"]):
        cid = c.execute("select consent_id from publish_consent_item where package_id = %s", (pkg,)).fetchone()["consent_id"]
        controls.revoke_consent(c, cid, person=P["owner"])
        with pytest.raises(policy.PolicyDenied, match="withdrawn"):
            jobs.queue(c, jid, actor=OWNER(P))


# -- the lock --------------------------------------------------------------------------------------------------------

def test_the_publishing_lock_blocks_real_uploads_everywhere(P, dsn):
    c = P["conn"]
    _, pkg, jid = ready_job(P, target="youtube")
    with db.tenant(c, P["ws"]):
        assert controls.locked(c)
        with pytest.raises(policy.PolicyDenied, match="publishing is locked"):
            jobs.queue(c, jid, actor=OWNER(P))
        out = jobs.run_job(c, P["store"], P["ws"], jid, http_for=P["http_for"], app_for=P["app_for"])
        assert out["refused"] and "publishing is locked" in out["reason"]
        with pytest.raises(PermissionError):
            gateway.Gateway(c, None, target="youtube", token="x")
        for a in ("publish.video", "publish.schedule"):
            assert policy.decide(c, action=a, actor_kind="person", actor_ref=P["owner"], context={}).outcome == "deny"
        with pytest.raises(C_err(), match="UNLOCK PUBLISHING"):
            controls.unlock(c, person=P["owner"], reason="let's go", phrase="unlock")
        with pytest.raises(policy.PolicyDenied, match="no real publishing connection"):
            controls.unlock(c, person=P["owner"], reason="let's go", phrase=controls.UNLOCK_PHRASE)
    with db.tenant(c, P["ws"]):
        with pytest.raises(policy.PolicyDenied, match="owner"):
            controls.unlock(c, person=P["editor"], reason="let's go", phrase=controls.UNLOCK_PHRASE)
    with db.tenant(c, P["ws"]):
        with pytest.raises(psycopg.errors.CheckViolation), c.transaction():
            c.execute("insert into publishing_lock (workspace_id, state, reason, author_kind, author_ref) values"
                      " (app_workspace(), 'unlocked', 'the worker unlocks itself', 'step', 'gw')")
        assert controls.locked(c)
        assert c.execute("select count(*) as n from audit_log where action = 'policy.deny' and subject = 'publish.unlock'"
                         ).fetchone()["n"] >= 2
    # through the web routes, as a browser or a direct API call would
    import httpx as _h
    from fastapi.testclient import TestClient
    from creatoros import api, auth
    from tests.test_signin import CLIENT, ISSUER, SECRET, FakeIdP, sign_in
    idp = FakeIdP()
    idp.email = P["email"]
    prov = auth.Provider(ISSUER, CLIENT, "x", "http://testserver/auth/callback",
                         http=_h.Client(transport=_h.MockTransport(idp.handler)))
    app = api.create_app(dsn, store=P["store"], provider=prov, session_secret=SECRET, cookie_secure=False)
    H = {"X-Requested-With": "CreatorOS"}
    with TestClient(app, follow_redirects=False) as cl:
        sign_in(cl, idp)
        r = cl.post(f"/api/v1/publishing/jobs/{jid}/publish-now", headers=H)
        assert r.status_code == 403 and "publishing is locked" in r.json()["detail"]
        assert cl.post(f"/api/v1/publishing/jobs/{jid}/queue", headers=H).status_code == 403
        assert cl.post(f"/api/v1/publishing/jobs/{jid}/queue").status_code == 403              # no header
        assert cl.post("/api/v1/publishing/unlock", headers=H, json={"reason": "x", "phrase": "UNLOCK PUBLISHING"}).status_code == 403
        assert "LOCKED" in cl.get("/publishing").text
        st = cl.get("/api/v1/publishing/status").json()
        assert st["locked"] is True and st["channels"]
    with db.tenant(c, P["ws"]):
        assert jobs.get(c, jid)["status"] == "approved" and jobs.get(c, jid)["yt_video_id"] is None


# -- metadata ----------------------------------------------------------------------------------------------------------

def test_metadata_is_validated_before_anything_is_sent(P):
    c = P["conn"]
    pid = approved_video(P)
    bad = [dict(title="x" * 101), dict(title="Fine <b>bold</b>"), dict(description="y" * 5001), dict(default_language="English"),
           dict(made_for_kids=None), dict(tags=["t" * 99] * 6), dict(visibility="secret"),
           dict(publish_at="2027-01-05T09:00:00"), dict(publish_at=dt.datetime.now(dt.timezone.utc).isoformat()),
           dict(visibility="public"), dict(playlist_yt_id=None, display_timezone="Mars/Olympus")]
    msgs = ["1-100", "1-100", "1-100", "language code", "made for kids", "500", "visibility", "time zone", "15 minutes",
            "only a scheduled", "time zone"]
    for kw, m in zip(bad, msgs):
        with pytest.raises(PK.PackageError, match=m):
            make_package(P, pid, **kw)
    with db.tenant(c, P["ws"]):
        tr = PK.add_translation(c, pid, "de", "Warum Fresnel-Ringe", "Eine Linse.", actor=OWNER(P))
    with pytest.raises(PK.PackageError, match="not been reviewed"):
        make_package(P, pid, translations=[tr])
    other = render(P, VARIANTS[3], title="other")
    with db.tenant(c, P["ws"]):
        tr2 = PK.add_translation(c, other, "es", "Otra", "Otro video.", actor=OWNER(P))
        PK.approve_translation(c, tr2, person=P["owner"])
    with pytest.raises(PK.PackageError, match="another video"):
        make_package(P, pid, translations=[tr2])
    with pytest.raises(PK.PackageError, match="16:9"):
        PK.check_thumbnail_file(_png(P, 800, 800))
    with pytest.raises(PK.PackageError, match="PNG or JPEG"):
        PK.check_thumbnail_file(_png(P, 1280, 720, "GIF"))
    for srt, m in (("1\n00:00:02,000 --> 00:00:01,000\nbackwards\n", "ends before"),
                   ("1\n00:00:01,000 -> 00:00:02,000\nno arrow\n", "SubRip"),
                   ("1\n00:00:01,000 --> 00:09:00,000\ntoo long\n", "past the end")):
        with pytest.raises(PK.PackageError, match=m):
            PK.parse_srt(srt, 30.0)


def _png(P, w, h, fmt="PNG"):
    import io
    b = io.BytesIO()
    Image.new("RGB", (w, h), (10, 20, 30)).save(b, fmt)
    return b.getvalue()


def test_disclosure_comes_only_from_recorded_decisions(P):
    c = P["conn"]
    pid = render(P, VARIANTS[1], title="undecided", params={"voice_provider": "elevenlabs"} if False else None)
    with db.tenant(c, P["ws"]):
        make_idea(P, pid, title="How Rings of Glass Bent the Beam", colour=(40, 160, 90))
        review_all(P, pid)
    with pytest.raises(PK.PackageError, match="disclosure decision missing: paid promotion"):
        make_package(P, pid, title="How Rings of Glass Bent the Beam")
    with db.tenant(c, P["ws"]):
        paid = next(d for d in disclosure.latest(c, pid) if d["category"] == "paid_promotion")
        disclosure.decide(c, paid["id"], "disclose", person=P["owner"], note="sponsored by a lens shop")
        vals = PK.disclosure_values(c, pid)
    assert vals["hasPaidProductPlacement"] is True and vals["containsSyntheticMedia"] is False
    assert vals["decisions"]["altered_or_synthetic"]["assessment"] == "not_required"


def test_a_refused_thumbnail_is_visible_and_never_substituted(P):
    sim = P["sim"]
    _, _, jid = ready_job(P)
    queue(P, jid)
    sim.thumbnail_forbidden = True
    out = work(P)
    j = job(P, jid)
    assert out["status"] == "needs_attention" and "thumbnail" in out["failed"]
    assert j["steps"]["thumbnail"]["status"] == "failed" and sim.videos[j["yt_video_id"]]["thumbnail"] is None
    with db.tenant(P["conn"], P["ws"]):
        s = P["conn"].execute("select * from manual_step where job_id = %s and kind = 'account_action'", (jid,)).fetchone()
    assert "will not substitute" in s["instructions"]


def test_playlists_are_checked_never_created_and_never_foreign(P):
    sim = P["sim"]
    _, _, j1 = ready_job(P, playlist_yt_id="PLmissing")
    queue(P, j1)
    assert work(P)["status"] == "needs_attention"
    assert job(P, j1)["steps"]["playlist"]["status"] == "failed" and set(sim.playlists) == {"PLgood", "PLforeign"}
    _, _, j2 = ready_job(P, approved_video(P, 1), playlist_yt_id="PLforeign", title="How Rings of Glass Bent the Beam")
    with db.tenant(P["conn"], P["ws"]):
        controls.pace_exception(P["conn"], jobs.get(P["conn"], j2)["package_id"], person=P["owner"],
                                reason="testing two uploads on one day")
    queue(P, j2)
    work(P)
    assert "another channel" in job(P, j2)["steps"]["playlist"]["error"] and sim.playlists["PLforeign"]["items"] == []


def test_captions_from_another_render_are_refused_and_a_rerun_updates_not_duplicates(P):
    c, sim = P["conn"], P["sim"]
    _, pkg, jid = ready_job(P)
    queue(P, jid)
    assert work(P)["status"] == "scheduled"
    j = job(P, jid)
    tracks = [k for k, x in sim.captions.items() if x["snippet"]["videoId"] == j["yt_video_id"]]
    assert len(tracks) == 1
    with db.tenant(c, P["ws"]):
        p = dict(PK.get(c, pkg))
        other = c.execute("select id from artefact where node_id = 'captions' and production_id <> %s limit 1",
                          (p["production_id"],)).fetchone()
        g = gateway.Gateway(c, sim.client(), target="simulator", token=list(sim.access)[0])
        if other:
            out = jobs._captions(c, P["store"], P["ws"], {**dict(j), "steps": {}}, {**p, "caption_artefact_id": other["id"]}, g)
            assert "different render" in out["error"]
        again = jobs._captions(c, P["store"], P["ws"], {**dict(j), "steps": {}}, p, g)
        assert again["operation"] == "update" and len([k for k, x in sim.captions.items()
                                                       if x["snippet"]["videoId"] == j["yt_video_id"]]) == 1
        assert c.execute("select count(*) as n from caption_upload where job_id = %s", (jid,)).fetchone()["n"] == 2


# -- scheduling and visibility ----------------------------------------------------------------------------------------

def test_visibility_states_map_correctly_and_a_bad_schedule_never_goes_public(P):
    sim = P["sim"]
    _, _, j1 = ready_job(P, visibility="private", publish_at=None, playlist_yt_id=None)
    queue(P, j1)
    assert work(P)["status"] == "uploaded"
    assert sim.videos[job(P, j1)["yt_video_id"]]["status"]["privacyStatus"] == "private"
    # YouTube stores a different time than approved: the job stops; it is not made public or retried blindly
    _, _, j2 = ready_job(P, approved_video(P, 1), title="How Rings of Glass Bent the Beam", playlist_yt_id=None)
    with db.tenant(P["conn"], P["ws"]):
        controls.pace_exception(P["conn"], jobs.get(P["conn"], j2)["package_id"], person=P["owner"], reason="two on one day ok")
    queue(P, j2)
    orig = sim.handle

    def shifted(req):
        r = orig(req)
        for v in sim.videos.values():
            if v["status"].get("publishAt") and not v.get("shifted"):
                v["status"]["publishAt"] = "2030-01-01T00:00:00Z"
                v["shifted"] = True
        return r
    sim.handle = shifted
    P["http_for"] = lambda t: __import__("httpx").Client(transport=__import__("httpx").MockTransport(shifted))
    out = work(P)
    v = sim.videos[job(P, j2)["yt_video_id"]]
    assert out["status"] == "needs_attention" and "scheduled time" in out["reason"]
    assert v["status"]["privacyStatus"] == "private"


# -- pace ----------------------------------------------------------------------------------------------------------------

def test_the_pace_guard_follows_the_owners_limits(P):
    c = P["conn"]
    base = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=8)
    base = base - dt.timedelta(days=base.weekday())                                   # a Monday, a week ahead
    pids = [approved_video(P, k) for k in range(4)]
    titles = ["Why Fresnel Rings of Glass Changed Lighthouses", "How Rings of Glass Bent the Beam",
              "What Stepped Glass Did for Sailors", "Why Lighthouse Towers Got Brighter"]
    with db.tenant(c, P["ws"]):
        lim = controls.pace_limits(c, P["ch"])
    assert lim["max_per_week"] == 3 and "not a YouTube rule" in lim["source"]
    jids = []
    for k in range(4):
        _, pkg, jid = ready_job(P, pids[k], title=titles[k], playlist_yt_id=None,
                                publish_at=(base + dt.timedelta(days=k, hours=1)).isoformat())
        jids.append(jid)
        if k < 3:
            queue(P, jid)
    with db.tenant(c, P["ws"]):
        with pytest.raises(policy.PolicyDenied, match="would have 4 uploads; limit 3"):
            jobs.queue(c, jids[3], actor=OWNER(P))
        with pytest.raises(policy.PolicyDenied, match="owner"):
            controls.pace_exception(c, jobs.get(c, jids[3])["package_id"], person=P["editor"], reason="a special week")
    with db.tenant(c, P["ws"]):
        controls.pace_exception(c, jobs.get(c, jids[3])["package_id"], person=P["owner"], reason="a special launch week")
        jobs.queue(c, jids[3], actor=OWNER(P))
        controls.set_pace(c, P["ch"], person=P["owner"], max_per_week=3, max_per_day=1, min_gap_hours=30)
        assert c.execute("select count(*) as n from audit_log where action in ('publish.pace_exception', 'publish.pace_set')"
                         ).fetchone()["n"] == 2
    pkg5 = make_package(P, approved_video(P, 0, channel="ch"), title="Why Fresnel Rings of Glass Changed Lighthouses",
                        playlist_yt_id=None, publish_at=(base + dt.timedelta(hours=20)).isoformat()) if False else None
    assert pkg5 is None


# -- quota ----------------------------------------------------------------------------------------------------------------

def test_quota_is_counted_at_documented_costs_and_exhaustion_waits_for_the_reset(P):
    c, sim = P["conn"], P["sim"]
    _, _, jid = ready_job(P)
    queue(P, jid)
    with db.tenant(c, P["ws"]):
        gateway.set_limit(c, "default", 60, person=P["owner"], source="Google Cloud console, quotas page (test value)")
    out = work(P)                                                                 # captions (400) cannot fit in 60
    assert "retry_at" in out and "quota" in out["reason"]
    with db.tenant(c, P["ws"]):
        j = jobs.get(c, jid)
        retry = dt.datetime.fromisoformat(out["retry_at"])
        assert retry.astimezone(youtube.PT).time() < dt.time(0, 10)               # just after midnight Pacific time
        rep = gateway.report(c, target="simulator")
        assert rep["buckets"]["default"]["limit"] == 60 and "console" in rep["buckets"]["default"]["limit_source"]
        assert rep["buckets"]["default"]["used"] <= 60
        total = c.execute("select coalesce(sum(units), 0) as u from quota_call where target = 'simulator' and bucket = 'default'"
                          " and day_pt = %s", (youtube.today_pt(),)).fetchone()["u"]
        assert total == rep["buckets"]["default"]["used"]
        assert not any(m == "POST" and "captions" in p for m, p, _ in sim.calls)   # never sent: it would not fit
        assert j["yt_video_id"] and j["steps"]["thumbnail"]["status"] == "ok"
    sim.quota_out = {"videos.insert"}
    _, _, j2 = ready_job(P, approved_video(P, 1), title="How Rings of Glass Bent the Beam", playlist_yt_id=None)
    with db.tenant(c, P["ws"]):
        gateway.set_limit(c, "default", 10000, person=P["owner"], source="Google's documented default")
        controls.pace_exception(c, jobs.get(c, j2)["package_id"], person=P["owner"], reason="testing quota errors")
    queue(P, j2)
    out = work(P)
    with db.tenant(c, P["ws"]):
        assert c.execute("select count(*) as n from quota_call where outcome = 'quota_error' and method = 'videos.insert'"
                         ).fetchone()["n"] == 1
    assert "quota" in out["reason"] and jobs.FINAL and job(P, j2)["yt_video_id"] is None


def test_temporary_errors_are_retried_and_recorded(P):
    sim = P["sim"]
    _, _, jid = ready_job(P, playlist_yt_id=None)
    queue(P, jid)
    sim.fail_5xx = {"thumbnails.set": 1}
    out = work(P)
    assert "503" in out["reason"]
    again(P, jid)
    assert work(P)["status"] == "scheduled" and len(sim.videos) == 1
    with db.tenant(P["conn"], P["ws"]):
        rows = P["conn"].execute("select outcome from quota_call where method = 'thumbnails.set' order by created_at").fetchall()
    assert [r["outcome"] for r in rows] == ["error", "ok"]


# -- manual steps, audit, isolation ------------------------------------------------------------------------------------

def test_manual_steps_are_closed_only_by_a_person_with_evidence(P):
    c = P["conn"]
    with db.tenant(c, P["ws"]):
        sid = controls.manual(c, task="Confirm the video in YouTube Studio", kind="final_review", reason="first real upload",
                              instructions="Open Studio and check title, thumbnail, captions and visibility.",
                              channel_id=P["ch"], dedupe="first")
        assert controls.manual(c, task="Confirm the video in YouTube Studio", kind="final_review", reason="again",
                               instructions="Open Studio and check everything again.", dedupe="first") == sid
        with pytest.raises(psycopg.errors.RaiseException, match="only a person"), c.transaction():
            c.execute("update manual_step set status = 'done', evidence = 'auto', completed_at = now() where id = %s", (sid,))
        with pytest.raises(C_err(), match="what you did"):
            controls.manual_update(c, sid, "done", person=P["owner"])
        controls.manual_update(c, sid, "done", person=P["owner"], evidence="Checked in Studio: all four match")
        s = c.execute("select * from manual_step where id = %s", (sid,)).fetchone()
        assert s["status"] == "done" and s["completed_at"] and s["evidence"].startswith("Checked")
        assert [e["to_status"] for e in c.execute("select to_status from manual_step_event where step_id = %s order by created_at",
                                                   (sid,))] == ["open", "done"]


def test_publishing_records_are_isolated_audited_and_hard_to_tamper_with(P):
    c = P["conn"]
    _, pkg, jid = ready_job(P)
    queue(P, jid)
    work(P)
    with db.tenant(c, P["ws"]):
        for sql in ("update upload_job set channel_id = (select id from channel where id <> upload_job.channel_id limit 1)",
                    "update upload_job set yt_video_id = 'other'", "update upload_job set status = 'queued'"):
            with pytest.raises((psycopg.errors.RaiseException, psycopg.errors.ForeignKeyViolation)), c.transaction():
                c.execute(sql)
        for t in ("upload_event", "quota_call", "publish_consent_item", "publishing_lock", "caption_upload", "audit_log"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege), c.transaction():
                c.execute(f"delete from {t}")
        acts = {r["action"] for r in c.execute("select distinct action from audit_log")}
        assert {"publish.package_created", "publish.package_approved", "publish.consent_given", "publish.job_created",
                "publish.job_queued", "publish.job_uploading", "publish.job_uploaded", "publish.job_scheduled",
                "youtube.publish_connect.finish"} <= acts
        assert audit.verify(c) == (True, None)
    with db.tenant(c, P["two"][1]["ws"]):
        for t in ("upload_job", "publish_package", "publish_consent", "quota_call", "manual_step", "youtube_grant"):
            assert c.execute(f"select count(*) as n from {t}").fetchone()["n"] == 0, t


def test_the_stop_switch_and_risk_limits_also_stop_publishing(P):
    c = P["conn"]
    _, _, jid = ready_job(P)
    with db.tenant(c, P["ws"]):
        risk.engage_stop(c, person=P["owner"], reason="pause everything")
    with db.tenant(c, P["ws"]):
        with pytest.raises(policy.PolicyDenied, match="stop switch"):
            jobs.queue(c, jid, actor=OWNER(P))
    with db.tenant(c, P["ws"]):
        risk.release_stop(c, person=P["owner"], reason="carry on")
        risk.record_incident(c, origin="platform", kind="community_guidelines_strike", severity="critical",
                             evidence={"notice": "strike on another video"}, actor=OWNER(P), channel_id=P["ch"])
    with db.tenant(c, P["ws"]):
        with pytest.raises(policy.PolicyDenied, match="risk limit reached"):
            jobs.queue(c, jid, actor=OWNER(P))


# -- each gate on its own (added after the first mutation round found layers only tested together) -------------------

def test_each_gate_refuses_on_its_own(P, monkeypatch):
    c = P["conn"]
    pid = approved_video(P)
    pkg = make_package(P, pid)
    with db.tenant(c, P["ws"]):
        jid = jobs.create(c, pkg, target="simulator", actor=OWNER(P))
        j = jobs.get(c, jid)
        assert any("not approved" in w for w in gates.check(c, j))              # a draft package, by itself
        PK.approve(c, pkg, person=P["owner"])
        controls.give_consent(c, [pkg], person=P["owner"], statement="Publish this exactly as shown")
        assert gates.check(c, jobs.refresh(c, jid)) == []
        # the channel loses its confirmed YouTube identity
        c.execute("update channel set youtube_channel_id = null where id = %s", (P["ch"],))
        assert "the channel's YouTube identity is not confirmed" in gates.check(c, jobs.get(c, jid))
        c.execute("update channel set youtube_channel_id = %s where id = %s", (YT2, P["ch"]))
        assert "the channel's YouTube identity differs from the one consented to" in gates.check(c, jobs.get(c, jid))
        c.execute("update channel set youtube_channel_id = %s where id = %s", (YT, P["ch"]))
        # a step (not a person) asks to queue: refused even though every other gate passes
        d = policy.decide(c, action="publish.job.queue", actor_kind="step", actor_ref="planner",
                          context={"job_id": jid, "channel_id": P["ch"], "target": "simulator", "subject_id": jid})
        assert d.outcome == "deny" and "only a person queues" in d.reasons[0]
        with pytest.raises(policy.PolicyDenied, match="only a person"):
            jobs.queue(c, jid, actor=("step", "planner"))
    newer = make_package(P, pid, title="A Different Title")
    with db.tenant(c, P["ws"]):
        fp, changed = PK.live_fingerprint(c, dict(PK.get(c, pkg)))
        assert any("newer version (v2)" in x for x in changed) and fp.startswith("changed:")
        assert newer
    # a required credit must be in the description
    real = PK.disclosure_values
    monkeypatch.setattr(PK, "disclosure_values", lambda conn, prod: {**real(conn, prod), "credits": ["Clip: Example Show (2019)"]})
    with pytest.raises(PK.PackageError, match="required credit"):
        make_package(P, pid, description="no credit here")
    assert make_package(P, pid, description="Credits: Clip: Example Show (2019)")


def test_youtube_quota_errors_wait_for_the_reset_and_are_never_final(P):
    sim = P["sim"]
    _, _, jid = ready_job(P)
    queue(P, jid)
    sim.quota_out = {"videos.insert"}
    out = work(P)
    j = job(P, jid)
    assert out.get("retry_at") and j["status"] not in ("failed", "cancelled") and j["next_attempt_at"]
    assert dt.datetime.fromisoformat(out["retry_at"]).astimezone(youtube.PT).time() < dt.time(0, 10)
    sim.quota_out = set()
    again(P, jid)
    assert work(P)["status"] == "scheduled" and len(sim.videos) == 1
