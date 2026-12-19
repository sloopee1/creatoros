"""Publish packages: exactly what goes to YouTube for one render, validated, versioned and never edited.

Limits checked against YouTube's video resource page (read 19 Dec 2026): title 1-100 characters, description up
to 5,000, neither may contain < or >; tags total 500 characters (a space between tags counts, a tag with spaces
counts two more for quotes); localizations are keyed by BCP-47 code and need a default language; publishAt only on
a private video, and a past time would publish at once, so CreatorOS demands a future time with an explicit zone.

Disclosure values come only from the Phase 5 decisions; an unresolved decision blocks the package.
Credits the rights record requires must appear in the description.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import re
from zoneinfo import ZoneInfo

from psycopg.types.json import Jsonb

from .. import audit
from ..review import common as C
from ..review import disclosure as D
from ..review import rights

LANG = re.compile(r"^[a-z]{2,3}(-[A-Za-z0-9]{2,8})*$")
MIN_LEAD = dt.timedelta(minutes=15)
MARKER_RESERVE = 20                       # room left in the 500-character tag budget for the job's marker tag
VISIBILITY = ("private", "unlisted", "public", "scheduled")


class PackageError(ValueError):
    pass


def tag_chars(tags) -> int:
    return sum(len(t) + (2 if " " in t else 0) for t in tags) + max(0, len(tags) - 1)


def disclosure_values(conn, prod_id) -> dict:
    """Map the Phase 5 decisions to YouTube's fields. Raises if any needed decision is missing."""
    rows = D.latest(conn, prod_id)
    if not rows:
        raise PackageError("disclosure has not been assessed for this render (Phase 5)")
    out = {"decisions": {}, "credits": []}
    for r in rows:
        need = r["assessment"] in ("required", "uncertain")
        if need and r["decision"] is None:
            raise PackageError(f"disclosure decision missing: {r['category'].replace('_', ' ')} ({r['assessment']})")
        say = (r["decision"] == "disclose") if r["decision"] else False
        out["decisions"][r["category"]] = {"assessment_id": str(r["id"]), "assessment": r["assessment"],
                                           "decision": r["decision"] or "not_required", "disclose": say}
    out["containsSyntheticMedia"] = out["decisions"].get("altered_or_synthetic", {}).get("disclose", False)
    out["hasPaidProductPlacement"] = out["decisions"].get("paid_promotion", {}).get("disclose", False)
    if out["decisions"].get("third_party_content", {}).get("disclose"):
        out["credits"] = [o["credit"] for o in rights.compliance(conn, None, None, prod_id)["obligations"] if o.get("credit")]
    return out


def _thumbnail(conn, prod_id):
    idea = C.idea_for(conn, prod_id)
    if idea is None:
        raise PackageError("this render is not linked to an idea, so it has no approved thumbnail")
    th = conn.execute("select * from thumbnail_variant where idea_id = %s and status = 'approved' order by created_at desc"
                      " limit 1", (idea["id"],)).fetchone()
    if th is None:
        raise PackageError("no approved thumbnail")
    return th


def check_thumbnail_file(data: bytes) -> dict:
    """YouTube's thumbnails.set page: JPEG or PNG, at most 50 MiB, at least 4 bytes. CreatorOS also needs 16:9 and
    at least 640 pixels wide (YouTube Studio's guidance for custom thumbnails)."""
    from PIL import Image
    if len(data) < 4 or len(data) > 50 * 1024 * 1024:
        raise PackageError(f"thumbnail is {len(data)} bytes; YouTube accepts 4 bytes to 50 MiB")
    im = Image.open(io.BytesIO(data))
    if im.format not in ("PNG", "JPEG"):
        raise PackageError(f"thumbnail is {im.format}; YouTube accepts PNG or JPEG")
    w, h = im.size
    if w < 640 or abs(w / h - 16 / 9) > 0.02:
        raise PackageError(f"thumbnail is {w}x{h}; it needs 16:9 and at least 640 pixels wide")
    return {"format": im.format, "size": [w, h], "bytes": len(data), "mime": "image/png" if im.format == "PNG" else "image/jpeg"}


