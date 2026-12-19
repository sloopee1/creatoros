"""The publishing lock, batch consent, the pace guard and the manual-step tracker."""
from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

from psycopg.types.json import Jsonb

from .. import audit, notifications
from ..review import common as C
from . import packages as PK

UNLOCK_PHRASE = "UNLOCK PUBLISHING"


# -- the lock -----------------------------------------------------------------------------------------------------

def locked(conn) -> bool:
    return bool(conn.execute("select publishing_locked() as l").fetchone()["l"])


def lock(conn, *, person, reason):
    C.ask(conn, "publish.lock", ("person", person))
    conn.execute("insert into publishing_lock (workspace_id, state, reason, author_kind, author_ref) values"
                 " (app_workspace(), 'locked', %s, 'person', %s)", (reason, person))
    audit.append(conn, actor_kind="person", actor_ref=person, action="publish.locked", subject="workspace",
                 detail={"reason": reason[:300]})


def unlock(conn, *, person, reason, phrase):
    """Only the owner, typing the phrase, with a real publish connection in place. Never done by CreatorOS itself."""
    if phrase != UNLOCK_PHRASE:
        raise C.ReviewError(f"type exactly '{UNLOCK_PHRASE}' to unlock real publishing")
    C.ask(conn, "publish.unlock", ("person", person), reason=reason)
    conn.execute("insert into publishing_lock (workspace_id, state, reason, conditions, author_kind, author_ref) values"
                 " (app_workspace(), 'unlocked', %s, %s, 'person', %s)", (reason, Jsonb({"phrase": True}), person))
    audit.append(conn, actor_kind="person", actor_ref=person, action="publish.unlocked", subject="workspace",
                 detail={"reason": reason[:300]})
    notifications.emit(conn, kind="publishing", severity="action", title="Real publishing was unlocked", body=reason)


# -- consent ------------------------------------------------------------------------------------------------------

def scope_of(conn, pkg) -> dict:
    p = C.production(conn, pkg["production_id"])
    ch = conn.execute("select name, youtube_channel_id from channel where id = %s", (pkg["channel_id"],)).fetchone()
    return {"render": str(pkg["production_id"]), "video": p["title"], "package": str(pkg["id"]), "version": pkg["version"],
            "channel": ch["name"], "youtube_channel_id": ch["youtube_channel_id"], "title": pkg["title"],
            "visibility": pkg["visibility"], "publish_at_utc": str(pkg["publish_at"]) if pkg["publish_at"] else None,
            "publish_at_local": PK.local_time(pkg), "thumbnail": pkg["thumbnail_sha256"][:16],
            "captions": pkg["caption_language"], "playlist": pkg["playlist_yt_id"],
            "localizations": sorted(pkg["localizations"]),
            "disclosure": {"containsSyntheticMedia": pkg["disclosure"]["containsSyntheticMedia"],
                           "hasPaidProductPlacement": pkg["disclosure"]["hasPaidProductPlacement"],
                           "credits": pkg["disclosure"]["credits"]}, "made_for_kids": pkg["made_for_kids"]}


def give_consent(conn, package_ids, *, person, statement, valid_hours=72) -> str:
    """Consent to publish exactly these packages, as they are now. Any later change voids it for that package."""
    if not package_ids:
        raise C.ReviewError("name the videos this consent covers")
    pkgs = [PK.get(conn, x) for x in package_ids]
    for pkg in pkgs:
        if pkg["status"] != "approved":
            raise C.ReviewError(f"'{pkg['title']}' v{pkg['version']} is not approved")
        fp, changed = PK.live_fingerprint(conn, pkg)
        if changed:
            raise C.ReviewError(f"'{pkg['title']}': " + "; ".join(changed))
        ch = conn.execute("select youtube_channel_id from channel where id = %s", (pkg["channel_id"],)).fetchone()
        if not ch["youtube_channel_id"]:
            raise C.ReviewError(f"'{pkg['title']}': the channel's YouTube identity is not confirmed; connect it first")
    d = C.ask(conn, "publish.consent", ("person", person), subject_id=",".join(sorted(map(str, package_ids))),
              packages=len(pkgs))
    cid = conn.execute("insert into publish_consent (workspace_id, statement, expires_at, policy_decision_id, author_kind,"
                       " author_ref) values (app_workspace(), %s, now() + make_interval(hours => %s), %s, 'person', %s)"
                       " returning id", (statement, valid_hours, d.id, person)).fetchone()["id"]
    for pkg in pkgs:
        conn.execute("insert into publish_consent_item (workspace_id, consent_id, package_id, fingerprint, scope, author_kind,"
                     " author_ref) values (app_workspace(), %s, %s, %s, %s, 'person', %s)",
                     (cid, pkg["id"], pkg["fingerprint"], Jsonb(scope_of(conn, pkg)), person))
    audit.append(conn, actor_kind="person", actor_ref=person, action="publish.consent_given", subject=str(cid),
                 detail={"packages": [str(p["id"]) for p in pkgs], "hours": valid_hours})
    return str(cid)


