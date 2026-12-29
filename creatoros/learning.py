"""The learning loop: said before, happened after, and what that taught.

Claude's runs on the PC write three files; CreatorOS only reads them, as it reads plan.json. Each is one JSON object per line, only
ever added to. The folder is phase0/research/winning (CREATOROS_WINNING).

    predictions.jsonl   what a video is expected to do, written before its slot. Also read from episodes/<slug>/prediction.json
    trials.jsonl        a question to ask of several videos, with the number of videos and the pass mark fixed first
    lessons.jsonl       what a finished trial is thought to teach

A prediction is stored as soon as it is read, stamped by the database's own clock and never changed. One that CreatorOS first reads
after the video's time is listed as too late and never scored. A trial or a lesson from a file is only a suggestion: it becomes a
record when the owner presses the button, and the rules of trials.py and lessons.py decide what it may claim.

The formats are in phase17/FILES.md.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import os
import pathlib
import re
import uuid

from psycopg.types.json import Jsonb

from . import analytics, audit, clock, diagnosis, ledger
from .opportunity.common import OpportunityError, wilson

log = logging.getLogger("creatoros.learning")
# what a run writes -> what the ledger calls it
METRICS = {"views": "views", "showings": ledger.REACH, "impressions": ledger.REACH, "click rate": ledger.CTR, "ctr": ledger.CTR, "minutes watched": "estimatedMinutesWatched",
           "seconds per view": "averageViewDuration"}
WORDS = {"views": "Views", ledger.REACH: "Showings", ledger.CTR: "Click rate", "estimatedMinutesWatched": "Minutes watched", "averageViewDuration": "Seconds per view"}
# what two videos can be compared on -> how it is said
MEASURES = {"views": "views", "click_rate": "click rate", "home_minutes": "minutes per view from Home", "suggested_minutes": "minutes per view from Suggested", "showings": "showings"}
SOURCES = {"home_minutes": "SUBSCRIBER", "suggested_minutes": "RELATED_VIDEO"}
LEVEL = 0.10             # two videos of a pair closer than this count as level. A working habit of ours
MIN_VIEWS = 100          # from one traffic source, before its minutes per view are compared. A working habit of ours


def folder() -> pathlib.Path:
    return pathlib.Path(os.environ.get("CREATOROS_WINNING", "/winning"))


def _norm(t: str) -> str:
    return " ".join((t or "").split()).casefold()


def _when(s) -> dt.datetime:
    t = dt.datetime.fromisoformat(str(s))
    if t.tzinfo is None:
        raise ValueError(f"'{s}' has no time zone")
    return t


def _sha(x: dict) -> str:
    return hashlib.sha256(json.dumps(x, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _clean(x: dict) -> dict:
    """Refuse what no database column or page can hold: broken characters and lines nested beyond reason."""
    try:
        t = json.dumps(x, ensure_ascii=False)
        t.encode()
    except (UnicodeEncodeError, RecursionError):
        raise ValueError("it holds characters or nesting that cannot be read") from None
    if "\\u0000" in t or len(t) > 40_000:
        raise ValueError("it holds a character that cannot be stored, or is far too long")
    if not isinstance(x.get("id"), str) or not re.fullmatch(r"[\w@.:-]{1,120}", x["id"]):
        raise ValueError("its id must be plain letters, digits, dashes and @")
    return x


def _text(x: dict, *keys) -> None:
    for k in keys:
        if x.get(k) is not None and not isinstance(x[k], str):
            raise ValueError(f"'{k}' must be words")


def lines(name: str, problems: list) -> list[dict]:
    """Every readable line of one file. A bad line is named and skipped; a last line still being written waits for the next look."""
    f = folder() / name
    try:
        text = f.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError) as e:
        problems.append(f"{name} could not be read ({type(e).__name__}).")
        return []
    out, rows = [], text.split("\n")
    for k, row in enumerate(rows, 1):
        if not row.strip():
            continue
        try:
            x = json.loads(row)
            if not isinstance(x, dict) or not x.get("id"):
                raise ValueError("it is not an object with an id")
            out.append(_clean(x))
        except (ValueError, RecursionError) as e:
            if k < len(rows):
                problems.append(f"Line {k} of {name} could not be read: {e}"[:300])
    return out


# -- predictions: from the files to the ledger ----------------------------------------------------------

def _files(problems) -> list[dict]:
    got = {}
    all_ = lines("predictions.jsonl", problems)
    root = pathlib.Path(os.environ.get("CREATOROS_EPISODES", "/episodes"))
    for f in sorted(root.glob("*/prediction.json")) if root.is_dir() else []:
        try:
            x = json.loads(f.read_text(encoding="utf-8-sig"))
            for one in x if isinstance(x, list) else [x]:
                if not isinstance(one, dict) or not one.get("id"):
                    raise ValueError("it has no id")
                all_.append(_clean(one))
        except Exception as e:  # noqa: BLE001 - one bad file must not take a page down
            problems.append(f"The prediction for {f.parent.name} could not be read: {e if isinstance(e, ValueError) else 'it is not in the right form'}"[:300])
    for x in all_:
        old = got.setdefault(str(x["id"]), x)
        if old != x:
            problems.append(f"The prediction {x['id']} is written twice, not the same way. The first one counts.")
    return list(got.values())


def _numbers(x) -> list[dict]:
    out = []
    if not isinstance(x.get("numbers") or [], list) or not all(isinstance(n, dict) for n in x.get("numbers") or []):
        raise ValueError("'numbers' must be a list of figures")
    for n in x.get("numbers") or []:
        m = METRICS.get(str(n.get("metric", "")).lower())
        if m is None:
            raise ValueError(f"'{n.get('metric')}' is not something CreatorOS measures; use {', '.join(METRICS)}")
        if isinstance(n.get("day"), bool) or not isinstance(n.get("day"), int):
            raise ValueError("each figure needs the day it is for, as a number")
        day, low, likely, high = n["day"], n.get("low"), n.get("likely"), n.get("high")
        if not 1 <= day <= 365:
            raise ValueError("the day must be from 1 to 365")
        for v in (low, likely, high):
            if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or not 0 <= v < 1e10 or (m == ledger.CTR and v > 1)):
                raise ValueError(f"{n['metric']} has a number that cannot be right" + (" (write 4% as 0.04)" if m == ledger.CTR else ""))
        if (low is None) != (high is None) or low is not None and not low <= (likely if likely is not None else low) <= high:
            raise ValueError("a range needs a low and a high, with the likely figure between them")
        if likely is None and not (n.get("why") or x.get("note")):
            raise ValueError("an unknown figure must say why it is unknown")
        out.append({"metric": m, "hours": day * 24, "low": low if likely is not None else None, "likely": likely, "high": high if likely is not None else None,
                    "basis": (str(n.get("range") or "not said what the range is") if low is not None and likely is not None else None)})
    if not out:
        raise ValueError("it has no numbers. An unknown figure may be null, with the reason")
    return out


def _package(slug: str) -> dict:
    """The titles and thumbnails in the video's folder at the moment the prediction was locked, each named by its fingerprint."""
    from . import morning
    d = morning.folder(slug)
    if d is None:
        return {}
    out = {"thumbnails": [{"name": f.name, "sha256": hashlib.sha256(f.read_bytes()).hexdigest()} for f in sorted(d.glob("THUMB_*"))
                          if f.is_file() and not f.is_symlink() and f.stat().st_size <= 8 << 20][:6]}
    try:
        pack = morning.read_pack((d / "POST-PACK.md").read_text(encoding="utf-8-sig"))
        out |= {"title": pack["title"], "roles": pack["thumbs"]}
    except Exception:  # noqa: BLE001 - no pack yet
        pass
    return out