def parse_srt(text: str, duration: float | None = None) -> list[dict]:
    """Validate SubRip captions: numbered cues, valid times, each ends after it starts, in order, inside the video."""
    def t(s):
        m = re.fullmatch(r"(\d\d):(\d\d):(\d\d)[,.](\d{3})", s.strip())
        if not m:
            raise PackageError(f"bad caption time '{s}'")
        h, mi, se, ms = map(int, m.groups())
        return h * 3600 + mi * 60 + se + ms / 1000
    cues, last = [], -1.0
    for block in re.split(r"\n\s*\n", text.strip()):
        lines = [l for l in block.splitlines() if l.strip()]
        if len(lines) < 3 or "-->" not in lines[1]:
            raise PackageError(f"caption cue {len(cues) + 1} is not in SubRip form")
        a, b = (t(x) for x in lines[1].split("-->"))
        if b <= a:
            raise PackageError(f"caption cue {len(cues) + 1} ends before it starts")
        if a < last - 1e-6:
            raise PackageError(f"caption cue {len(cues) + 1} starts before the previous one")
        if duration is not None and b > duration + 0.5:
            raise PackageError(f"caption cue {len(cues) + 1} runs past the end of the video ({b:.2f} s > {duration:.2f} s)")
        cues.append({"start": a, "end": b, "text": " ".join(lines[2:])})
        last = a
    if not cues:
        raise PackageError("the caption file has no cues")
    return cues


def _when(visibility, publish_at, tz) -> dt.datetime | None:
    if visibility != "scheduled":
        if publish_at:
            raise PackageError("only a scheduled video has a publication time")
        return None
    if not publish_at:
        raise PackageError("a scheduled video needs a publication time")
    if isinstance(publish_at, str):
        try:
            publish_at = dt.datetime.fromisoformat(publish_at)
        except ValueError:
            raise PackageError(f"'{publish_at}' is not an ISO 8601 time") from None
    if publish_at.tzinfo is None:
        raise PackageError("the publication time needs a time zone (for example +11:00); a bare time is ambiguous")
    try:
        ZoneInfo(tz)
    except Exception:
        raise PackageError(f"unknown time zone {tz!r}") from None
    if publish_at < dt.datetime.now(dt.timezone.utc) + MIN_LEAD:
        raise PackageError("the publication time must be at least 15 minutes ahead; YouTube publishes a past time at once")
    if publish_at > dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=365):
        raise PackageError("the publication time is more than a year ahead")
    return publish_at.astimezone(dt.timezone.utc)


def canonical(p: dict) -> dict:
    keys = ("production_id", "channel_id", "title", "description", "tags", "category_id", "default_language",
            "made_for_kids", "visibility", "publish_at", "playlist_yt_id", "thumbnail_sha256", "caption_artefact_id",
            "caption_language", "caption_name", "disclosure", "localizations")
    return {k: (str(p[k]) if isinstance(p.get(k), (dt.datetime,)) or k.endswith("_id") and p.get(k) is not None
                else p.get(k)) for k in keys}


def fingerprint(p: dict) -> str:
    return hashlib.sha256(json.dumps(canonical(p), sort_keys=True, default=str).encode()).hexdigest()