def revoke_consent(conn, consent_id, *, person):
    C.ask(conn, "publish.consent", ("person", person), subject_id=str(consent_id))
    conn.execute("update publish_consent set revoked_at = now() where id = %s and revoked_at is null", (consent_id,))
    audit.append(conn, actor_kind="person", actor_ref=person, action="publish.consent_withdrawn", subject=str(consent_id),
                 detail={})


def consent_for(conn, pkg) -> tuple[dict | None, list[str]]:
    """The live consent item covering this exact package, or why there is none."""
    rows = conn.execute("select i.*, c.expires_at, c.revoked_at, c.author_ref as by from publish_consent_item i join"
                        " publish_consent c on c.id = i.consent_id where i.package_id = %s order by i.created_at desc",
                        (pkg["id"],)).fetchall()
    if not rows:
        return None, ["no consent covers this video's publishing details"]
    why = []
    fp, changed = PK.live_fingerprint(conn, pkg)
    for r in rows:
        if r["revoked_at"] is not None:
            why.append("the consent was withdrawn")
        elif r["expires_at"] < dt.datetime.now(dt.timezone.utc):
            why.append("the consent has expired")
        elif r["fingerprint"] != pkg["fingerprint"] or changed:
            why.append("publishing details changed after consent: " + "; ".join(changed or ["the package differs"]))
        elif (conn.execute("select role from membership where user_id = %s and revoked_at is null", (r["by"],)).fetchone()
              or {}).get("role") != "owner":
            why.append("the person who consented is no longer the owner")
        else:
            return r, []
    return None, why[:1]


# -- pace -----------------------------------------------------------------------------------------------------------

def pace_limits(conn, channel_id) -> dict:
    r = conn.execute("select * from pace_limit where channel_id = %s order by created_at desc limit 1", (channel_id,)).fetchone()
    if r:
        return {"max_per_week": r["max_per_week"], "max_per_day": r["max_per_day"], "min_gap_hours": float(r["min_gap_hours"]),
                "source": "set by the owner (a CreatorOS limit, not a YouTube rule)"}
    from ..planning import capacity
    return {"max_per_week": capacity.target(conn, channel_id), "max_per_day": 1, "min_gap_hours": 20.0,
            "source": "CreatorOS default from your planning target of uploads a week (not a YouTube rule)"}


def set_pace(conn, channel_id, *, person, max_per_week, max_per_day, min_gap_hours):
    old = pace_limits(conn, channel_id)
    C.ask(conn, "publish.pace.set", ("person", person), channel_id=channel_id, max_per_week=max_per_week)
    conn.execute("insert into pace_limit (workspace_id, channel_id, max_per_week, max_per_day, min_gap_hours, author_kind,"
                 " author_ref) values (app_workspace(), %s, %s, %s, %s, 'person', %s)",
                 (channel_id, max_per_week, max_per_day, min_gap_hours, person))
    audit.append(conn, actor_kind="person", actor_ref=person, action="publish.pace_set", subject=str(channel_id),
                 detail={"from": old["max_per_week"], "to": max_per_week, "per_day": max_per_day, "gap_hours": str(min_gap_hours)})


LIVE = ("approved", "queued", "uploading", "uploaded", "verifying", "scheduled", "published", "needs_attention")


