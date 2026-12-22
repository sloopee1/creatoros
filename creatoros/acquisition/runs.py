"""Sourcing runs: from a script to a finished, checked production without anyone pasting a link.

`tick()` moves every open run forward by small committed steps, so stopping the process at any point loses nothing and
repeats nothing. One ticker works per workspace at a time. All decisions are rules; each is recorded in the requirement's
history and the audit log. Nothing here can publish, spend, or ask a source that is not in `sources.SOURCES`.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import subprocess
import tempfile
import uuid

from psycopg.types.json import Jsonb

from .. import audit, db, finance, notifications, policy, storage
from ..production import engine, pipeline as pl
from ..production.registry import TREATMENTS, digest, load_all
from ..production.steps_common import parse_script
from . import choose, need, rights, sources, visuals

ACTOR = ("step", "acquisition")
PIPELINE = "resilient_commentary"
MAX_RECOVERIES = 5
MAX_TRIES = 3
TERMINAL = ("ready", "alternative_generated", "blocked")
REPLACEABLE = {"footage": "from", "still_image": "image", "stock_image": "image", "bite": "from"}
VISUAL_NODES = ("index", "select", "timeline", "visuals", "render", "cuts")


class AcquisitionError(ValueError):
    pass


def _log(conn, action, subject, detail):
    audit.append(conn, actor_kind=ACTOR[0], actor_ref=ACTOR[1], action=action, subject=str(subject), detail=detail)


def _now(conn):
    return conn.execute("select clock_timestamp() as t").fetchone()["t"]


# -- opening runs ----------------------------------------------------------------------------------------------------------

def _open(conn, *, kind, title, script, pipeline, params, assets, channel_id, person, key, production_id=None, plan_id=None, actor):
    row = conn.execute(
        "insert into acquisition_run (workspace_id, run_key, kind, title, channel_id, pipeline, params, script, assets, production_id,"
        " plan_id, authorised_by, author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
        " on conflict (workspace_id, run_key) do nothing returning *",
        (key, kind, title, channel_id, pipeline, Jsonb(params), script, Jsonb(assets), production_id, plan_id, str(person), *actor)).fetchone()
    if row is None:
        return conn.execute("select * from acquisition_run where run_key = %s", (key,)).fetchone()
    _log(conn, "sourcing.started", row["id"], {"kind": kind, "title": title, "asked_by": str(person)})
    return row


def start(conn, *, title: str, script: str, person, channel_id=None, pipeline: str = PIPELINE, params: dict | None = None,
          assets: dict | None = None) -> uuid.UUID:
    """A person asks for a video from a script. The same request again returns the same run."""
    load_all()
    if not title.strip():
        raise AcquisitionError("a title is needed")
    policy.enforce(conn, action="production.start", actor_kind="person", actor_ref=str(person), context={"channel_id": channel_id, "pipeline": pipeline})
    if pipeline == PIPELINE:
        engine.save_pipeline(conn, pl.load_builtin(PIPELINE), actor=ACTOR)
    assets = {k: str(v) for k, v in (assets or {}).items()}
    params = params or {}
    body = _body(conn, pipeline)
    try:
        beats = parse_script(script, _default(body))["beats"]
        pl.compile(body, params)
    except ValueError as e:
        raise AcquisitionError(str(e)) from None
    if not any(b["kind"] == "N" for b in beats):
        raise AcquisitionError("the script has no narration lines")
    key = digest("script", title, script, pipeline, params, assets, str(channel_id))
    r = _open(conn, kind="script", title=title, script=script, pipeline=pipeline, params=params, assets=assets, channel_id=channel_id,
              person=person, key=key, actor=("person", str(person)))
    _require(conn, r, beats)
    return r["id"]


def _body(conn, name):
    r = conn.execute("select body from pipeline_definition where name = %s and role = 'pipeline' order by version desc limit 1", (name,)).fetchone()
    if r is None:
        raise AcquisitionError(f"no saved pipeline {name}")
    return r["body"]


def _default(body):
    return next(n.get("config", {}).get("default_narration", "footage") for n in body["nodes"] if n["step"] == "script.parse")


def _params(conn, run):
    return {**_body(conn, run["pipeline"]).get("params", {}), **run["params"]}


def _require(conn, run, beats, only: dict | None = None):
    """Open a requirement for every beat whose picture is not already settled. `only`: beat id -> asset ids to avoid."""
    params, n = _params(conn, run), 0
    for pos, b in enumerate(beats):
        k = REPLACEABLE.get(b["treatment"])
        if only is not None:
            if b["id"] not in only:
                continue
        elif k is None or _settled(conn, run, b, k):
            continue
        spec = need.spec_for(b, pos, len(beats), params)
        rnd = conn.execute("select coalesce(max(round), 0) + 1 as r from footage_requirement where run_id = %s and beat_id = %s", (run["id"], b["id"])).fetchone()["r"]
        if only is None and rnd > 1:
            continue
        old = {x for r in conn.execute("select excluded, asset_id from footage_requirement where run_id = %s and beat_id = %s", (run["id"], b["id"]))
               for x in r["excluded"] + ([str(r["asset_id"])] if r["asset_id"] else [])}
        q = conn.execute("insert into footage_requirement (workspace_id, run_id, beat_id, round, spec, excluded, author_kind, author_ref) values"
                         " (app_workspace(), %s, %s, %s, %s, %s, %s, %s) returning id",
                         (run["id"], b["id"], rnd, Jsonb(spec), Jsonb(sorted(old | set((only or {}).get(b["id"], [])))), *ACTOR)).fetchone()
        _event(conn, q["id"], "", "not_started", {"beat": b["id"], "round": rnd, "subject": spec["subject"], "from": spec["subject_from"]})
        n += 1
    return n


def _settled(conn, run, b, k) -> bool:
    aid = run["assets"].get(b["params"].get(k, ""))
    if not aid:
        return False
    a = conn.execute("select * from asset where id = %s", (aid,)).fetchone()
    if a is None:
        return False
    # a clip held for commentary waits for the owner's documented exception; replacing it is not the system's decision
    return a["rights_basis"] == "commentary_claim" and a["verification"] != "rejected" or not engine.rights_problems(a)


def _event(conn, rid, a, b, detail):
    conn.execute("insert into requirement_event (workspace_id, requirement_id, from_status, to_status, detail, author_kind, author_ref) values"
                 " (app_workspace(), %s, %s, %s, %s, %s, %s)", (rid, a, b, Jsonb(detail), *ACTOR))
    _log(conn, f"footage.{b}", rid, detail)


def _move(conn, q, to, detail=None, **cols):
    sets = "".join(f", {c} = %s" for c in cols)
    vals = [Jsonb(v) if isinstance(v, (dict, list)) else v for v in cols.values()]
    conn.execute(f"update footage_requirement set status = %s{sets} where id = %s", (to, *vals, q["id"]))
    _event(conn, q["id"], q["status"], to, detail or {})
    q.update(status=to, **cols)


# -- sources: request log, pauses, breaker --------------------------------------------------------------------------------------

def source_ready(conn, sid) -> bool:
    s = conn.execute("select * from source_state where source = %s", (sid,)).fetchone()
    return s is None or s["state"] == "open" or (s["until"] is not None and s["until"] <= _now(conn))


def _record(conn, sid, op, target, outcome, detail="", rid=None, retry_after=None):
    conn.execute("insert into source_request (workspace_id, source, operation, target, outcome, detail, requirement_id, author_kind, author_ref)"
                 " values (app_workspace(), %s, %s, %s, %s, %s, %s, %s, %s)", (sid, op, target[:500], outcome, detail[:500], rid, *ACTOR))
    conn.execute("insert into source_state (workspace_id, source, author_kind, author_ref) values (app_workspace(), %s, %s, %s)"
                 " on conflict (workspace_id, source) do nothing", (sid, *ACTOR))
    if outcome == "ok":
        conn.execute("update source_state set state = 'open', refusals = 0, until = null, reason = '', updated_at = clock_timestamp()"
                     " where source = %s and (state <> 'open' or refusals > 0)", (sid,))
    elif outcome in ("rate_limited", "access_refused"):
        n = conn.execute("select refusals from source_state where source = %s", (sid,)).fetchone()["refusals"] + 1
        trip = n >= sources.REFUSALS_TO_TRIP
        wait = sources.PAUSE_AFTER_REFUSAL if trip or outcome == "access_refused" else max(sources.PAUSE_AFTER_LIMIT, dt.timedelta(seconds=retry_after or 0))
        conn.execute("update source_state set state = %s, refusals = %s, until = clock_timestamp() + %s, reason = %s, updated_at = clock_timestamp()"
                     " where source = %s", ("tripped" if trip else "cooldown", n, wait, f"{outcome.replace('_', ' ')} ({detail})"[:300], sid))
        _log(conn, "source.paused", sid, {"outcome": outcome, "refusals": n, "hours": int(wait.total_seconds() // 3600)})
        if trip:
            notifications.emit(conn, kind="system.warning", severity="info", title=f"{sources.SOURCES[sid].label} is refusing requests",
                               body="Paused for a day. Sourcing carries on with the library, other sources and original visuals.",
                               dedupe_key=f"source:{sid}:{_now(conn):%Y-%m-%d}", author=ACTOR)


# -- one requirement -------------------------------------------------------------------------------------------------------------

def _usage(conn, run, aid) -> tuple[int, int]:
    here = conn.execute("select count(*) as n from footage_requirement where run_id = %s and asset_id = %s and status = 'ready'", (run["id"], aid)).fetchone()["n"]
    ch = conn.execute("select count(*) as n from production where asset_ids @> array[%s]::uuid[] and channel_id is not distinct from %s"
                      " and created_at > now() - interval '90 days'", (aid, run["channel_id"])).fetchone()["n"]
    return here, ch


def _library(conn, run, q) -> list[dict]:
    out = []
    kinds = ["video", "image"] if q["spec"]["stills_ok"] else ["video"]
    for a in conn.execute("select * from asset where kind = any(%s) and source not in ('generated', 'simulated_fixture') and verification = 'verified'"
                          " and not placeholder order by created_at", (kinds,)).fetchall():
        if engine.rights_problems(a) or str(a["id"]) in q["excluded"] or (a["source"] != "own_work" and not a["source_ref"]):
            continue
        m = a["meta"] or {}
        here, ch = _usage(conn, run, a["id"])
        out.append({"source": "library", "ref": str(a["id"]), "title": a["title"], "text": f"{a['title']} {m.get('text', '')}", "media": a["kind"],
                    "seconds": float(m.get("duration") or 0), "width": m.get("width") or 0, "height": m.get("height") or 0, "used_here": here, "used_channel": ch,
                    "rights": {"allowed": True, "why": f"approved in the library ({a['rights_basis']})", "strength": 0}})
    return out


def _search(conn, run, q) -> tuple[list[dict], bool]:
    """Library first, then each usable source. Returns the files and whether a search should be tried again later."""
    files, again = _library(conn, run, q), False
    s = q["spec"]
    if not s["subject"] or s["treatment"] == "bite" or any(not choose.problems(s, f) and not f["used_here"] for f in files):
        return files, False                       # nothing to ask for, or the library already serves it: no outside request
    for sid, src in sources.SOURCES.items():
        for media in ([s["media"]] + [m for m in ("video", "image") if m != s["media"] and (m == "video" or s["stills_ok"])]):
            if media not in src.media or not source_ready(conn, sid):
                continue
            try:
                got = src.search(s["subject"] + s["scene"][:2] if media == s["media"] and s["scene"] else s["subject"], media)
            except sources.SourceError as e:
                _record(conn, sid, "search", " ".join(s["subject"]), e.cls, e.detail, q["id"], e.retry_after)
                again |= e.cls in sources.RETRYABLE
                continue
            _record(conn, sid, "search", f"{media}: {' '.join(s['subject'])}", "ok", f"{len(got)} result(s)", q["id"])
            for n, f in enumerate(got):
                old = conn.execute("select asset_id, status from footage_fetch where source = %s and source_ref = %s", (sid, f["ref"])).fetchone()
                here, ch = _usage(conn, run, old["asset_id"]) if old and old["asset_id"] else (0, 0)
                if old and (old["status"] == "failed" or str(old["asset_id"]) in q["excluded"]):
                    continue
                files.append({**f, "source": sid, "rank": n, "used_here": here, "used_channel": ch, "rights": rights.judge(f)})
    return files, again


def _consider(conn, run, q):
    files, again = _search(conn, run, q)
    eligible = []
    for f in files:
        why = choose.problems(q["spec"], f) or ("" if f["rights"]["allowed"] else "rights: " + f["rights"]["why"])
        facts = {k: v for k, v in f.items() if k not in ("rights", "text")} | {"text": f["text"][:1500]}
        r = conn.execute("insert into footage_candidate (workspace_id, requirement_id, source, source_ref, title, facts, rights, eligible, reason,"
                         " author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
                         " on conflict (workspace_id, requirement_id, source, source_ref) do update set reason = excluded.reason returning id, outcome",
                         (q["id"], f["source"], f["ref"], (f["title"] or "untitled")[:300], Jsonb(facts), Jsonb(f["rights"]), not why, why, *ACTOR)).fetchone()
        if not why and r["outcome"] != "failed":
            eligible.append({**f, "cid": r["id"]})
    if eligible:
        best, log = choose.tournament(q["spec"], eligible)
        for w, l, by, ev in log:
            conn.execute("insert into candidate_comparison (workspace_id, requirement_id, winner_id, loser_id, decided_by, evidence, author_kind,"
                         " author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s)", (q["id"], w["cid"], l["cid"], by, Jsonb(ev), *ACTOR))
        conn.execute("update footage_candidate set outcome = 'selected' where id = %s", (best["cid"],))
        _move(conn, q, "candidate_found", {"chosen": best["title"], "source": best["source"], "from": len(eligible), "considered": len(files),
                                           "because": [by for _, _, by, _ in log][-3:] or ["the only file that fits"]}, candidate_id=best["cid"])
        return
    if again and q["tries"] + 1 < MAX_TRIES:
        n = q["tries"] + 1
        conn.execute("update footage_requirement set tries = %s, next_at = clock_timestamp() + %s where id = %s", (n, dt.timedelta(minutes=2 ** n), q["id"]))
        _event(conn, q["id"], q["status"], q["status"], {"waiting": f"a source could not be reached; try {n + 1} of {MAX_TRIES} in {2 ** n} min"})
        return
    why = "no search: " + q["spec"]["subject_from"] if not q["spec"]["subject"] else \
        f"none of {len(files)} file(s) found both fits the line and may be used" if files else "no source has a file for this"
    _move(conn, q, "unavailable", {"why": why}, reason=why)


def _verify(conn, q):
    c = conn.execute("select * from footage_candidate where id = %s", (q["candidate_id"],)).fetchone()
    if q["status"] == "candidate_found":
        _move(conn, q, "rights_verification", {"file": c["source_ref"][:200]})
    if c["source"] == "library":
        a = conn.execute("select * from asset where id = %s", (c["source_ref"],)).fetchone()
        bad = "; ".join(w for _, w in engine.rights_problems(a))
        v = {"allowed": not bad, "why": bad or f"approved in the library ({a['rights_basis']})"}
    else:
        v = rights.judge(c["facts"])             # judged again from the stored facts, not carried over from the search
    if not v["allowed"]:
        _failed(conn, q, "rights: " + v["why"], "rejected")
        return
    _move(conn, q, "approved", {"rights": v["why"], "rule": v.get("rule", "library")})


def _failed(conn, q, why, status="rejected"):
    """This candidate is out; look again without it."""
    conn.execute("update footage_candidate set outcome = 'failed', reason = %s where id = %s", (why[:500], q["candidate_id"]))
    _move(conn, q, status, {"why": why}, reason=why[:500], candidate_id=None)


def _claim(conn, q) -> dict | None:
    """Before any download: reuse the file if anyone fetched it before; otherwise note that it is being fetched."""
    c = conn.execute("select * from footage_candidate where id = %s", (q["candidate_id"],)).fetchone()
    if c["source"] == "library":
        _move(conn, q, "acquired", {"asset": c["source_ref"], "method": "already in the library"}, asset_id=uuid.UUID(c["source_ref"]))
        return None
    f = conn.execute("insert into footage_fetch (workspace_id, source, source_ref, author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s)"
                     " on conflict (workspace_id, source, source_ref) do update set updated_at = clock_timestamp() returning *",
                     (c["source"], c["source_ref"], *ACTOR)).fetchone()
    if f["status"] == "done":
        _move(conn, q, "acquired", {"asset": str(f["asset_id"]), "method": "fetched earlier; not requested again"}, asset_id=f["asset_id"])
        return None
    if f["status"] == "failed":
        _failed(conn, q, f"this file already failed: {f['error_class']}")
        return None
    if not source_ready(conn, c["source"]):
        _failed(conn, q, "its source is paused")
        return None
    conn.execute("update footage_fetch set attempts = attempts + 1 where id = %s", (f["id"],))
    if q["status"] != "acquiring":
        _move(conn, q, "acquiring", {"from": c["facts"]["file_url"][:300]})
    return {"fetch": f, "facts": c["facts"], "source": c["source"], "candidate": c}


def _probe(path, kind) -> dict:
    """Does the file really play, and what is it?"""
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height,codec_name:format=duration", "-of", "json", path],
                       capture_output=True, text=True)
    try:
        j = json.loads(r.stdout or "{}")
        s = j["streams"][0]
        out = {"width": int(s["width"]), "height": int(s["height"]), "codec": s["codec_name"], "duration": round(float(j.get("format", {}).get("duration") or 0), 3)}
    except (KeyError, IndexError, ValueError):
        raise sources.SourceError("corrupt_download", "the file has no readable picture") from None
    d = subprocess.run(["ffmpeg", "-v", "error", "-xerror", "-i", path, "-an", *(["-t", "20"] if kind == "video" else ["-frames:v", "1"]), "-f", "null", "-"],
                       capture_output=True, text=True)
    if d.returncode or (kind == "video" and out["duration"] < 0.5):
        raise sources.SourceError("corrupt_download", ("the file does not decode: " + d.stderr.strip()[-160:]) if d.returncode else "the file has no length")
    return out


def _bring(conn, store, ws, qid):
    """Fetch one approved file. The download happens outside any database transaction."""
    with db.tenant(conn, ws):
        q = _get(conn, qid)
        job = _claim(conn, q)
    if job is None:
        return
    f, sid, kind = job["facts"], job["source"], job["facts"]["media"]
    err = None
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "file" + (os.path.splitext(f["file_url"].split("?")[0])[1][:6] or ".bin"))
        try:
            n = sources.download(f["file_url"], path, kind)
            info = _probe(path, kind)
        except sources.SourceError as e:
            err = e
        with db.tenant(conn, ws):
            q = _get(conn, qid)
            if q["status"] != "acquiring":
                return
            if err:
                _record(conn, sid, "fetch", f["file_url"], err.cls, err.detail, qid, err.retry_after)
                again = err.cls in sources.RETRYABLE and job["fetch"]["attempts"] + 1 < MAX_TRIES
                conn.execute("update footage_fetch set status = %s, error_class = %s, error = %s, updated_at = clock_timestamp() where id = %s",
                             ("fetching" if again or err.cls in ("rate_limited", "disk_full") else "failed", err.cls, err.detail[:500], job["fetch"]["id"]))
                if again:
                    wait = dt.timedelta(minutes=2 ** job["fetch"]["attempts"])
                    conn.execute("update footage_requirement set next_at = clock_timestamp() + %s where id = %s", (wait, qid))
                    _event(conn, qid, "acquiring", "acquiring", {"failed": err.cls, "again_in_min": int(wait.total_seconds() // 60)})
                else:
                    _failed(conn, q, f"{err.cls}: {err.detail}"[:400], "unavailable" if err.cls == "deleted" else "rejected")
                return
            _record(conn, sid, "fetch", f["file_url"], "ok", f"{n} bytes", qid)
            v = rights.judge(f)
            aid = engine.register_asset(
                conn, store, ws, path, kind=kind, title=f["title"][:200] or "untitled", source="open_licence", source_ref=f["source_url"], creator=v["owner"][:300],
                rights_basis=v["basis"], licence=f"{v['licence']} {v['licence_url']}", permitted_usage="commercial use and changes allowed",
                attribution=v["attribution"], verified_by=rights.BY_POLICY, verified_note=v["why"] + "; checked by rule from the source's own statement", actor=ACTOR)
            conn.execute("update asset set meta = meta || %s where id = %s", (Jsonb({**info, "text": f["text"][:1500]}), aid))
            conn.execute("insert into asset_rights_record (workspace_id, asset_id, original_source, source_owner, acquisition_method, licence_type, licence_url,"
                         " commercial_use, modification, attribution_required, attribution, geography, evidence, rule, author_kind, author_ref) values"
                         " (app_workspace(), %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                         (aid, f["source_url"], v["owner"], f"{sources.SOURCES[sid].label} public API", v["licence"], v["licence_url"], v["commercial_use"], v["modification"],
                          v["attribution_required"], v["attribution"], v["geography"], Jsonb({k: f.get(k) for k in ("licence_name", "licence_url", "owner", "restrictions", "source_url", "file_url")}),
                          v["rule"], *ACTOR))
            conn.execute("update footage_fetch set status = 'done', asset_id = %s, bytes = %s, error = null, error_class = null, updated_at = clock_timestamp() where id = %s",
                         (aid, n, job["fetch"]["id"]))
            finance.record_cost(conn, provider=sid, item=f"{n} bytes: {f['title']}"[:200], amount_micros=0, currency="USD", basis="measured",
                                author_kind=ACTOR[0], author_ref=ACTOR[1], run_ref=str(qid))
            _move(conn, q, "acquired", {"asset": str(aid), "bytes": n, "licence": v["licence"]}, asset_id=aid)


def _validate(conn, store, ws, q):
    if q["status"] == "acquired":
        _move(conn, q, "validating", {})
    a = conn.execute("select * from asset where id = %s", (q["asset_id"],)).fetchone()
    s, m = q["spec"], a["meta"] or {}
    why = "; ".join(w for _, w in engine.rights_problems(a))
    if not why and not store.exists(ws, a["sha256"]):
        why = "its file is missing from storage"
    if not why and a["kind"] == "video" and float(m.get("duration") or 0) < s["seconds"] + 0.4:
        why = f"the real file is {m.get('duration')} s, too short"
    if why:
        conn.execute("update footage_requirement set excluded = excluded || %s, asset_id = null where id = %s", (Jsonb([str(a["id"])]), q["id"]))
        q["excluded"] = q["excluded"] + [str(a["id"])]
        _failed(conn, q, why)
        return
    conn.execute("update footage_candidate set outcome = 'used' where id = %s", (q["candidate_id"],))
    _move(conn, q, "ready", {"asset": str(a["id"]), "title": a["title"], "basis": a["rights_basis"]})


def _fallback(conn, run, q):
    pick, options = visuals.choose(q["spec"], set(_body(conn, run["pipeline"]).get("treatments", TREATMENTS)))
    if pick:
        _move(conn, q, "alternative_generated", {"treatment": pick["treatment"], "why": pick["why"], "options": [{k: o[k] for k in ("treatment", "fits", "why")} for o in options]},
              alternative=pick)
    elif q["spec"]["optional"]:
        _move(conn, q, "alternative_generated", {"treatment": "skip", "why": "the script marks this clip optional"}, alternative={"treatment": "skip", "params": {}, "why": "optional"})
    else:
        why = "no permitted footage, and " + (options[-1]["why"] if options else "no original visual fits")
        _move(conn, q, "blocked", {"why": why}, reason=why)


def _get(conn, qid):
    return dict(conn.execute("select * from footage_requirement where id = %s", (qid,)).fetchone())


def _step(conn, store, ws, qid):
    """One committed step of one requirement."""
    with db.tenant(conn, ws):
        q = _get(conn, qid)
        run = conn.execute("select * from acquisition_run where id = %s", (q["run_id"],)).fetchone()
        st = q["status"]
        if st in ("not_started", "rejected"):
            _move(conn, q, "searching", {"subject": q["spec"]["subject"]})
        elif st == "searching":
            _consider(conn, run, q)
        elif st in ("candidate_found", "rights_verification"):
            _verify(conn, q)
        elif st in ("acquired", "validating"):
            _validate(conn, store, ws, q)
        elif st == "unavailable":
            if q["candidate_id"] is None and q["reason"].startswith("deleted"):
                _move(conn, q, "searching", {"subject": q["spec"]["subject"]}, reason="")
            else:
                _fallback(conn, run, q)
        if st not in ("approved", "acquiring"):
            return
    _bring(conn, store, ws, qid)


# -- putting results into the script -----------------------------------------------------------------------------------------------

def _val(v):
    if isinstance(v, list):                       # chart data, parsed from label:value pairs
        v = ",".join(f"{a}:{b:g}" for a, b in v)
    v = re.sub(r"[\]\[\"\\]", " ", str(v))
    return f'"{v}"'


def apply(script: str, default: str, done: list[dict], assets: dict) -> tuple[str, dict]:
    """Rewrite only the beats that got a picture. Beat ids are written down first so removing one never renames another."""
    beats = {b["id"]: b for b in parse_script(script, default)["beats"]}
    lines, assets = script.splitlines(), dict(assets)
    for q in done:
        b = beats[q["beat_id"]]
        i = b["line"] - 1
        keep = {k: v for k, v in b["params"].items() if k in ("effect", "motion") and v}
        if q["status"] == "ready":
            key = f"auto_{str(q['asset_id'])[:8]}"
            assets[key] = str(q["asset_id"])
            t = b["treatment"] if b["treatment"] == "bite" else ("footage" if q["kind"] == "video" else "still_image")
            p = {("from" if q["kind"] == "video" else "image"): key}
        else:
            t, p, keep = q["alternative"]["treatment"], q["alternative"]["params"], {k: v for k, v in keep.items() if k == "effect"}
        if keep.get("motion") and keep["motion"] not in TREATMENTS.get(t, TREATMENTS["footage"]).motion:
            keep.pop("motion")
        if t == "skip":
            lines[i] = "# skipped: " + lines[i].strip()
            continue
        for k in ("find", "scene", "optional"):   # remembered, so a later round still knows what was wanted
            if b["params"].get(k) and not (k == "scene" and "scene" in p):
                keep[k] = b["params"][k]
        src = {"src": ",".join(b["sources"])} if b["sources"] else {}
        body = " ".join(f"{k}={_val(v)}" for k, v in {"id": b["id"], **p, **keep, **src}.items())
        lines[i] = f"{b['kind']}[{t} {body}]: {b['text']}"
    for b in beats.values():
        i = b["line"] - 1
        if not lines[i].startswith("#") and " id=" not in lines[i].split("]:", 1)[0] and "[id=" not in lines[i]:
            head, _, rest = lines[i].strip().partition(":") if not re.match(r"^\s*[NBC]\[", lines[i]) else (None, None, None)
            lines[i] = f"{head}[id={b['id']}]:{rest}" if head else lines[i].replace("]:", f" id={b['id']}]:", 1)
    return "\n".join(lines) + "\n", assets


# -- one run ----------------------------------------------------------------------------------------------------------------------

def _latest(conn, run_id):
    return conn.execute("select distinct on (q.beat_id) q.*, a.kind from footage_requirement q left join asset a on a.id = q.asset_id where q.run_id = %s"
                        " order by q.beat_id, q.round desc", (run_id,)).fetchall()


def _close(conn, run, status, reason=""):
    rep = report(conn, run["id"])
    conn.execute("update acquisition_run set status = %s, reason = %s, report = %s, updated_at = clock_timestamp() where id = %s",
                 (status, reason[:1000], Jsonb(rep), run["id"]))
    _log(conn, f"sourcing.{status}", run["id"], {"reason": reason[:400], "production": str(run["production_id"] or "")})
    if status == "blocked":
        notifications.emit(conn, kind="system.warning", severity="action", title=f"Sourcing stopped: {run['title']}"[:200], body=reason[:600],
                           channel_id=run["channel_id"], dedupe_key=f"sourcing:{run['id']}", author=ACTOR)


def _hand_over(conn, store, ws, run):
    """Every beat is settled: write the plan or start (or revise) the production."""
    rows = _latest(conn, run["id"])
    bad = [r for r in rows if r["status"] == "blocked"]
    if bad:
        _close(conn, run, "blocked", "; ".join(f"{r['beat_id']}: {r['reason']}" for r in bad))
        return
    script, assets = apply(run["script"], _default(_body(conn, run["pipeline"])), rows, run["assets"])
    beats = parse_script(script, _default(_body(conn, run["pipeline"])))["beats"]
    used = {b["params"].get(REPLACEABLE[b["treatment"]]) for b in beats if b["treatment"] in REPLACEABLE}
    used |= {next(iter(assets), None)} if any(b["treatment"] in ("footage", "bite") and not b["params"].get("from") for b in beats) else set()
    assets = {k: v for k, v in assets.items() if k in used}
    if run["kind"] == "plan":
        from ..planning import treatments as T
        pid = T.build(conn, conn.execute("select idea_id from treatment_plan where id = %s", (run["plan_id"],)).fetchone()["idea_id"], script,
                      run["pipeline"], assets=assets, actor=ACTOR)
        conn.execute("update acquisition_run set script = %s, assets = %s, plan_id = %s where id = %s", (script, Jsonb(assets), pid, run["id"]))
        run.update(script=script, assets=assets, plan_id=pid)
        _close(conn, run, "done", "the plan has its pictures and waits for approval")
        return
    try:
        pid = engine.start(conn, store, ws, pipeline=run["pipeline"], title=run["title"], script=script, assets={k: uuid.UUID(v) for k, v in assets.items()},
                           params=run["params"], channel_id=run["channel_id"], parent_id=run["production_id"], actor=ACTOR,
                           policy_context={"acquisition_run_id": run["id"]})
    except policy.PolicyDenied as e:
        _close(conn, run, "blocked", "not allowed: " + "; ".join(e.decision.reasons))
        return
    except ValueError as e:
        _close(conn, run, "blocked", str(e))
        return
    conn.execute("update acquisition_run set status = 'producing', script = %s, assets = %s, production_id = %s, updated_at = clock_timestamp() where id = %s",
                 (script, Jsonb(assets), pid, run["id"]))
    _log(conn, "sourcing.producing", run["id"], {"production": str(pid), "revision_of": str(run["production_id"] or "")})


def diagnose(conn, store, ws, prod) -> dict | None:
    """Which beats' pictures made a production fail? {beat id: [asset ids to avoid]}, or None when it was something else."""
    inputs = {r["slot"]: r["sha256"] for r in conn.execute("select slot, sha256 from artefact where production_id = %s and node_id = 'input'", (prod["id"],))}
    man = json.loads(engine._read(store, ws, inputs["manifest"]))["assets"] if "manifest" in inputs else []
    script = engine._read(store, ws, inputs["script"]).decode()
    body = conn.execute("select body from pipeline_definition where id = %s", (prod["pipeline_id"],)).fetchone()["body"]
    beats = parse_script(script, _default(body))["beats"]
    by_key, first = {a["key"]: a["asset_id"] for a in man}, next((a["key"] for a in man if a["kind"] == "video"), None)

    def key_of(b):
        k = REPLACEABLE.get(b["treatment"])
        return (b["params"].get(k) or (first if k == "from" else None)) if k else None

    def beats_using(keys):
        return {b["id"]: [by_key[key_of(b)]] for b in beats if key_of(b) in keys and key_of(b) in by_key}
    if prod["status"] == "done":
        r = conn.execute("select evidence from check_result where production_id = %s and check_id = 'rights_records' and result = 'fail'", (prod["id"],)).fetchone()
        bad = {p["asset"] for p in (r["evidence"].get("problems") if r else []) or [] if p["basis"] != "commentary_claim" or "rejected" in p["why"]}
        return beats_using({k for k, a in by_key.items() if a in bad}) or None
    node, _, why = (prod["status_reason"] or "").partition(": ")
    node, _, item = node.partition("/")
    if node not in VISUAL_NODES:
        return None
    if node == "index":
        return beats_using({item}) or None
    m = re.search(r"beat (\w+)", why)
    ids = {m.group(1)} if m else set()
    if node == "visuals":
        ids = {item}
    if node == "render":
        p = conn.execute("select sha256 from artefact where production_id = %s and type = 'render_plan' order by created_at desc limit 1", (prod["id"],)).fetchone()
        ids = {s["beat"] for s in json.loads(engine._read(store, ws, p["sha256"]))["segments"] if s["id"] == item} if p else set()
    return {b["id"]: [by_key[key_of(b)]] if key_of(b) in by_key else [] for b in beats if b["id"] in ids} or None