def create(conn, store, ws, prod_id, *, title, description, default_language, made_for_kids, visibility, actor,
           tags=(), publish_at=None, display_timezone="Australia/Sydney", playlist_yt_id=None, caption_language=None,
           caption_name="", translations=(), category_id="27") -> str:
    p = C.production(conn, prod_id)
    if p["status"] != "done":
        raise PackageError("the render has not finished")
    if p["channel_id"] is None:
        raise PackageError("the render has no channel")
    C.ask(conn, "publish.package.create", actor, channel_id=p["channel_id"], subject_id=str(prod_id))
    if visibility not in VISIBILITY:
        raise PackageError(f"visibility must be one of {', '.join(VISIBILITY)}")
    if not isinstance(made_for_kids, bool):
        raise PackageError("say whether the video is made for kids; CreatorOS never assumes it")
    if not LANG.match(default_language or ""):
        raise PackageError(f"'{default_language}' is not a language code such as en or en-AU")
    tags = [t.strip() for t in tags if t.strip()]
    if tag_chars(tags) > 500 - MARKER_RESERVE:
        raise PackageError(f"tags use {tag_chars(tags)} characters; the limit is 500 including CreatorOS's marker tag")
    if len(title) > 100 or not title.strip() or re.search(r"[<>]", title + description) or len(description) > 5000:
        raise PackageError("title must be 1-100 characters and description at most 5,000, neither with < or >")
    when = _when(visibility, publish_at, display_timezone)
    th = _thumbnail(conn, prod_id)
    check_thumbnail_file(C.read_bytes(store, ws, th["sha256"]))
    cap = C.artefact(conn, prod_id, "captions", "captions")
    if cap is not None:
        plan = C.plan(conn, store, ws, prod_id) or {}
        parse_srt(C.read_bytes(store, ws, cap["sha256"]).decode(), plan.get("duration"))
    disc = disclosure_values(conn, prod_id)
    missing = [c for c in disc["credits"] if c and c not in description]
    if missing:
        raise PackageError("the description must carry the required credit(s): " + "; ".join(missing))
    root = C.video_root(conn, prod_id)
    locs = {}
    for tid in translations:
        tr = conn.execute("select * from translation where id = %s", (tid,)).fetchone()
        if tr is None or tr["video_root_id"] != root:
            raise PackageError("a translation belongs to another video")
        if not conn.execute("select 1 from approval where subject_type = 'translation' and subject_id = %s and decision ="
                            " 'approved'", (tid,)).fetchone():
            raise PackageError(f"the {tr['language']} translation has not been reviewed and approved")
        if tr["language"] == default_language or tr["language"] in locs:
            raise PackageError(f"{tr['language']} is the default language or appears twice")
        locs[tr["language"]] = {"title": tr["title"], "description": tr["description"], "translation_id": str(tid)}
    row = {"production_id": prod_id, "channel_id": p["channel_id"], "title": title, "description": description,
           "tags": tags, "category_id": category_id, "default_language": default_language, "made_for_kids": made_for_kids,
           "visibility": visibility, "publish_at": when, "playlist_yt_id": playlist_yt_id, "thumbnail_sha256": th["sha256"],
           "caption_artefact_id": cap["id"] if cap else None,
           "caption_language": (caption_language or default_language) if cap else None, "caption_name": caption_name,
           "disclosure": disc, "localizations": locs}
    fp = fingerprint(row)
    v = conn.execute("select coalesce(max(version), 0) + 1 as v from publish_package where video_root_id = %s", (root,)).fetchone()["v"]
    conn.execute("update publish_package set status = 'superseded' where video_root_id = %s and status <> 'superseded'", (root,))
    pid = conn.execute(
        "insert into publish_package (workspace_id, production_id, video_root_id, channel_id, version, title, description, tags,"
        " category_id, default_language, made_for_kids, visibility, publish_at, display_timezone, playlist_yt_id, thumbnail_id,"
        " thumbnail_sha256, caption_artefact_id, caption_language, caption_name, disclosure, localizations, fingerprint,"
        " author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,"
        " %s, %s, %s, %s, %s, %s, %s) returning id",
        (prod_id, root, p["channel_id"], v, title, description, tags, category_id, default_language, made_for_kids, visibility,
         when, display_timezone, playlist_yt_id, th["id"], th["sha256"], row["caption_artefact_id"], row["caption_language"],
         caption_name, Jsonb(disc), Jsonb(locs), fp, *actor)).fetchone()["id"]
    audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action="publish.package_created", subject=str(pid),
                 detail={"render": str(prod_id), "version": v, "visibility": visibility, "fingerprint": fp[:16]})
    return str(pid)


def get(conn, pkg_id):
    r = conn.execute("select * from publish_package where id = %s", (pkg_id,)).fetchone()
    if r is None:
        raise PackageError("no such package")
    return r


def live_fingerprint(conn, pkg) -> tuple[str, list[str]]:
    """The package's fingerprint as the records stand now, and what (if anything) changed underneath it."""
    changed = []
    th = conn.execute("select status, sha256 from thumbnail_variant where id = %s", (pkg["thumbnail_id"],)).fetchone()
    if th is None or th["status"] != "approved" or th["sha256"] != pkg["thumbnail_sha256"]:
        changed.append("the approved thumbnail changed")
    try:
        disc = disclosure_values(conn, pkg["production_id"])
        if disc != pkg["disclosure"]:
            changed.append("a disclosure decision changed")
    except PackageError as e:
        changed.append(str(e))
    for lang, l in pkg["localizations"].items():
        tr = conn.execute("select * from translation where id = %s", (l["translation_id"],)).fetchone()
        ok = conn.execute("select decision from approval where subject_type = 'translation' and subject_id = %s order by"
                          " created_at desc limit 1", (l["translation_id"],)).fetchone()
        if tr is None or ok is None or ok["decision"] != "approved" or tr["title"] != l["title"]:
            changed.append(f"the {lang} translation changed or lost its approval")
    newer = conn.execute("select version from publish_package where video_root_id = %s and version > %s limit 1",
                         (pkg["video_root_id"], pkg["version"])).fetchone()
    if newer:
        changed.append(f"a newer version (v{newer['version']}) of this video's details exists")
    fp = fingerprint(dict(pkg))
    return (fp if not changed else "changed:" + fp), changed