def sync(conn) -> dict:
    """Read the written predictions in. Safe to repeat. Returns {"predictions": new ones, "late": [...], "problems": [...]}."""
    out = {"predictions": 0, "late": [], "problems": []}
    have = {r["line"]: r["sha"] for r in conn.execute("select distinct evidence->>'line_id' as line, evidence->>'line_sha' as sha from prediction where evidence ? 'line_id'").fetchall()}
    files = _files(out["problems"])
    if (folder() / "predictions.jsonl").is_file():
        for lid in sorted(set(have) - {x["id"] for x in files}):
            out["problems"].append(f"The prediction {lid} is no longer in the file. What was locked stays and counts.")
    for x in files:
        lid = str(x["id"])
        if lid in have:
            if have[lid] != _sha(x):
                out["problems"].append(f"The prediction {lid} was changed after CreatorOS had read it. What was read first is kept and counts.")
            continue
        try:
            with conn.transaction():
                why = _store(conn, x)
            if why:
                out["late"].append({"id": lid, "channel": x.get("channel"), "slug": x.get("slug"), "title": x.get("title"), "why": why})
            else:
                out["predictions"] += 1
        except Exception as e:  # noqa: BLE001 - said on the page, and the other lines go on
            log.warning("prediction %s was not read: %s", lid, e)
            out["problems"].append(f"The prediction {lid} could not be used: {e if isinstance(e, ValueError) else 'it is not in the form CreatorOS reads'}"[:300])
    return out


def _shape(x) -> None:
    """Everything a page will later read must have the right shape before the line is locked, for a locked line cannot be put right."""
    _text(x, "channel", "slug", "title", "promise", "testing", "wrong_if", "against", "supersedes", "reason", "note", "written_by", "thumbnail", "slot")
    c = x.get("comparison")
    if c is not None:
        if not isinstance(c, dict):
            raise ValueError("'comparison' must be an object")
        _text(c, "metric", "expect", "confidence", "measure")
        if c.get("measure") is not None and c["measure"] not in MEASURES:
            raise ValueError(f"'{c['measure']}' cannot be compared; use {', '.join(MEASURES)}")
        if c.get("day") is not None and (isinstance(c["day"], bool) or not isinstance(c["day"], int) or not 1 <= c["day"] <= 365):
            raise ValueError("the day of the comparison must be a number from 1 to 365")
        if not 1 <= _asks(c)[1] <= 365:
            raise ValueError("the day of the comparison must be from 1 to 365")
    if x.get("slot") is not None:
        try:
            _when(x["slot"])
        except ValueError:
            raise ValueError(f"'{x['slot'][:40]}' is not a time with its time zone") from None
    ba = x.get("before_after")
    if ba is not None and not (isinstance(ba, list) and all(isinstance(b, str) for b in ba)):
        raise ValueError("'before_after' must be two sentences")