def _watch(conn, store, ws, run):
    prod = conn.execute("select * from production where id = %s", (run["production_id"],)).fetchone()
    if prod["status"] in ("running", "held"):
        return
    if prod["status"] == "done" and prod["readiness"] != "blocked":
        _close(conn, run, "done", "Rendered and ready for your review." if prod["readiness"] == "production_ready" else
               "Rendered, not ready to approve: " + "; ".join(prod["readiness_reasons"] or [])[:400])
        return
    broken = diagnose(conn, store, ws, prod)
    why = prod["status_reason"] or "; ".join(prod["readiness_reasons"] or []) or "failed"
    if not broken:
        _close(conn, run, "blocked", "not a footage problem: " + why)
        return
    if run["recoveries"] >= MAX_RECOVERIES:
        _close(conn, run, "blocked", f"stopped after {MAX_RECOVERIES} replacements: {why}")
        return
    beats = parse_script(run["script"], _default(_body(conn, run["pipeline"])))["beats"]
    _require(conn, run, beats, only=broken)
    conn.execute("update acquisition_run set status = 'sourcing', recoveries = recoveries + 1, updated_at = clock_timestamp() where id = %s", (run["id"],))
    _log(conn, "sourcing.recovering", run["id"], {"production": str(prod["id"]), "beats": sorted(broken), "because": why[:400]})


