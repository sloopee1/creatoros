"""What a video was said to do, what happened, where it was weak and who watched it; and the tests and lessons that come of it.
Blocks for pages that already exist: a video's own page, Analytics, and Experiments and lessons. Words and reasons, no marks."""
from __future__ import annotations

import datetime as dt
import logging

from .. import clock, diagnosis, learning, ledger
from ..opportunity import lessons as L
from . import components as U

log = logging.getLogger("creatoros.results")
RESULT = {"right": ("Came out right", "ok"), "wrong": ("Came out wrong", "bad"), "cannot tell": ("Cannot tell", "idle"), "waiting": ("Waiting for figures", "idle"),
          "a person must judge": ("Not something CreatorOS can check", "idle"), "not scored": ("Not scored", "idle")}
LESSON_KIND = {"confirmed": "Held in two or more tests", "tentative": "Seen in one test", "rejected_hypothesis": "Tried, and it failed", "context_observation": "Seen, not shown"}


def figure(metric: str, v) -> str:
    if v is None:
        return "unknown"
    return f"{v:.1%}" if metric == ledger.CTR else f"{v:,.0f}" + (" s" if metric == "averageViewDuration" else "")


def _said(r) -> str:
    if r["predicted"] is None:
        return "Unknown, and said so"
    return figure(r["metric"], r["predicted"]) + (f" ({figure(r['metric'], r['low'])} to {figure(r['metric'], r['high'])})" if r["low"] is not None else "")


def _happened(r) -> str:
    if r["actual"] is not None:
        return figure(r["metric"], r["actual"])
    why = r["status"].removeprefix("waiting: ")
    if why.startswith("horizon not reached until "):
        return "Not due until " + clock.at(dt.datetime.fromisoformat(why.removeprefix("horizon not reached until ")))
    why = ledger.plain(why)
    return why[:1].upper() + why[1:]


def _held(r):
    if not r["counts"]:
        return U.badge("Too late to count", "idle", title="Written down here after the video went out")
    if r["status"] != "measured" or r["within_range"] is None:
        return ""
    return U.badge("Inside the range", "ok") if r["within_range"] else U.badge("Outside the range", "warn")


def _safe(conn, fn, *a):
    """One video that cannot be read must not take a page down. Returns None then, and the log says why."""
    try:
        with conn.transaction():
            return fn(conn, *a)
    except Exception:  # noqa: BLE001
        log.exception("%s failed", fn.__name__)
        return None


def _block(conn, fn, *a) -> str:
    got = _safe(conn, fn, *a)
    return got if got is not None else U.callout("One part could not be shown", "The figures are kept. Claude has to look at this one.", tone="warn")


def said_card(conn, pub) -> str:
    """The locked prediction of one video beside what happened."""
    x = learning.said_and_happened(conn, pub["id"])
    if x is None:
        return ""
    line, j = x["line"], x["judged"]
    kv = []
    if x["locked_at"]:
        kv.append(("Locked", U.raw(f"{U.e(clock.at(x['locked_at']))}, by the database's own clock" + ("" if x["counts"] else ". After the video went out, so it is not scored"))))
    for k, name in (("promise", "What a stranger expects to get"), ("testing", "What this video tests"), ("wrong_if", "It is wrong if")):
        if line.get(k):
            kv.append((name, str(line[k])))
    ba = line.get("before_after")
    if isinstance(ba, list) and len(ba) == 2:
        kv.append(("Before and after", f"Before: {ba[0]}. After: {ba[1]}."))
    if j:
        w = RESULT[j["result"]]
        kv.append(("The comparison", U.raw(f"{U.e(j['said'])} {U.badge(*w)}" + (f'<div class="meta">{U.e(j["why"])}</div>' if j["why"] else ""))))
    pk = x["package"]
    if pk.get("thumbnails"):
        kv.append(("Thumbnails at that moment", ", ".join(t["name"] for t in pk["thumbnails"])))
    rows = [[f"{learning.WORDS.get(r['metric'], r['metric'])}, day {r['horizon_hours'] / 24:g}", _said(r), _happened(r), _held(r)] for r in x["rows"] if r["kind"] != "rule" or r["predicted"] is not None]
    basis = next((r["range_basis"] for r in x["rows"] if r["range_basis"] and r["kind"] == "model"), None)
    return U.section("Said before, happened after", U.card(U.raw(U.table(["Figure", "Said", "Happened", ""], rows, dense=True) + (f'<p class="meta">The range is: {U.e(basis)}.</p>' if basis else "") + (f'<div style="height:12px"></div>{U.kv(kv)}' if kv else ""))),
                     sub="Written before the video's time and never changed since.")