def _store(conn, x) -> str | None:
    """Store one line. Returns why it does not count, when it came too late."""
    _shape(x)
    ch = conn.execute("select id from channel where lower(name) = lower(%s)", (str(x.get("channel") or ""),)).fetchone()
    slug, title = str(x.get("slug") or ""), str(x.get("title") or "").strip()
    if ch is None:
        raise ValueError(f"there is no channel called {x.get('channel')}")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,60}", slug) or not title:
        raise ValueError("it needs a slug and a title")
    nums, now = _numbers(x), clock.now()
    if len({(n["metric"], n["hours"]) for n in nums}) < len(nums):
        raise ValueError("it gives the same figure twice")
    pub = conn.execute("select * from publication where channel_id = %s and production->>'slug' = %s order by created_at limit 1", (ch["id"], slug)).fetchone()
    if pub is None:
        out_ = conn.execute("select published_at from publication where channel_id = %s and published_at <= now() and lower(regexp_replace(trim(title), '\\s+', ' ', 'g')) = %s", (ch["id"], _norm(title).lower())).fetchone()
        if out_:
            return f"The video was already out ({clock.at(out_['published_at'])})."
    elif pub["published_at"] and pub["published_at"] <= now:
        return f"The video was already out ({clock.at(pub['published_at'])})."
    held = conn.execute("select id, metric, horizon_hours, evidence->>'line_id' as line from prediction p where publication_id = %s and evidence ? 'line_id' and not exists (select 1 from prediction q where q.supersedes = p.id)", (pub["id"],)).fetchall() if pub else []
    if x.get("supersedes") and x["supersedes"] not in {h["line"] for h in held}:
        raise ValueError(f"it replaces {x['supersedes']}, which is not the prediction in force for this video")
    if held and not x.get("supersedes"):
        raise ValueError(f"this video already has a prediction ({held[0]['line']}). A correction must say that it replaces it")
    corrects = {(h["metric"], h["horizon_hours"]): h["id"] for h in held}
    if set(corrects) - {(n["metric"], n["hours"]) for n in nums}:
        raise ValueError("a correction must give every figure of the one it replaces again, or both would count")
    slot = conn.execute("select publish_at from planned_slot where channel_id = %s and slug = %s and not dropped order by publish_at desc limit 1", (ch["id"], slug)).fetchone()
    at = slot["publish_at"] if slot else _when(x["slot"]) if x.get("slot") else None
    if x.get("late") or at and at <= now:
        return "CreatorOS first read it after the video's time" + (f" ({clock.at(at)})" if at else "") + ", so it cannot show that it came first."
    who = f"claude: {str(x.get('written_by') or 'a build run')[:80]}"
    if pub is None:
        pid = ledger.plan(conn, channel_id=ch["id"], title=title, actor=who, production={"slug": slug}, author_kind="role", source="prediction_file")
    else:
        pid = pub["id"]
        if pub["title"] != title and pub["tracking"] == "awaiting_video_id":
            conn.execute("update publication set title = %s where id = %s", (title, pid))
    ev = {"line_id": str(x["id"]), "line_sha": _sha(x), "line": x, "package": _package(slug)}
    for n in nums:
        old = corrects.get((n["metric"], n["hours"]))
        ledger.predict(conn, pid, kind="model", metric=n["metric"], horizon_hours=n["hours"], value=n["likely"], low=n["low"], high=n["high"], range_basis=n["basis"],
                       evidence=ev, rule_version="written-prediction@1", actor=who, author_kind="role", supersedes=old,
                       correction_reason=str(x.get("reason") or f"replaced by {x['id']}")[:500] if old else None)
    return None


# -- the upload that a prediction was about ------------------------------------------------------------

def _titles(conn, p) -> set[str]:
    got = {_norm(p["title"])}
    slug = (p["production"] or {}).get("slug")
    if slug:
        got |= {_norm(r["title"]) for r in conn.execute("select title from planned_slot where channel_id = %s and slug = %s and not dropped", (p["channel_id"], slug)).fetchall()}
    return got


def waiting(conn, channel_id) -> list[dict]:
    return conn.execute("select * from publication where channel_id = %s and tracking = 'awaiting_video_id' and yt_video_id is null and published_at is null order by created_at", (channel_id,)).fetchall()


