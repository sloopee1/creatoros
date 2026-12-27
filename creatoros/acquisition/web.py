"""The Footage sourcing page: what each run is doing, why each picture was chosen, and how the sources are holding up."""
from __future__ import annotations

import datetime as dt
import uuid

from fastapi import Depends, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from .. import auth, clock
from . import health, runs, sources

WORDS = {"not_started": "Not started", "searching": "Searching", "candidate_found": "Candidate found", "rights_verification": "Checking rights",
         "approved": "Approved", "acquiring": "Getting it", "acquired": "Acquired", "validating": "Checking the file", "ready": "Ready", "rejected": "Rejected, looking again",
         "unavailable": "No footage; making a visual", "alternative_generated": "Original visual", "blocked": "Blocked"}
TONES = {"ready": "ok", "alternative_generated": "info", "blocked": "bad", "rejected": "warn", "unavailable": "warn"}
METHOD = {"kinetic_text": "the line's words in motion", "text_on_screen": "key phrase on screen", "chart": "chart from the script's figures",
          "timeline_graphic": "dates on a timeline", "generated_image": "original drawing", "skip": "left out (optional)"}
PROBLEM = {"bot_verification": "asked to prove it is not a bot", "private_video": "private", "http_403": "refused the file (403)", "deleted_video": "deleted",
           "unavailable": "unavailable", "age_restricted": "age-restricted", "rate_limited": "too many requests", "network": "connection failed",
           "po_token_missing": "missing a player token", "unknown": "unknown", "region_restricted": "not shown in this country", "corrupt_download": "damaged file"}