def diagnosis_card(d, *, title="What the figures say") -> str:
    if d is None:
        return ""
    if d["code"] == "WAIT_DATA":                     # nothing to read yet: one line, not a card of empty fields
        by = dt.date.fromisoformat(d["review_on"])
        return U.section(title, U.callout(d["title"], f"{d['why']} CreatorOS looks at it on {clock.day(by)}.", tone="info", ic="clock"))
    tone = "warn" if d["fix_allowed"] else "info"
    steps = U.table(["Step", "What the figures say", ""], [[s["step"], s["said"], s["verdict"][:1].upper() + s["verdict"][1:]] for s in d["steps"]], dense=True) if d["steps"] else ""
    try:
        review = clock.day(dt.date.fromisoformat(d["review_on"]))
    except ValueError:
        review = d["review_on"]
    kv = [("Change first", d["change_first"]), ("It could also be", U.raw('<ul class="plain">' + "".join(f"<li>{U.e(r)}.</li>" for r in d["rivals"]) + "</ul>")), ("Proved wrong by", d["wrong_if"]), ("Look again on", review),
          ("Rests on", f"{d['sample'] or 'nothing yet'}, set beside {d['compared']} other video{'s' if d['compared'] != 1 else ''}"), ("Read this in Studio", "; ".join(d["studio"]))]
    notes = "".join(f'<p class="meta">{U.e(n)}</p>' for n in d["notes"])
    return U.section(title, U.card(U.raw(U.callout(d["title"], d["why"], tone=tone, ic="search") + U.kv(kv) + notes + (f'<details class="fold"><summary>Step by step</summary>{steps}</details>' if steps else ""))),
                     sub="The first step that was clearly weak against this channel's own videos, if any was. It says where to look, not why.")


def sources_card(conn, vid) -> str:
    """Who sent the viewers. Other channels' videos are shown as an ID and a link, with nothing about them."""
    s = learning.sources(conn, vid)
    if not s["rows"]:
        return ""
    total = sum(r["views"] for r in s["rows"])
    rows = [[r["name"], U.num(r["views"]), f"{r['views'] / total:.0%}", "Not given" if r["minutes"] is None else "Too few views" if r["views"] < 20 else f"{r['minutes']:.1f}"] for r in s["rows"]]
    out = U.table(["Source", "Views", "Share", "Minutes per view"], rows, numeric=(1, 2, 3), dense=True)
    if s["senders"]:
        sug = next((r["views"] for r in s["rows"] if r["source"] == "RELATED_VIDEO"), 0) or sum(x["views"] for x in s["senders"])
        out += '<p style="margin:14px 0 6px"><b>Videos that sent Suggested viewers</b></p>' + U.table(["Video", "Views from it", "Share of Suggested"], [
            [U.raw(f'<a href="https://www.youtube.com/watch?v={U.e(x["id"])}" target="_blank" rel="noopener noreferrer">{U.e(x["id"])}</a>'), U.num(x["views"]), f"{min(1, x['views'] / sug):.0%}"] for x in s["senders"][:5]], numeric=(1, 2), dense=True)
    elif any(r["source"] == "RELATED_VIDEO" for r in s["rows"]):
        out += '<p class="meta">Which videos sent the Suggested viewers is not here yet. The next fetch asks for it.</p>'
    return U.section("Who sent the viewers", U.card(U.raw(f'<div class="tidy nums">{out}</div>')), sub=f"From YouTube, whole life of the video up to {clock.day(s['to'])}. Compare minutes within one source only: people from Suggested and people from Home watch differently.")


