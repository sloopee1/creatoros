"""Design QA harness (not part of the product): a throwaway database with a demo workspace filled by running the real
CreatorOS flows on the test fixtures, served by the real app on localhost, signed in through the test identity
provider. Every record is real system output; the only invented figures are the channel view counts, which are
inserted with is_sample = true so every page labels them as sample data.

    python design/devserver.py            # serves http://127.0.0.1:8765, writes design/.session (cookie) and .dsn
"""
from __future__ import annotations

import datetime as dt
import os
import pathlib
import random
import subprocess
import sys
import threading
import time
import uuid

import httpx
import psycopg
import uvicorn

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from creatoros import api, auth, db, identity, storage  # noqa: E402
from creatoros.db.migrate import migrate  # noqa: E402
from creatoros.production import engine, local, pipeline  # noqa: E402
from tests.test_signin import CLIENT, ISSUER, SECRET, FakeIdP  # noqa: E402

ADMIN = "postgresql://postgres@127.0.0.1:5433/postgres"
OUT = ROOT / "design"
PORT = int(os.environ.get("PORT", 8765))


def seed(dsn, tmp):
    from tests import test_review as TR
    from tests import test_variants as TV
    conn = db.connect(dsn)
    run = uuid.uuid4().hex[:6]
    email = f"hamdan-{run}@example.test"
    ws, owner = identity.create_workspace(conn, name="Demo workspace", owner_email=email, owner_name="Hamdan Elomar", is_sample=True)
    with db.tenant(conn, ws):
        ch = identity.create_channel(conn, name="Documentary (demo)", actor_ref=str(owner), is_sample=True)
        ch2 = identity.create_channel(conn, name="Commentary (demo)", actor_ref=str(owner), is_sample=True)
    films = {"film": str(tmp / "keeper.mp4")}
    subprocess.run([sys.executable, str(TR.FIX / "make_source_film.py"), films["film"]], check=True, capture_output=True)
    store = storage.LocalStore(tmp / "files", b"s" * 32)
    with db.tenant(conn, ws):
        for n in ("clip_commentary", "narrated_documentary", "still_image_story", "generated_hybrid", "coded_explainer"):
            try:
                engine.save_pipeline(conn, pipeline.load_builtin(n), actor=("person", str(owner)))
            except Exception as x:  # noqa: BLE001
                print("pipeline", n, x)
        film = engine.register_asset(conn, store, ws, films["film"], kind="video", title="The Keeper", source="own_work",
                                     rights_basis="own_work", verified_by="owner", verified_note="made by our script")
        editor = conn.execute("insert into user_account (workspace_id, email, display_name, author_kind, author_ref) values"
                              " (app_workspace(), %s, 'Ash (editor)', 'step', 't') returning id", (f"ash-{run}@example.test",)).fetchone()["id"]
        conn.execute("insert into membership (workspace_id, user_id, role, author_kind, author_ref) values (app_workspace(), %s, 'editor',"
                     " 'step', 't')", (editor,))
        auth.grant_channel(conn, by_user=owner, user_id=editor, channel_id=ch)
    wid = local.local_worker(conn, ws)
    E = {"ws": ws, "owner": str(owner), "editor": str(editor), "ch": ch, "ch2": ch2, "store": store, "film": film, "wid": wid,
         "conn": conn, "tmp": tmp, "films": films, "email": email}
    print("seeding: approved parent")
    parent = TV.approved_parent(E, voice=True)
    print("seeding: supervised derivative run")
    TV.supervised(E)
    dv = TV.planned_derivative(E, parent)
    cid = TV.consent_for(E, [dv])
    rid = TV.run_for(E, [dv], consent=cid)
    TV.advance(E, rid)
    print("seeding: run with an intervention")
    bad = TV.planned_derivative(E, parent, beats=("b07",), title="Installed the next year", keep=True)
    cid2 = TV.consent_for(E, [bad])
    rid2 = TV.run_for(E, [bad], consent=cid2)
    TV.advance(E, rid2)
    print("seeding: Spanish localisation")
    TV.spanish_variant(E, parent)
    print("seeding: clip video in review")
    clip = TR.render(E, script=TR.CLIP, kind="clip", title="Who Trimmed the Keeper's Lamp")
    with db.tenant(conn, ws):
        TR.package(E, clip, title="The Keeper Trimmed the Lamp Tonight", colour=(40, 120, 200))
        TR.review_all(E, clip)
    print("seeding: a production left running")
    with db.tenant(conn, ws):
        engine.start(conn, store, ws, pipeline="narrated_documentary", title="How Lighthouse Lenses Were Ground", script=TR.DOC,
                     research=TR.research(), params=TR.SMALL, channel_id=ch, actor=("person", str(owner)))
    print("seeding: ideas, comparisons, calendar")
    from creatoros.planning import ideas as I
    from creatoros.planning import compare as P4
    with db.tenant(conn, ws):
        ids = []
        for t in ("Why Lighthouses Stopped Using Fire", "The Keeper Who Never Left", "How Fresnel Saved Ships", "The Last Manned Light",
                  "Inside a Lighthouse Lens"):
            i = I.create(conn, actor=("person", str(owner)), working_title=t, channel_id=ch, format="explainer",
                         description="A short documentary on lighthouse history.")
            ids.append(i)
        for a, b, w in ((0, 1, "a"), (2, 1, "a"), (0, 2, "b"), (3, 4, "a"), (2, 4, "a")):
            try:
                P4.record(conn, ids[a], ids[b], w, "seed comparison by the owner", person=str(owner))
            except Exception as x:  # noqa: BLE001
                print("compare", x)
                break
    print("seeding: opportunity, experiment, lesson")
    from creatoros.opportunity import intel, trials
    with db.tenant(conn, ws):
        oid = intel.create(conn, actor=("person", str(owner)), kind="niche", name="Lighthouse history explainers",
                           description="Short explainers on how lighthouses work", target_audience="curious adults",
                           direction="engineering history, coded visuals", assumptions=["people search for how lighthouses work"],
                           risks=["narrow topic"], pipelines=["narrated_documentary"], next_validation="one test video over two weeks",
                           channel_id=ch)
        intel.add_evidence(conn, oid, actor=("person", str(owner)), type="public_info", component="audience_needs",
                           statement="Forum threads keep asking how Fresnel lenses focus light", source="r/AskEngineers search",
                           source_ref="https://example.test/thread", observed_at=dt.datetime.now(dt.timezone.utc), verification="verified")
        intel.add_evidence(conn, oid, actor=("person", str(owner)), type="human_judgement", component="competition",
                           statement="Few channels cover lighthouse engineering in depth", source="the owner's judgement",
                           observed_at=dt.datetime.now(dt.timezone.utc), confidence="low")
        tid = trials.create(conn, actor=("person", str(owner)), name="Lighthouse test video", hypothesis="A lighthouse explainer finds an audience",
                            reason="cheap check before a series", changing="topic: lighthouses", held_constant=["format", "length"],
                            success={"metric": "views", "op": ">=", "value": 1000, "aggregate": "sum", "basis": "our median video"},
                            failure={"metric": "views", "op": "<", "value": 300, "aggregate": "sum", "basis": "bottom quarter"},
                            min_observations=2, observation_days=2, start_condition="video goes out", end_condition="two final days",
                            predicted_outcome="success", prediction_basis="earlier videos did well", opportunity_id=oid, channel_id=ch)
        trials.submit(conn, tid, actor=("person", str(owner)))
    print("seeding: sample analytics (labelled sample)")
    with db.tenant(conn, ws):
        today = dt.date.today()
        rnd = random.Random(7)
        for chan, base in ((ch, 900), (ch2, 300)):
            for k in range(3, 29):
                d = today - dt.timedelta(days=k)
                conn.execute("insert into metric_value (workspace_id, channel_id, yt_video_id, grain, period_start, period_end, metric, value,"
                             " provisional, source, author_kind, author_ref, is_sample) values (app_workspace(), %s, '', 'day', %s, %s,"
                             " 'views', %s, false, 'sample', 'step', 'design-seed', true)",
                             (chan, d, d, base + rnd.randint(-200, 400) + (28 - k) * 12))
    conn.close()
    return ws, email