def join_upload(conn, channel_id, vid: str, title: str, published_at) -> uuid.UUID | None:
    """The planned video this upload is, when exactly one has the same title (capitals and spaces aside). Never a near title."""
    def after(p):                                    # an old upload that happens to carry the title is not the video that was planned
        t = conn.execute("select min(created_at) as t from prediction where publication_id = %s", (p["id"],)).fetchone()["t"]
        at = _when(published_at.replace("Z", "+00:00")) if isinstance(published_at, str) else published_at
        return t is None or at is None or at > t - dt.timedelta(days=2)
    got = [p for p in waiting(conn, channel_id) if _norm(title) in _titles(conn, p) and after(p)]
    if len(got) != 1:
        return None
    _become(conn, got[0], vid, title, published_at, ("step", "analytics"), "the same title")
    return got[0]["id"]


def _become(conn, p, vid, title, published_at, actor, how):
    conn.execute("update publication set yt_video_id = %s, title = %s, published_at = %s, published_at_source = 'youtube_api', tracking = 'tracking' where id = %s", (vid, title, published_at, p["id"]))
    audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action="publication.joined", subject=str(p["id"]),
                 detail={"yt_video_id": vid, "planned_title": p["title"], "title": title, "published_at": str(published_at), "how": how})


def unmatched(conn, channel_id) -> list[dict]:
    """Predicted videos whose time has passed without an upload of that title, with the uploads each could be."""
    out = []
    ups = conn.execute("select p.id, p.title, p.published_at, p.created_at from publication p where p.channel_id = %s and p.yt_video_id is not null and p.published_at is not null and not (p.production ? 'slug')"
                       " and not exists (select 1 from prediction q where q.publication_id = p.id and q.value is not null) order by p.published_at desc limit 20", (channel_id,)).fetchall()
    for p in waiting(conn, channel_id):
        first = conn.execute("select min(created_at) as t, max(evidence->'line'->>'slot') as slot from prediction where publication_id = %s", (p["id"],)).fetchone()
        slot = conn.execute("select publish_at from planned_slot where channel_id = %s and slug = %s and not dropped order by publish_at desc limit 1", (channel_id, (p["production"] or {}).get("slug"))).fetchone()
        at = slot["publish_at"] if slot else _when(first["slot"]) if first["slot"] else None
        could = [u for u in ups if first["t"] and u["published_at"] > first["t"]]
        if first["t"] and (could or at and at < clock.now()):
            out.append({**p, "at": at, "could": could})
    return out


def match(conn, planned_id, upload_id, *, actor) -> None:
    """A person says which upload a predicted video became. The upload's own record is kept, empty, and says where it went."""
    p, u = ledger._pub(conn, planned_id), ledger._pub(conn, upload_id)
    if p["channel_id"] != u["channel_id"] or p["yt_video_id"] or p["tracking"] != "awaiting_video_id" or not u["yt_video_id"] or not u["published_at"]:
        raise OpportunityError("those two cannot be the same video")
    first = conn.execute("select min(created_at) as t from prediction where publication_id = %s", (planned_id,)).fetchone()["t"]
    if first and u["published_at"] <= first:
        raise OpportunityError("that upload went out before the prediction was written, so it cannot be the video it was about")
    if conn.execute("select 1 from prediction where publication_id = %s and value is not null union all select 1 from experiment where publication_id = %s limit 1", (upload_id, upload_id)).fetchone():
        raise OpportunityError("that upload already has records of its own")
    conn.execute("update publication set yt_video_id = null, published_at = null, tracking = 'stopped', production = production || %s where id = %s",
                 (Jsonb({"joined_into": str(planned_id), "was": u["yt_video_id"]}), upload_id))
    _become(conn, p, u["yt_video_id"], u["title"], u["published_at"], actor, "the owner said so")


def for_slug(conn, channel_id, slug: str | None) -> dict | None:
    """The publication of a video named by its folder: the one a prediction made, else the upload with the planned title."""
    if not slug:
        return None
    p = conn.execute("select * from publication where channel_id = %s and production->>'slug' = %s order by created_at limit 1", (channel_id, slug)).fetchone()
    if p:
        return p
    from . import morning
    names = {_norm(r["title"]) for r in conn.execute("select title from planned_slot where channel_id = %s and slug = %s", (channel_id, slug)).fetchall()}
    d = morning.folder(slug)
    try:
        names.add(_norm(morning.read_pack((d / "POST-PACK.md").read_text(encoding="utf-8-sig"))["title"]))
    except Exception:  # noqa: BLE001 - no folder, or no pack
        pass
    got = [q for q in conn.execute("select * from publication where channel_id = %s and yt_video_id is not null", (channel_id,)).fetchall() if _norm(q["title"]) in names - {""}]
    return got[0] if len(got) == 1 else None


# -- what happened --------------------------------------------------------------------------------------