def checker_card(verdicts: dict) -> str:
    """The blind read and the pairs that Claude's checker wrote about the title and thumbnail."""
    v = verdicts.get("package")
    got = [str(f) for f in (v or {}).get("findings") or [] if isinstance(f, str) and f.lower().startswith(("blind read", "pair"))]
    if not got:
        return ""
    return U.section("What a reader saw who knew nothing", U.card(U.raw('<ul class="plain">' + "".join(f"<li>{U.e(f)}</li>" for f in got) + "</ul>")), sub="From the title and the small thumbnail alone.")


def for_video(conn, channel_id, slug, verdicts=None) -> str:
    """Everything above for a video's own page. Empty when nothing is known."""
    p = learning.for_slug(conn, channel_id, slug)
    out = checker_card(verdicts or {})
    if p is None:
        return out
    out += _block(conn, said_card, p)
    if p["yt_video_id"]:
        out += _block(conn, latest, p) + _block(conn, sources_card, p["yt_video_id"])
    return out


def latest(conn, p) -> str:
    """The last look on record; without one, how it stands today."""
    k = diagnosis.kept(conn, p["id"])
    return diagnosis_card(k[0] if k else diagnosis.diagnose(conn, p["id"]), title=f"What the figures say: the day-{k[0]['day']} look" if k and k[0]["day"] else "What the figures say")


def each_video(conn, pubs) -> str:
    """One fold for each published video, for Analytics."""
    out = ""
    for p in pubs:
        k = diagnosis.kept(conn, p["id"])
        d = k[0] if k else _safe(conn, diagnosis.diagnose, p["id"]) or {"title": "Cannot be read", "fix_allowed": False}
        out += (f'<details class="fold"><summary>{U.e(p["title"])} {U.badge(d["title"], "warn" if d["fix_allowed"] else "idle")}</summary><div class="stack">'
                f'{_block(conn, latest, p)}{_block(conn, said_card, p)}{_block(conn, sources_card, p["yt_video_id"])}</div></details>')
    return out


# -- experiments and lessons ----------------------------------------------------------------------------

def _act(label, action, body, **kw):
    return U.button(label, act=f"/api/v1/opportunity/{action}", body=body, size="sm", **kw)


def predictions(conn, channel_id) -> str:
    """Every predicted video of a channel: said, happened, and what became of its one comparison."""
    pubs = conn.execute("select p.* from publication p where channel_id = %s and exists (select 1 from prediction q where q.publication_id = p.id and q.kind <> 'rule') order by coalesce(p.published_at, p.created_at) desc limit 40", (channel_id,)).fetchall()
    rows = []
    for p in pubs:
        x = _safe(conn, learning.said_and_happened, p["id"])
        if not x or isinstance(x, str):
            rows.append([p["title"], "Cannot be read", "", "Claude has to look at this one"])
            continue
        r = next((r for r in x["rows"] if r["kind"] != "rule"), None)
        j = x["judged"]
        rows.append([U.raw(f'<b>{U.e(p["title"])}</b><div class="meta">{"Out " + U.e(clock.at(p["published_at"])) if p["published_at"] else "Not seen on YouTube yet"}</div>'),
                     f"{learning.WORDS.get(r['metric'], r['metric'])}, day {r['horizon_hours'] / 24:g}: {_said(r)}", U.raw(f"{U.e(_happened(r))} {_held(r)}"),
                     U.raw(f'{U.e(j["said"])}<div>{U.badge(*RESULT[j["result"]])}</div><div class="meta">{U.e(j["why"])}</div>') if j else "None made"])
    rec = _safe(conn, learning.record, channel_id) or {"word": "The record could not be worked out", "why": "One prediction cannot be read. Claude has to look at it.", "ranges": 0, "in_range": 0}
    head = U.callout(rec["word"], f"{rec['why']} Of {rec['ranges']} measured range{'s' if rec['ranges'] != 1 else ''}, {rec['in_range']} held.", tone="info", ic="target") if rows else ""
    connected = conn.execute("select 1 from youtube_grant where channel_id = %s and access = 'read' and status = 'active'", (channel_id,)).fetchone()
    if rows and not connected:
        head += U.callout("This channel is not connected to YouTube", "Its predictions are locked, but CreatorOS cannot see what happened until you connect it, read-only, under Channels and connections.", tone="warn")
    return head + U.card(U.raw('<div class="tidy said">' + U.table(["Video", "Said before", "Happened", "The one comparison"], rows, empty_state=U.empty("No predictions yet", "Claude writes one for each video before its time. CreatorOS locks it here.", ic="target", compact=True)) + "</div>"), flush=True)