def approve(conn, pkg_id, *, person, note=""):
    pkg = get(conn, pkg_id)
    if pkg["status"] != "draft":
        raise PackageError(f"only the current draft can be approved (this one is {pkg['status']})")
    d = C.ask(conn, "publish.package.approve", ("person", person), channel_id=pkg["channel_id"], subject_id=str(pkg_id))
    conn.execute("insert into approval (workspace_id, subject_type, subject_id, decision, note, detail, policy_decision_id,"
                 " author_kind, author_ref) values (app_workspace(), 'publish_package', %s, 'approved', %s, %s, %s, 'person', %s)",
                 (pkg_id, note, Jsonb({"fingerprint": pkg["fingerprint"]}), d.id, person))
    conn.execute("update publish_package set status = 'approved' where id = %s", (pkg_id,))
    audit.append(conn, actor_kind="person", actor_ref=person, action="publish.package_approved", subject=str(pkg_id),
                 detail={"fingerprint": pkg["fingerprint"][:16]})


def add_translation(conn, prod_id, language, title, description, *, actor, source="person") -> str:
    if not LANG.match(language):
        raise PackageError(f"'{language}' is not a language code")
    root = C.video_root(conn, prod_id)
    tid = conn.execute("insert into translation (workspace_id, video_root_id, language, title, description, source, author_kind,"
                       " author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s) returning id",
                       (root, language, title, description, source, *actor)).fetchone()["id"]
    audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action="publish.translation_added", subject=str(tid),
                 detail={"language": language, "source": source})
    return str(tid)


def approve_translation(conn, tid, *, person, note=""):
    tr = conn.execute("select * from translation where id = %s", (tid,)).fetchone()
    p = C.production(conn, tr["video_root_id"])
    d = C.ask(conn, "publish.translation.approve", ("person", person), channel_id=p["channel_id"], subject_id=str(tid))
    conn.execute("insert into approval (workspace_id, subject_type, subject_id, decision, note, policy_decision_id, author_kind,"
                 " author_ref) values (app_workspace(), 'translation', %s, 'approved', %s, %s, 'person', %s)",
                 (tid, note, d.id, person))
    audit.append(conn, actor_kind="person", actor_ref=person, action="publish.translation_approved", subject=str(tid),
                 detail={"language": tr["language"]})


def local_time(pkg) -> str | None:
    if pkg["publish_at"] is None:
        return None
    return pkg["publish_at"].astimezone(ZoneInfo(pkg["display_timezone"])).strftime(f"%a %d %b %Y, %I:%M %p ({pkg['display_timezone']})")


def youtube_body(pkg, marker: str) -> dict:
    """The video resource sent with videos.insert. Only fields the package carries; nothing invented."""
    status = {"privacyStatus": "private" if pkg["visibility"] == "scheduled" else pkg["visibility"],
              "selfDeclaredMadeForKids": pkg["made_for_kids"],
              "containsSyntheticMedia": bool(pkg["disclosure"]["containsSyntheticMedia"])}
    if pkg["publish_at"] is not None:
        status["publishAt"] = pkg["publish_at"].astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")
    body = {"snippet": {"title": pkg["title"], "description": pkg["description"], "tags": list(pkg["tags"]) + [marker],
                        "categoryId": pkg["category_id"], "defaultLanguage": pkg["default_language"]},
            "status": status,
            "paidProductPlacementDetails": {"hasPaidProductPlacement": bool(pkg["disclosure"]["hasPaidProductPlacement"])}}
    if pkg["localizations"]:
        body["localizations"] = {k: {"title": v["title"], "description": v["description"]} for k, v in pkg["localizations"].items()}
    return body