def sources(conn, vid: str | None) -> dict:
    """Views and minutes by traffic source, and the videos that sent Suggested viewers (IDs only). Whole life of the video so far."""
    if not vid:
        return {"rows": [], "senders": [], "to": None}

    def got(dim):
        x, to = {}, None
        for r in conn.execute("select dim_value, metric, value, period_end from metric_value where yt_video_id = %s and grain = 'window' and dimension = %s", (vid, dim)):
            x.setdefault(r["dim_value"], {})[r["metric"]] = r["value"]
            to = max(to or r["period_end"], r["period_end"])
        return sorted(((k, m.get("views", 0), m.get("estimatedMinutesWatched")) for k, m in x.items()), key=lambda t: -t[1]), to
    rows, to = got("insightTrafficSourceType")
    return {"rows": [{"source": k, "name": ledger.source_name(k), "views": v, "minutes": m / v if v and m is not None else None} for k, v, m in rows if v],
            "senders": [{"id": k, "views": v, "minutes": m / v if v and m is not None else None} for k, v, m in got(analytics.SENDERS)[0] if re.fullmatch(r"[\w-]{6,20}", k)], "to": to}


def measure(conn, p, what: str, day: int) -> dict:
    """One figure of one video that may be set beside another video's. {"value", "n", "range", "why"}."""
    if p is None or not p["yt_video_id"] or not p["published_at"]:
        return {"value": None, "why": "CreatorOS has not seen it on YouTube"}
    if what in SOURCES:
        _, settled = diagnosis.stage(conn, p["id"])
        if settled < day:
            return {"value": None, "why": f"it has {settled} of {day} settled days"}
        r = next((x for x in sources(conn, p["yt_video_id"])["rows"] if x["source"] == SOURCES[what]), None)
        if r is None or r["minutes"] is None:
            return {"value": None, "why": f"no {MEASURES[what]} yet"}
        if r["views"] < MIN_VIEWS:
            return {"value": None, "why": f"only {r['views']:,.0f} views from there; {MIN_VIEWS} are needed", "thin": True}
        # YouTube gives no spread for watch time. Taken here as large as the average itself, as when many leave early and a few stay
        s = 1.96 * r["minutes"] / r["views"] ** 0.5
        return {"value": r["minutes"], "n": r["views"], "range": [max(0.0, r["minutes"] - s), r["minutes"] + s], "why": None,
                "said": f"{r['minutes']:.1f} minutes from {r['views']:,.0f} views (fits about {max(0.0, r['minutes'] - s):.1f} to {r['minutes'] + s:.1f})"}
    a = ledger.actual(conn, p["id"], {"views": "views", "click_rate": ledger.CTR, "showings": ledger.REACH}[what], day * 24)
    if a["value"] is None:
        return {"value": None, "why": ledger.plain(a["why"])}
    if what == "click_rate":
        n = a["impressions"]
        rg = wilson(round(a["value"] * n), round(n))
        return {"value": a["value"], "n": n, "range": rg, "why": None, "said": f"{a['value']:.1%} of {n:,.0f} showings (fits {rg[0]:.1%} to {rg[1]:.1%})"}
    # counts: the swing that chance alone gives a count this size
    s = 1.96 * a["value"] ** 0.5
    return {"value": a["value"], "n": a["value"], "range": [max(0.0, a["value"] - s), a["value"] + s], "why": None, "said": f"{a['value']:,.0f} {MEASURES[what]}"}


def _asks(c: dict) -> tuple[str | None, int]:
    """Which measure and day a comparison written in words is about, or None when only a person can tell."""
    if c.get("measure") in MEASURES:
        return c["measure"], int(c.get("day") or 28)
    t = str(c.get("metric") or "").lower()
    m = re.search(r"\bday (\d{1,9})", t)
    day = int(m.group(1)) if m else int(c.get("day") or 28)
    if "per view" in t:
        return ("home_minutes" if "home" in t else "suggested_minutes" if "suggested" in t else None), day
    return ("click_rate" if "click rate" in t else "showings" if "showings" in t else "views" if t.startswith("views") else None), day


def judge(conn, p, line: dict) -> dict | None:
    """The one comparison a prediction made: right, wrong, cannot tell, or still waiting. Always with both figures and the reason."""
    c = line.get("comparison") or {}
    if not c:
        return None
    what, day = _asks(c)
    said = f"{c.get('metric')}: {c.get('expect')}"
    want = next((w for w in ("higher", "lower") if str(c.get("expect") or "").lower().startswith(w)), None)
    out = {"said": said, "against": line.get("against"), "wrong_if": line.get("wrong_if"), "confidence": c.get("confidence"), "result": "waiting", "why": ""}
    if not line.get("against") or what is None or want is None:
        return {**out, "result": "a person must judge", "why": "It is not written as higher or lower than one of our videos on a figure CreatorOS has."}
    if re.search(r",| and | or |;", str(c.get("expect"))):
        return {**out, "result": "a person must judge", "why": "It says more than one thing, and CreatorOS checks one video against one other."}
    q = for_slug(conn, p["channel_id"], line["against"])
    a, b = measure(conn, p, what, day), measure(conn, q, what, day)
    if a["value"] is None or b["value"] is None:
        whose, x = ("This video", a) if a["value"] is None else (f"{q['title'] if q else line['against']}", b)
        return {**out, "result": "cannot tell" if x.get("thin") else "waiting", "why": f"{whose}: {x['why']}."}
    why = f"This one {a['said']}. {q['title']}: {b['said']}."
    if "similar showings" in str(c.get("metric")).lower() and max(a["n"], b["n"]) > 3 * min(a["n"], b["n"]):
        return {**out, "result": "cannot tell", "why": why + " One was shown more than three times as often, so these are not similar showings."}
    if a["range"] and a["range"][0] <= b["range"][1] and b["range"][0] <= a["range"][1]:
        return {**out, "result": "cannot tell", "why": why + " The two ranges overlap."}
    return {**out, "result": "right" if (a["value"] > b["value"]) == (want == "higher") else "wrong", "why": why + " One pair of videos: a sign, not proof."}