def discover(conn, store, ws) -> int:
    """Pick up work nobody handed over: recent productions that failed over their footage, and draft plans missing pictures."""
    n = 0
    for p in conn.execute("select p.*, d.name from production p join pipeline_definition d on d.id = p.pipeline_id where p.author_kind = 'person'"
                          " and p.finished_at > now() - interval '1 day' and (p.status in ('failed', 'blocked') or p.readiness = 'blocked')"
                          " and not exists (select 1 from production c where c.parent_id = p.id)"
                          " and not exists (select 1 from acquisition_run r where r.production_id = p.id)").fetchall():
        if not _is_member(conn, p["author_ref"]):
            continue
        broken = diagnose(conn, store, ws, p)
        if not broken:
            continue
        inp = {r["slot"]: r["sha256"] for r in conn.execute("select slot, sha256 from artefact where production_id = %s and node_id = 'input'", (p["id"],))}
        if set(inp) - {"script", "manifest"}:
            continue                                # needs inputs only a person supplied (research, scenes)
        man = json.loads(engine._read(store, ws, inp["manifest"]))["assets"]
        r = _open(conn, kind="recovery", title=p["title"], script=engine._read(store, ws, inp["script"]).decode(), pipeline=p["name"], params=p["params"],
                  assets={a["key"]: a["asset_id"] for a in man}, channel_id=p["channel_id"], person=p["author_ref"], key=digest("recovery", str(p["id"])),
                  production_id=p["id"], actor=ACTOR)
        _require(conn, r, parse_script(r["script"], _default(_body(conn, r["pipeline"])))["beats"], only=broken)
        conn.execute("update acquisition_run set recoveries = 1 where id = %s", (r["id"],))
        n += 1
    for t in conn.execute("select t.*, i.working_title, i.channel_id from treatment_plan t join idea i on i.id = t.idea_id where t.status = 'draft'"
                          " and t.author_kind = 'person' and t.created_at > now() - interval '7 days' and exists (select 1 from treatment_plan_beat b where"
                          " b.plan_id = t.id and b.problems::text like '%needs a registered asset%')").fetchall():
        key = digest("plan", str(t["id"]))
        if conn.execute("select 1 from acquisition_run where run_key = %s", (key,)).fetchone() or not _is_member(conn, t["author_ref"]):
            continue
        r = _open(conn, kind="plan", title=t["working_title"], script=t["script"], pipeline=t["pipeline"], params={}, assets=t["assets"], channel_id=t["channel_id"],
                  person=t["author_ref"], key=key, plan_id=t["id"], actor=ACTOR)
        _require(conn, r, parse_script(r["script"], _default(_body(conn, r["pipeline"])))["beats"])
        n += 1
    return n