def main():
    tmp = OUT / ".tmp"
    tmp.mkdir(exist_ok=True)
    if os.environ.get("REUSE") and (OUT / ".dsn").exists():          # restart on the same seeded data (code changes)
        dsn, email = (OUT / ".dsn").read_text().strip(), (OUT / ".email").read_text().strip()
        name = dsn.rsplit("/", 1)[1]
        migrate(dsn)
    else:
        name = f"design_{uuid.uuid4().hex[:8]}"
        with psycopg.connect(ADMIN, autocommit=True) as a:
            a.execute(f'create database "{name}"')
        dsn = f"postgresql://postgres@127.0.0.1:5433/{name}"
        migrate(dsn)
        ws, email = seed(dsn, tmp)
        (OUT / ".email").write_text(email)
    idp = FakeIdP()
    idp.email = email
    subf = OUT / ".sub"                       # the identity links once; a restart must sign in as the same subject
    if os.environ.get("REUSE") and subf.exists():
        idp.sub = subf.read_text().strip()
    subf.write_text(idp.sub)
    prov = auth.Provider(ISSUER, CLIENT, "x", f"http://127.0.0.1:{PORT}/auth/callback",
                         http=httpx.Client(transport=httpx.MockTransport(idp.handler)))
    store = storage.LocalStore(tmp / "files", b"s" * 32)
    app = api.create_app(dsn, store=store, provider=prov, session_secret=SECRET, cookie_secure=False)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="warning"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    while not server.started:
        time.sleep(0.1)
    with httpx.Client(base_url=f"http://127.0.0.1:{PORT}", follow_redirects=False) as c:
        r = c.get("/auth/login")
        code, state = idp.approve(r.headers["location"])
        r = c.get("/auth/callback", params={"code": code, "state": state})
        cookie = r.cookies.get("cos_session") or c.cookies.get("cos_session")
    (OUT / ".session").write_text(cookie)
    (OUT / ".dsn").write_text(dsn)
    print(f"READY http://127.0.0.1:{PORT} db={name}", flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