def matching(conn, channel_id) -> str:
    out = ""
    for p in _safe(conn, learning.unmatched, channel_id) or []:
        btn = _act("Say which one", "publication.match", {"planned_id": str(p["id"])}, form={"title": "Which upload is it?", "body": f"Predicted as \"{p['title']}\".", "confirmLabel": "That is the one",
              "fields": [{"name": "upload_id", "label": "The upload", "type": "select", "options": [[str(u["id"]), f"{u['title']} ({clock.at(u['published_at'])})"] for u in p["could"]]}]}) if p["could"] else ""
        out += U.callout(f"Needs matching: {p['title']}", ("No upload on this channel has exactly this title, so CreatorOS does not guess." if p["could"] else "Its time has passed and no upload with this title has been seen.")
                         + (f" It was planned for {clock.at(p['at'])}." if p["at"] else ""), tone="warn", actions=btn)
    return out


def lesson(conn, x, *, channel_names) -> str:
    """One lesson with every field, and the one thing to do with it next."""
    d, lid, st, old = x["detail"] or {}, {"lesson_id": str(x["id"])}, x["status"], L.out_of_date(x)
    acts = ""
    if st == "proposed":
        acts = _act("Take it in for review", "lesson.submit", lid)
    elif st == "in_review":
        seen = conn.execute("select 1 from lesson_event where lesson_id = %s and kind = 'evidence_reviewed'", (x["id"],)).fetchone()
        acts = (_act("Approve it", "lesson.decide", {**lid, "decision": "approved"}, kind="primary") if seen else
                _act("I checked the evidence", "lesson.review", lid, form={"title": "What did you check?", "body": "Approving comes after this.", "fields": [{"name": "note", "label": "In your own words", "type": "textarea", "min": 10}]}))
        acts += _act("Reject it", "lesson.decide", {**lid, "decision": "rejected"}, kind="ghost")
    elif st == "approved":
        acts = _act("Put it to use", "lesson.adopt", lid, kind="primary")
    if st == "adopted" and d.get("recheck_by"):
        acts = _act("It still holds", "lesson.recheck", lid, kind="primary" if old else "", form={"title": "You looked at it again?", "body": f"It then counts for another {L.RECHECK_DAYS} days.", "fields": [{"name": "note", "label": "What you looked at", "type": "textarea", "min": 10}]})
    if st in ("approved", "adopted"):
        acts += _act("Stop using it", "lesson.retire", lid, kind="ghost", form={"title": "Why does it no longer hold?", "fields": [{"name": "note", "label": "What goes against it", "type": "textarea", "min": 10}]})
    word = {"adopted": ("Out of date, not used", "warn") if old else ("In use", "ok"), "approved": ("Approved, not in use", "idle"), "proposed": ("Suggested", "idle"), "in_review": ("Waiting for you", "warn"),
            "rejected": ("Rejected", "idle"), "retired": ("No longer used", "idle")}[st]
    ev = "; ".join(str(e.get("interpretation") or e.get("statement") or "") for e in x["evidence"] or []) or "None on record"
    alts = d.get("alternatives") or []
    kv = [("Evidence", ev), ("Holds for", channel_names.get(x["channel_id"], "Every channel") if x["scope"] != "workspace" else "Every channel"), ("Kind of video", d.get("format") or "Not recorded"), ("Sample", d.get("sample") or "Not recorded"),
          ("Confidence", f"{x['confidence'].capitalize()}. {LESSON_KIND[x['kind']]}, from {len(x['trial_ids']) + len(x['legacy_lesson_ids'])} test{'s' if len(x['trial_ids']) + len(x['legacy_lesson_ids']) != 1 else ''}"),
          ("It could also be", U.raw('<ul class="plain">' + "".join(f"<li>{U.e(a)}</li>" for a in alts) + "</ul>") if alts else "Not recorded"), ("What the next video does", d.get("use") or "Not recorded"), ("Written", clock.at(x["created_at"])),
          ("Check again by", f"{clock.day(dt.date.fromisoformat(d['recheck_by']))}. {d.get('recheck_how') or ''}" if d.get("recheck_by") else "No date. It was written before one was asked for")]
    return (f'<details class="fold"{" open" if st in ("in_review", "approved") else ""}><summary>{U.e(x["statement"])} {U.badge(*word)}</summary><div class="stack">{U.kv(kv)}'
            f'{f"<div class=row>{acts}</div>" if acts else ""}</div></details>')