def said_and_happened(conn, publication_id) -> dict | None:
    """Everything one video predicted, beside what happened."""
    rows = ledger.compare(conn, publication_id)
    if not rows:
        return None
    p = ledger._pub(conn, publication_id)
    last = conn.execute("select evidence, created_at, made_after_publication from prediction where publication_id = %s and evidence ? 'line_id' order by created_at desc limit 1", (publication_id,)).fetchone()
    line = (last["evidence"] if last else {}).get("line") or {}
    counts = bool(last) and not last["made_after_publication"] and (p["published_at"] is None or last["created_at"] < p["published_at"])
    j = judge(conn, p, line) if line else None
    if j and not counts:
        j = {**j, "result": "not scored", "why": "It was read in after the video went out."}
    return {"rows": rows, "line": line, "package": (last["evidence"] if last else {}).get("package") or {}, "locked_at": last["created_at"] if last else None, "judged": j, "counts": counts}


def record(conn, channel_id=None) -> dict:
    """How the predictions have done so far: ranges that held, comparisons that came out right, and what that is worth."""
    from .opportunity.comparer import MIN_RESOLVED
    ranges, sides = [], []
    for p in conn.execute("select distinct p.id, p.channel_id from publication p join prediction q on q.publication_id = p.id").fetchall():
        if channel_id is not None and p["channel_id"] != channel_id:
            continue
        x = said_and_happened(conn, p["id"])
        if x is None:
            continue
        ranges += [r["within_range"] for r in x["rows"] if r["kind"] == "model" and r["counts"] and r["status"] == "measured" and r["within_range"] is not None]
        if x["judged"] and x["judged"]["result"] in ("right", "wrong"):
            sides.append(x["judged"]["result"] == "right")
    k, n = sum(sides), len(sides)
    good = n >= MIN_RESOLVED and wilson(k, n)[0] > 0.5
    return {"in_range": sum(ranges), "ranges": len(ranges), "right": k, "sides": n,
            "word": "Better than guessing so far" if good else "Not shown to beat guessing", "tone": "ok" if good else "idle",
            "why": f"{n} comparison{'s' if n != 1 else ''} settled; it takes at least {MIN_RESOLVED} before the count can mean anything." if n < MIN_RESOLVED else
                   f"{k} of {n} right; a run like that fits a true rate of {wilson(k, n)[0]:.0%} to {wilson(k, n)[1]:.0%}."}


# -- questions asked of several videos -----------------------------------------------------------------

def pairs(conn, channel_id, groups: dict) -> dict:
    """Every video of the first group against every video of the second, on one figure. Two that are within a tenth of each other are level."""
    got = {g: [{"slug": s, **(q := for_slug(conn, channel_id, s) or {}), "m": measure(conn, q or None, groups["measure"], int(groups["day"]))} for s in groups[g]] for g in ("first", "second")}
    ok = {g: [x for x in v if x["m"]["value"] is not None] for g, v in got.items()}
    cells = [(a["m"]["value"], b["m"]["value"]) for a in ok["first"] for b in ok["second"]]
    level = [abs(a - b) <= LEVEL * max(a, b) for a, b in cells]
    return {"ahead": sum(a > b and not lv for (a, b), lv in zip(cells, level)), "level": sum(level), "pairs": len(cells), "of": len(groups["first"]) * len(groups["second"]),
            "videos": len(ok["first"]) + len(ok["second"]), "values": [{"group": g, "video": x.get("title") or x["slug"], "slug": x["slug"], "value": x["m"]["value"], "said": x["m"].get("said"), "why": x["m"]["why"]}
                                                                       for g in got for x in got[g]]}