def _is_member(conn, ref):
    return policy._role_of(conn, ref) is not None


def tick(conn, store, ws, *, max_steps: int = 40) -> int:
    """Move every open run of one workspace. Returns how many steps were taken. Safe to interrupt and to run twice."""
    load_all()
    if not conn.execute("select pg_try_advisory_lock(hashtextextended(%s, 7003)) as ok", (str(ws),)).fetchone()["ok"]:
        return 0
    n = 0
    try:
        with db.tenant(conn, ws):
            n += discover(conn, store, ws)
            ids = [r["id"] for r in conn.execute("select id from acquisition_run where status in ('sourcing', 'producing') order by created_at")]
        for rid in ids:
            while n < max_steps:
                with db.tenant(conn, ws):
                    run = dict(conn.execute("select * from acquisition_run where id = %s", (rid,)).fetchone())
                    if run["status"] not in ("sourcing", "producing") or policy._stop_switch_engaged(conn, run["channel_id"]):
                        break
                    if run["status"] == "producing":
                        _watch(conn, store, ws, run)
                        if conn.execute("select status from acquisition_run where id = %s", (rid,)).fetchone()["status"] != "sourcing":
                            break
                        n += 1
                        continue
                    open_ = [r for r in _latest(conn, rid) if r["status"] not in TERMINAL]
                    now = _now(conn)
                    q = next((r for r in open_ if r["next_at"] is None or r["next_at"] <= now), None)
                    if not open_:
                        _hand_over(conn, store, ws, run)
                        n += 1
                        break
                if q is None:
                    break                               # everything left is waiting out a back-off
                _step(conn, store, ws, q["id"])
                n += 1
    finally:
        conn.execute("select pg_advisory_unlock(hashtextextended(%s, 7003))", (str(ws),))
    return n