def pace_check(conn, pkg, *, target="youtube", exclude_job=None) -> dict:
    """Would this video break the channel's pace? Counts other live jobs by when they go out."""
    lim = pace_limits(conn, pkg["channel_id"])
    tz = ZoneInfo(pkg["display_timezone"])
    when = pkg["publish_at"] or dt.datetime.now(dt.timezone.utc)
    rows = conn.execute("select j.id, coalesce(p.publish_at, j.updated_at) as at, p.title from upload_job j join publish_package p"
                        " on p.id = j.package_id where j.channel_id = %s and j.status = any(%s) and j.target = %s"
                        " and j.id is distinct from %s and j.package_id <> %s",
                        (pkg["channel_id"], list(LIVE), target, exclude_job, pkg["id"])).fetchall()
    local = when.astimezone(tz)
    week = local.date() - dt.timedelta(days=local.weekday())
    same_week = [r for r in rows if (r["at"].astimezone(tz).date() - dt.timedelta(days=r["at"].astimezone(tz).weekday())) == week]
    same_day = [r for r in rows if r["at"].astimezone(tz).date() == local.date()]
    close = [r for r in rows if abs((r["at"] - when).total_seconds()) < lim["min_gap_hours"] * 3600]
    problems = []
    if len(same_week) + 1 > lim["max_per_week"]:
        problems.append(f"week of {week:%d %b} would have {len(same_week) + 1} uploads; limit {lim['max_per_week']}")
    if len(same_day) + 1 > lim["max_per_day"]:
        problems.append(f"{local:%d %b} would have {len(same_day) + 1} uploads; limit {lim['max_per_day']} a day")
    if close:
        problems.append(f"within {lim['min_gap_hours']:g} h of '{close[0]['title']}'")
    exc = conn.execute("select 1 from approval where subject_type = 'pace_exception' and subject_id = %s and decision ="
                       " 'approved'", (pkg["id"],)).fetchone()
    return {"ok": not problems or exc is not None, "problems": problems, "exception": bool(exc), "limits": lim,
            "week_count": len(same_week) + 1}


def pace_exception(conn, pkg_id, *, person, reason):
    if len(reason.strip()) < 10:
        raise C.ReviewError("say why this video should break the pace (at least 10 characters)")
    pkg = PK.get(conn, pkg_id)
    d = C.ask(conn, "publish.pace_exception", ("person", person), channel_id=pkg["channel_id"], subject_id=str(pkg_id))
    conn.execute("insert into approval (workspace_id, subject_type, subject_id, decision, note, policy_decision_id, author_kind,"
                 " author_ref) values (app_workspace(), 'pace_exception', %s, 'approved', %s, %s, 'person', %s)",
                 (pkg_id, reason, d.id, person))
    audit.append(conn, actor_kind="person", actor_ref=person, action="publish.pace_exception", subject=str(pkg_id),
                 detail={"reason": reason[:300]})


# -- manual steps ---------------------------------------------------------------------------------------------------

def manual(conn, *, task, kind, reason, instructions, channel_id=None, production_id=None, job_id=None, dedupe=None,
           actor=("step", "publish.gateway")) -> str:
    row = conn.execute("insert into manual_step (workspace_id, task, kind, production_id, job_id, channel_id, reason,"
                       " instructions, dedupe_key, author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s,"
                       " %s, %s, %s, %s) on conflict (workspace_id, dedupe_key) where dedupe_key is not null and status in"
                       " ('open', 'in_progress') do nothing returning id",
                       (task, kind, production_id, job_id, channel_id, reason, instructions, dedupe, *actor)).fetchone()
    if row is None:
        return str(conn.execute("select id from manual_step where dedupe_key = %s and status in ('open', 'in_progress')",
                                (dedupe,)).fetchone()["id"])
    conn.execute("insert into manual_step_event (workspace_id, step_id, from_status, to_status, note, author_kind, author_ref)"
                 " values (app_workspace(), %s, '', 'open', %s, %s, %s)", (row["id"], reason[:300], *actor))
    audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action="publish.manual_step_opened", subject=str(row["id"]),
                 detail={"task": task[:200], "kind": kind})
    return str(row["id"])


def manual_update(conn, step_id, status, *, person, note="", evidence=None, assign_to=None):
    s = conn.execute("select * from manual_step where id = %s", (step_id,)).fetchone()
    if s is None:
        raise C.ReviewError("no such manual step")
    C.ask(conn, "publish.manual.close" if status in ("done", "cannot_do") else "publish.manual.update", ("person", person),
          channel_id=s["channel_id"], subject_id=str(step_id))
    if status == "done" and (not evidence or len(evidence.strip()) < 5):
        raise C.ReviewError("say what you did and how you checked it")
    conn.execute("insert into manual_step_event (workspace_id, step_id, from_status, to_status, note, author_kind, author_ref)"
                 " values (app_workspace(), %s, %s, %s, %s, 'person', %s)", (step_id, s["status"], status, note, person))
    conn.execute("update manual_step set status = %s, evidence = coalesce(%s, evidence), assigned_to = coalesce(%s, assigned_to),"
                 " completed_at = case when %s = 'done' then now() else completed_at end where id = %s",
                 (status, evidence, assign_to, status, step_id))
    audit.append(conn, actor_kind="person", actor_ref=person, action=f"publish.manual_step_{status}", subject=str(step_id),
                 detail={"note": note[:300]})