def _groups(g) -> dict:
    if not isinstance(g, dict) or not isinstance(g.get("measure"), str) or g["measure"] not in MEASURES:
        raise OpportunityError(f"a test of several videos names what is measured: {', '.join(MEASURES)}")
    a, b = g.get("first") or [], g.get("second") or []
    if not (isinstance(a, list) and isinstance(b, list) and all(isinstance(s, str) and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,60}", s) for s in [*a, *b])) or len(a) < 2 or len(b) < 2 or set(a) & set(b) or len(set(a)) < len(a) or len(set(b)) < len(b):
        raise OpportunityError("a test of several videos needs two groups of at least two different videos")
    if isinstance(g.get("day"), bool) or not isinstance(g.get("day"), int) or not 7 <= g["day"] <= 90:
        raise OpportunityError("the videos are compared at one age, from day 7 to day 90")
    return {"first": list(a), "second": list(b), "measure": g["measure"], "day": int(g["day"]), "first_name": str(g.get("first_name") or "First group")[:80], "second_name": str(g.get("second_name") or "Second group")[:80]}


def said_measure(g) -> str:
    """What a test measures, in words. YouTube splits minutes by source only over a video's whole life, so that is what is compared."""
    return f"{MEASURES[g['measure']]}, whole life so far, each at least {g['day']} days old" if g["measure"] in SOURCES else f"{MEASURES[g['measure']]} at day {g['day']}"


def check_trial(x) -> dict:
    """The groups of a suggested test, once everything about it can be used. Says what is missing."""
    _text(x, "channel", "name", "hypothesis", "reason", "changing", "basis", "predicted", "prediction_basis", "format")
    g, held = _groups(x.get("groups")), x.get("held_constant")
    if held is not None and not (isinstance(held, list) and all(isinstance(h, str) for h in held)):
        raise OpportunityError("'held_constant' must be a list of words")
    n, need, drop = len(g["first"]) * len(g["second"]), x.get("ahead_if"), x.get("dropped_if")
    if any(isinstance(v, bool) or not isinstance(v, int) for v in (need, drop)):
        raise OpportunityError("it does not say how many pairs count as ahead (ahead_if) and as dropped (dropped_if)")
    if not n >= need > n / 2 >= drop >= 0:
        raise OpportunityError(f"with {n} pairs, 'ahead' must be more than half of them and 'dropped' half or fewer")
    for k, least in (("name", 3), ("hypothesis", 10), ("reason", 10), ("changing", 3), ("basis", 5)):
        if len((x.get(k) or "").strip()) < least:
            raise OpportunityError(f"it does not say enough under '{k}'")
    return g


def check_suggested_lesson(x) -> dict:
    _text(x, "channel", "statement", "factor", "kind", "scope")
    d, t = x.get("detail") or {}, x.get("trials") or []
    if not isinstance(d, dict) or not isinstance(d.get("alternatives") or [], list) or not all(isinstance(a, str) for a in d.get("alternatives") or []):
        raise OpportunityError("'detail' must be an object, with 'alternatives' as a list of sentences")
    if not isinstance(t, list) or not all(isinstance(i, str) for i in t):
        raise OpportunityError("'trials' must be a list of test ids")
    _text(d, "format", "sample", "use", "recheck_by", "recheck_how")
    return d


def _have(conn) -> dict:
    """The file lines already made into records: {line id: (table, id)}."""
    out = {r["l"]: ("trial", r["id"]) for r in conn.execute("select id, evidence_sources->0->>'line_id' as l from trial where evidence_sources->0 ? 'line_id'").fetchall()}
    return out | {r["l"]: ("lesson", r["id"]) for r in conn.execute("select id, detail->>'line_id' as l from lesson_card where detail ? 'line_id'").fetchall()}


def suggested(conn, channel_id=None, problems: list | None = None) -> dict:
    """Trials and lessons Claude wrote that are not records yet."""
    problems = problems if problems is not None else []
    have, names = _have(conn), {r["name"].lower(): r["id"] for r in conn.execute("select id, name from channel").fetchall()}
    out = {}
    for k in ("trials", "lessons"):
        seen, out[k] = set(), []
        for x in lines(f"{k}.jsonl", problems):
            cid = names.get(str(x.get("channel") or "").lower())
            if cid is not None and str(x["id"]) not in have and str(x["id"]) not in seen and channel_id in (None, cid):
                try:
                    (check_trial if k == "trials" else check_suggested_lesson)(x)
                except ValueError as e:
                    problems.append(f"The {'test' if k == 'trials' else 'lesson'} {x['id']} cannot be used: {e}")
                    seen.add(str(x["id"]))
                    continue
            if str(x["id"]) in have or str(x["id"]) in seen or cid is None or channel_id is not None and cid != channel_id:
                if cid is None and channel_id is None:
                    problems.append(f"{x['id']} in {k}.jsonl names no channel of yours.")
                continue
            seen.add(str(x["id"]))
            out[k].append({**x, "channel_id": cid, "sha": _sha(x)})
    return out


def _line(conn, kind, line_id, sha) -> dict:
    x = next((x for x in suggested(conn)[kind] if str(x["id"]) == line_id), None)
    if x is None:
        raise OpportunityError("that suggestion is no longer in the file, or it was already used")
    if x["sha"] != sha:
        raise OpportunityError("the suggestion changed since you opened the page. Reload and read it again")
    return x


def start_trial(conn, line_id: str, sha: str, *, actor) -> uuid.UUID:
    """The owner takes up a suggested test: registered, approved and started in one press, each step on record under his name."""
    from .opportunity import trials as T
    x = _line(conn, "trials", line_id, sha)
    g, need, drop = check_trial(x), x["ahead_if"], x["dropped_if"]
    known = [s for s in [*g["first"], *g["second"]] if (p := for_slug(conn, x["channel_id"], s)) and diagnosis.stage(conn, p["id"])[1] >= 7]
    if known:
        raise OpportunityError("part of the answer is already in the figures, so its marks could have been chosen to fit. A test has to be started before any of its videos has a week of results."
                               f" Already past that: {', '.join(known)}")
    basis = str(x.get("basis") or "")
    tid = T.create(conn, actor=actor, name=str(x.get("name") or "")[:160], hypothesis=str(x.get("hypothesis") or ""), reason=str(x.get("reason") or ""), changing=str(x.get("changing") or ""),
                   held_constant=[str(h) for h in x.get("held_constant") or []], channel_id=x["channel_id"], packaging={"groups": g},
                   success={"metric": T.PAIRS, "op": ">=", "value": need, "basis": basis}, failure={"metric": T.PAIRS, "op": "<=", "value": drop, "basis": basis},
                   min_observations=len(g["first"]) + len(g["second"]), observation_days=g["day"], start_condition="the videos are uploaded by a person", end_condition=f"every video has {g['day']} settled days",
                   predicted_outcome=x.get("predicted") if x.get("predicted") in ("success", "failure") else "unknown", prediction_basis=str(x.get("prediction_basis") or basis),
                   evidence_sources=[{"file": "trials.jsonl", "line_id": str(x["id"]), "line_sha": x["sha"], "format": x.get("format")}])
    T.submit(conn, tid, actor=actor, note="from Claude's suggestion")
    T.approve(conn, tid, actor=actor)
    T.start(conn, tid, actor=actor)
    return tid


def add_lesson(conn, line_id: str, sha: str, *, actor) -> uuid.UUID:
    """The owner takes a suggested lesson in for review. It guides nothing until he has approved it and put it to use."""
    from .opportunity import lessons as L
    x = _line(conn, "lessons", line_id, sha)
    have, ids = _have(conn), []
    for t in x.get("trials") or []:
        if have.get(str(t), ("", None))[0] != "trial":
            raise OpportunityError(f"it rests on the test {t}, which was never started here")
        ids.append(have[str(t)][1])
    lid = L.propose(conn, actor=actor, statement=str(x.get("statement") or ""), factor=x.get("factor"), kind=x.get("kind"), scope=x.get("scope") or "this_channel", trial_ids=ids, channel_id=x["channel_id"],
                    detail={**(x.get("detail") or {}), "line_id": str(x["id"])})
    L.submit(conn, lid, actor=actor, note="from Claude's suggestion")
    return lid


# -- back to Claude's runs -----------------------------------------------------------------------------

def titles_of(conn, channel_id, slugs) -> dict:
    """The planned title of each video named by its folder, where the plan has one."""
    return {r["slug"]: r["title"] for r in conn.execute("select slug, title from planned_slot where channel_id = %s and slug = any(%s) order by publish_at", (channel_id, list(slugs))).fetchall()}


def export(conn, problems=()) -> bool:
    """Write what the next build should know to episodes/_control/learning.json: the lessons in use, the last diagnoses, the record. Our own
    figures only. Written when something changed."""
    from .maker import places
    from .opportunity import lessons as L
    if not places.control().is_dir():
        return False
    body = {"about": "Written by CreatorOS for Claude's runs. Do not edit. 'lessons' are the only ones the owner put to use and that are not out of date. A diagnosis says where to look first; it proves no cause.",
            "prediction_problems": list(problems), "channels": {}}
    for c in conn.execute("select id, name from channel order by name").fetchall():
        dx = []
        for p in conn.execute("select id, title, yt_video_id, production from publication where channel_id = %s and yt_video_id is not null and published_at is not null order by published_at desc limit 20", (c["id"],)).fetchall():
            k = diagnosis.kept(conn, p["id"])
            if k:
                dx.append({"video": p["title"], "yt_video_id": p["yt_video_id"], "slug": (p["production"] or {}).get("slug"), **{f: k[0].get(f) for f in ("day", "code", "why", "sample", "compared", "change_first", "review_on", "wrong_if")}})
        r = record(conn, c["id"])
        body["channels"][c["name"]] = {
            "lessons": [{"statement": x["statement"], "scope": x["scope"], "kind": x["kind"], "confidence": x["confidence"], **{f: (x["detail"] or {}).get(f) for f in ("format", "sample", "alternatives", "use", "recheck_by")}}
                        for x in L.adopted_for(conn, c["id"])],
            "diagnoses": dx, "predictions": {f: r[f] for f in ("in_range", "ranges", "right", "sides", "word", "why")},
            "tests": [{"name": t["name"], "status": t["status"], "outcome": t["outcome"], "groups": (t["packaging"] or {}).get("groups"), "line_id": ((t["evidence_sources"] or [{}])[0] or {}).get("line_id")}
                      for t in conn.execute("select name, status, outcome, packaging, evidence_sources from trial where channel_id = %s order by created_at desc limit 20", (c["id"],)).fetchall()]}
    f = places.control() / "learning.json"
    body = json.loads(json.dumps(body, default=str))
    if {k: v for k, v in places.read(f).items() if k != "written_at"} == body:
        return False
    places.write(f, {**body, "written_at": clock.now().isoformat(timespec="seconds")})
    return True