# -- reporting ----------------------------------------------------------------------------------------------------------------------

def report(conn, run_id) -> dict:
    rows = _latest(conn, run_id)
    run = conn.execute("select * from acquisition_run where id = %s", (run_id,)).fetchone()
    try:
        beats = [b for b in parse_script(run["script"], _default(_body(conn, run["pipeline"])))["beats"] if b["kind"] == "N"]
    except ValueError:
        beats = []
    made = [r for r in rows if r["status"] == "alternative_generated"]
    type_only = sum(1 for r in made if r["alternative"]["treatment"] in ("kinetic_text", "text_on_screen"))
    notes = []
    if beats and type_only / len(beats) > 0.5:
        notes.append(f"{type_only} of {len(beats)} lines are words on screen because no permitted footage exists for them. It will play, but it is not a strong video;"
                     " give the script find= hints for things that can be found, or supply footage you may use.")
    credits = [r["attribution"] for r in conn.execute("select distinct attribution from asset where id = any(%s) and attribution <> ''",
                                                      ([r["asset_id"] for r in rows if r["status"] == "ready"],))]
    return {"beats": len(beats), "sourced": sum(1 for r in rows if r["status"] == "ready"), "original": len(made),
            "blocked": [{"beat": r["beat_id"], "why": r["reason"]} for r in rows if r["status"] == "blocked"], "credits": credits, "notes": notes,
            "recoveries": run["recoveries"]}