class StartReq(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    script: str = Field(min_length=3, max_length=60000)
    channel_id: uuid.UUID | None = None
    params: dict = {}
    assets: dict[str, uuid.UUID] = {}


def _vis(conn, me, ch):
    return ch is None or auth.may_reach_channel(conn, str(me["user_id"]), ch)


def _pct(U, label, v, sub, ic):
    return U.stat(label, f"{v}%" if v is not None else None, sub=sub, ic=ic, unavailable=None if v is not None else "Nothing measured yet")


def page_body(conn, me) -> str:
    from ..ui import components as U
    fig, src, dl = health.figures(conn), health.source_rows(conn), health.downloader(conn)
    rows = [r for r in conn.execute("select r.*, c.name as channel from acquisition_run r left join channel c on c.id = r.channel_id order by r.created_at desc limit 60")
            if _vis(conn, me, r["channel_id"])]
    chans = [(str(c["id"]), c["name"]) for c in conn.execute("select id, name from channel order by name") if _vis(conn, me, c["id"])]
    new = U.button("Make a video from a script", ic="plus", kind="primary", act="/api/v1/sourcing/runs", done="Started. It looks after itself from here.", form={
        "title": "Make a video from a script", "body": "CreatorOS finds permitted footage for every line, makes original visuals where there is none, and renders"
        " it for your review. Nothing is published. Voice: the free placeholder.",
        "fields": [{"name": "title", "label": "Title", "min": 1},
                   {"name": "script", "label": "Script, one beat a line. Example: N[find=\"city street night\"]: The street was empty.", "type": "textarea"}]
        + ([{"name": "channel_id", "label": "Channel", "type": "select", "options": [[i, n] for i, n in chans]}] if chans else [])})

    def progress(r):
        q = conn.execute("select distinct on (beat_id) status from footage_requirement where run_id = %s order by beat_id, round desc", (r["id"],)).fetchall()
        n = sum(1 for x in q if x["status"] in runs.TERMINAL)
        return f"{n} of {len(q)}" if q else "none needed"
    tone = {"done": "ok", "blocked": "bad"}
    word = {"sourcing": "Finding pictures", "producing": "Rendering", "done": "Finished", "blocked": "Stopped"}
    table = U.table(["Video", "Channel", "State", "Pictures settled", "Replaced after a failure", "Started"],
                    [[U.link(f"/sourcing/{r['id']}", r["title"]), r["channel"] or "None", U.badge(word[r["status"]], tone.get(r["status"], "info")), progress(r),
                      U.num(r["recoveries"]), U.time_rel(r["created_at"])] for r in rows], numeric=(4,),
                    empty_state=U.empty("Nothing sourced yet", "Start from a script, or let it pick up a production that failed over its footage.", ic="search"))
    s_rows = [[U.raw(f"<b>{U.e(s['label'])}</b>"), "Video and stills" if len(s["media"]) > 1 else "Stills", U.badge("Usable", "ok") if s["state"] == "usable" else U.badge("Paused", "warn"),
               U.num(s["requests"]), U.num(s["ok"]), s["reason"] or "Openly licensed files, free, no account"] for s in src]
    s_rows += [[U.raw(f"<b>{U.e(n)}</b>"), "", U.badge("Not used"), "", "", why] for n, why in sources.NOT_AVAILABLE]
    if dl is None:
        d = U.empty("No report yet", "The clip fetcher writes a status file once it is installed. CreatorOS does not depend on it.", ic="folder-open", compact=True)
    else:
        t = dl["tool"]
        fails = ", ".join(f"{PROBLEM.get(k, k.replace('_', ' '))}: {v}" for k, v in sorted((dl.get("failures") or {}).items(), key=lambda x: -x[1])) or "none"
        d = U.kv([("State", U.badge("Paused", "warn") if dl.get("paused") else U.badge("Running", "ok")), ("Why", dl.get("pause_reason") or "Nothing wrong"),
                  ("Paused until", clock.at(dt.datetime.fromisoformat(dl["paused_until"].replace("Z", "+00:00"))) if dl.get("paused_until") else "Not paused"),
                  ("yt-dlp in use", f"{t.get('version') or 'not found'} (newest {t.get('latest') or 'not checked'})"), ("Installed at", t.get("exe") or "not found"),
                  ("Last update check", str(t.get("last_maintenance") or "not run").replace("_", " ")), ("Failures so far", fails), ("Waiting in its queue", str(dl.get("queue", 0))),
                  ("Reported", U.time_rel(dl["reported_at"]))])
    return (U.header("Footage finder", lede="Finds a picture for every line of a script, checks it may be used, and replaces only what fails. It never asks YouTube.", actions=new)
            + U.grid(_pct(U, "Lines given real footage", fig["footage_found_pct"], f"{fig['settled']} lines settled in {fig['days']} days", "search"),
                     U.stat("Files refused over rights", str(fig["rights_refused"]), sub=f"of {fig['outside']} outside files looked at", ic="shield-check"),
                     U.stat("Requests that failed", str(sum(fig["requests_failed"].values())), sub=f"of {fig['requests']} made", ic="triangle-alert"),
                     U.stat("Failed videos rescued", f"{fig['recovered']} of {fig['recoveries']}", sub=f"{fig['segments_kept']} segments kept, {fig['segments_made']} remade", ic="history"), cols=4)
            + U.section("Runs", U.card(table, flush=True))
            + U.section("Sources", U.card(U.table(["Source", "Gives", "State", "Requests, 30 days", "Answered", "Note"], s_rows, numeric=(3, 4)), flush=True))
            + U.section("Clip fetcher on this PC", U.card(d), sub="A separate program. CreatorOS reads its status and nothing else."))


def run_body(conn, r) -> str:
    from ..ui import components as U
    rep = runs.report(conn, r["id"])
    out = []
    for q in runs._latest(conn, r["id"]):
        s = q["spec"]
        if q["status"] == "ready":
            a = conn.execute("select * from asset where id = %s", (q["asset_id"],)).fetchone()
            got = U.raw(f"<b>{U.e(a['title'])}</b><br><span class='muted'>{U.e(a['licence'] or a['rights_basis'].replace('_', ' '))}</span>")
        elif q["alternative"]:
            got = U.raw(f"<b>{U.e(METHOD.get(q['alternative']['treatment'], q['alternative']['treatment']))}</b><br><span class='muted'>{U.e(q['alternative']['why'])}</span>")
        else:
            got = q["reason"] or "Working on it"
        cmp_ = conn.execute("select decided_by, count(*) as n from candidate_comparison where requirement_id = %s group by 1 order by 2 desc", (q["id"],)).fetchall()
        c = conn.execute("select count(*) as n, count(*) filter (where eligible) as ok from footage_candidate where requirement_id = %s", (q["id"],)).fetchone()
        why = (f"{c['ok']} of {c['n']} files fitted" + ("; settled by: " + ", ".join(x["decided_by"] for x in cmp_) if cmp_ else "")) if c["n"] else "No search: " + s["subject_from"] if not s["subject"] else "Nothing found"
        out.append([q["beat_id"], s["text"], " ".join(s["subject"]) or "nothing picturable", U.badge(WORDS[q["status"]], TONES.get(q["status"], "info")), got, why, U.num(q["round"])])
    head = U.header(r["title"], lede=r["reason"] or {"sourcing": "Finding a picture for each line.", "producing": "Rendering now."}.get(r["status"], ""),
                    actions=U.button("Open the video", href=f"/review/{r['production_id']}", kind="primary") if r["production_id"] and r["status"] == "done" else "")
    notes = "".join(U.callout("Worth knowing", n, tone="warn") for n in rep["notes"])
    credits = U.section("Credits to put in the description", U.card(U.raw("<br>".join(U.e(c) for c in rep["credits"])))) if rep["credits"] else ""
    return head + notes + U.section("Each line", U.card(U.table(["Beat", "Line", "Looked for", "State", "Picture", "Why this one", "Round"], out, numeric=(6,)), flush=True)) + credits


def mount(app, *, person, same_site_post):
    from ..ui.web import render

    @app.get("/sourcing", response_class=HTMLResponse)
    def sourcing(p=Depends(person, scope="function")):
        conn, me = p
        return render(conn, str(me["user_id"]), title="Footage finder", body=page_body(conn, me), active="sourcing")

    @app.get("/sourcing/{rid}", response_class=HTMLResponse)
    def sourcing_run(rid: uuid.UUID, p=Depends(person, scope="function")):
        conn, me = p
        r = conn.execute("select * from acquisition_run where id = %s", (rid,)).fetchone()
        if r is None or not _vis(conn, me, r["channel_id"]):
            raise HTTPException(404, "no such run")
        return render(conn, str(me["user_id"]), title=r["title"], body=run_body(conn, r), active="sourcing", crumbs=[(r["title"], None)])

    @app.post("/api/v1/sourcing/runs", dependencies=[Depends(same_site_post)])
    def start_run(body: StartReq, p=Depends(person, scope="function")):
        conn, me = p
        from ..identity import ROLE_RANK
        if ROLE_RANK.get(me["role"], 0) < ROLE_RANK["editor"] or not _vis(conn, me, body.channel_id):
            raise HTTPException(403, "needs the editor role on that channel")
        try:
            rid = runs.start(conn, title=body.title, script=body.script, person=me["user_id"], channel_id=body.channel_id, params=body.params,
                             assets={k: str(v) for k, v in body.assets.items()})
        except runs.AcquisitionError as e:
            raise HTTPException(422, str(e)) from None
        return {"run": str(rid), "url": f"/sourcing/{rid}"}

    @app.get("/api/v1/sourcing/runs/{rid}")
    def get_run(rid: uuid.UUID, p=Depends(person, scope="function")):
        conn, me = p
        r = conn.execute("select * from acquisition_run where id = %s", (rid,)).fetchone()
        if r is None or not _vis(conn, me, r["channel_id"]):
            raise HTTPException(404, "no such run")
        return {"status": r["status"], "reason": r["reason"], "production": str(r["production_id"] or ""), "report": runs.report(conn, rid),
                "beats": {q["beat_id"]: q["status"] for q in runs._latest(conn, rid)}}