def suggestions(conn, channel_id=None, names=None) -> str:
    """Tests and lessons Claude wrote that wait for the owner."""
    problems = []
    s, out = learning.suggested(conn, channel_id, problems), ""
    for t in s["trials"]:
        g = learning.check_trial(t)
        tt = learning.titles_of(conn, t["channel_id"], [*g["first"], *g["second"]])
        n = len(g["first"]) * len(g["second"])
        kv = [("Question", str(t.get("hypothesis") or "")), ("Changes", str(t.get("changing") or "")), ("Stays the same", "; ".join(map(str, t.get("held_constant") or [])) or "Not said"), (g["first_name"], "; ".join(tt.get(x, x) for x in g["first"])), (g["second_name"], "; ".join(tt.get(x, x) for x in g["second"])),
              ("Measured on", learning.said_measure(g)), ("Counts as ahead", f"{t.get('ahead_if')} or more of {n} pairs"), ("Idea is dropped", f"{t.get('dropped_if')} or fewer of {n} pairs"), ("Why these marks", str(t.get("basis") or "Not said"))]
        out += U.card(U.raw(U.kv(kv)), title=str(t.get("name") or t["id"]), ic="flask-conical", sub=(names or {}).get(t["channel_id"]),
                      actions=_act("Start this test", "trial.start_suggested", {"line_id": str(t["id"]), "sha": t["sha"]}, kind="primary", confirm={"title": "Start this test?", "body": "It fixes the videos and the marks now, so the result cannot be bent later. Nothing changes on YouTube."}))
    for x in s["lessons"]:
        d = x.get("detail") or {}
        kv = [("Rests on", ", ".join(map(str, x.get("trials") or [])) or "No test, so it cannot be used"), ("Sample", str(d.get("sample") or "Not said")), ("It could also be", "; ".join(map(str, d.get("alternatives") or [])) or "Not said"), ("What the next video would do", str(d.get("use") or "Not said"))]
        out += U.card(U.raw(U.kv(kv)), title=str(x.get("statement") or x["id"]), ic="lightbulb", sub=(names or {}).get(x["channel_id"]), actions=_act("Take it in for review", "lesson.add_suggested", {"line_id": str(x["id"]), "sha": x["sha"]}))
    if out:
        out = U.section("Suggested by Claude", U.raw(f'<div class="stack">{out}</div>'), sub="Nothing here counts until you press the button.")
    return out + "".join(U.callout("Not read", p, tone="warn") for p in problems)


def files_note(conn, channel=None) -> str:
    """Predictions that came too late or could not be used. For Claude to put right."""
    got = learning.sync(conn)
    late = [x for x in got["late"] if channel is None or str(x["channel"] or "").lower() == channel.lower()]
    out = ""
    if late:
        out += f'<details class="fold"><summary>Too late to count <span class="count">{len(late)}</span></summary>' + U.card(U.table(["Video", "Why"], [[x["title"] or x["id"], x["why"]] for x in late]), flush=True) + "</details>"
    return out + "".join(U.callout("Not read", p, tone="warn") for p in got["problems"])
