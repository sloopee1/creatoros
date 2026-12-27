"""Ideas: what could be made next, for every channel or one.

Four things that must never look alike:
    idea            a title that could be made. No date, nobody works on it
    approved idea   an idea the owner said yes to, through the approval record
    planned video   a slot in the live plan, whatever its topic came from. It belongs to the calendar and the Videos page
    being made      a planned video somebody is building

An order between ideas comes from people comparing two of them. Without comparisons no idea is called strongest; the order
Claude's research put them in is shown and named as that."""
from __future__ import annotations

import datetime as dt
import re
import uuid

from .. import auth, board, clock
from ..planning import compare, ideas as I
from . import parts as P
from .components import Raw, badge, button, callout, card, e, empty, header, icon, kv, link, section, steps, table, time_rel

STATE = {"inbox": ("Idea", "idle"), "researching": ("Being researched", "info"), "ready": ("Ready to approve", "info"), "shortlisted": ("Shortlisted", "info"),
         "approved": ("Approved idea", "ok"), "planned": ("Approved, with a date", "ok"), "in_production": ("Being made", "info"), "published": ("Published", "ok"),
         "rejected": ("Turned down", "idle"), "archived": ("Put away", "idle")}
FILTERS = (("open", "To choose from"), ("plan", "Already in the plan"), ("approved", "Approved"), ("compared", "Compared"), ("away", "Turned down or put away"))


def _key(t) -> str:
    """A title without the show's name after the bar and without punctuation, so the same idea is recognised in the plan."""
    return re.sub(r"[^a-z0-9]+", " ", (t or "").split("|")[0].lower()).strip()


SMALL = set("a an the and or of to in on for is are was were be it its he she they his her their all along how why what who if would could should did does do not than then you i more most just only really ever".split())


def _words(t) -> set:
    return {w for w in _key(t).split() if w not in SMALL and len(w) > 2}


def _like(r, items):
    """A planned video on the same channel whose title shares most of its telling words. Said as a likeness, never as a fact."""
    a = _words(r["working_title"])
    for i in items:
        b = _words(i["title"])
        if i["channel"]["id"] == r["channel_id"] and i["phase"] != "open" and len(a & b) >= 3 and len(a & b) / min(len(a), len(b)) >= .75:
            return i
    return None


def gather(conn, me, channel=None) -> dict:
    chans = {c["id"]: c for c in board.channels(conn, me["user_id"]) if channel in (None, c["id"], str(c["id"]))}
    planned = board.items(conn, me, channel=channel, start=clock.now() - dt.timedelta(days=60))
    by_title = {(i["channel"]["id"], _key(t)): i for i in planned["items"] for t in (i["title"], (i["x"]["pack"] or {}).get("title")) if t}
    out = {(p["channel_id"], _key(p["title"])) for p in conn.execute("select channel_id, title from publication where published_at is not null").fetchall()}
    seen = {x for r in conn.execute("select idea_a, idea_b from comparison where judge_kind = 'person'").fetchall() for x in (r["idea_a"], r["idea_b"])}
    asked = {r["words"].removeprefix("Use this idea: "): r for r in conn.execute("select * from control_request where action = 'refuse_topic' and status in ('open', 'working') and words like 'Use this idea: %%'").fetchall()}
    got, homeless = [], []
    for r in conn.execute("select * from idea order by created_at, id").fetchall():
        if r["channel_id"] is None and channel is None:
            homeless.append(r)
        if r["channel_id"] not in chans:
            continue
        k = (r["channel_id"], _key(r["working_title"]))
        m = re.match(r"Research order #(\d+)", r["description"] or "")
        ev = I.evidence_status(conn, r["id"])
        got.append({**r, "channel": chans[r["channel_id"]], "slot": by_title.get(k), "out": k in out, "order": int(m.group(1)) if m else None,
                    "when": (re.search(r"When: (.+)", r["description"] or "") or [None, ""])[1], "evidence": ev, "compared": r["id"] in seen, "asked": asked.get(" ".join(r["working_title"].split())), "like": _like(r, planned["items"]) if k not in by_title else None,
                    "researched": bool(m) or ev["evidence_backed"] or r["status"] in ("ready", "shortlisted", "approved", "planned", "in_production", "published")})
    return {"ideas": got, "homeless": homeless, "channels": list(chans.values()), "planned": planned}


def bucket(i) -> str:
    if i["status"] in ("rejected", "archived"):
        return "away"
    return "plan" if i["slot"] or i["out"] or i["status"] in ("planned", "in_production", "published") else "open"


def research(i) -> str:
    return (badge("Researched", "ok", title="Claude looked into this one") if i["researched"] else badge("Not researched yet", "warn"))


def use_button(i, slots, *, size="sm", kind="") -> str:
    """Ask Claude to use this idea. It goes through the same request as "Another topic" on a video's page."""
    if not slots:
        return ""
    return button("Use this one", size=size, kind=kind, act="/api/v1/control", body={"action": "refuse_topic", "words": f"Use this idea: {i['working_title']}"}, form={
        "title": "Which slot should it go in?", "body": f"“{i['working_title']}”. Claude checks the topic and changes the plan at its next run.", "confirmLabel": "Ask for it",
        "fields": [{"name": "slot_id", "label": "Slot", "type": "select", "options": [[s["id"], f"{clock.at(s['at'])}: {s['title']}"] for s in slots]}]})


def free_slots(planned, cid) -> list[dict]:
    """Slots of this channel an idea could still go into: nothing is made for them yet. The ones without a topic first."""
    got = [i for i in planned["items"] if i["channel"]["id"] == cid and i["timing"] in ("upcoming", "today") and i["phase"] in ("open", "topic")]
    return sorted(got, key=lambda i: (i["phase"] != "open", i["at"]))


def idea_row(i, slots, *, channel=False) -> str:
    b = bucket(i)
    if b == "plan":
        s = i["slot"]
        right = P.state(s) if s else badge("On YouTube" if i["out"] else STATE[i["status"]][0], "ok" if i["out"] else STATE[i["status"]][1])
        act = button("Open the video", href=s["url"], size="sm") if s else ""
        extra = f"In the plan for {clock.at(s['at'])}." if s else ""
    else:
        right = badge(*STATE[i["status"]]) if i["status"] != "inbox" else ""
        act = use_button(i, slots) if b == "open" else ""
        extra = f"Looks like “{i['like']['title']}”, planned for {clock.day(i['like']['at'])}." if i["like"] else ""
        if i["asked"]:
            right += badge(f"Asked for {clock.day(dt.datetime.fromisoformat(i['asked']['target']['slot']))}", "info", ic="hand")
            act = button("Take back", size="sm", act=f"/api/v1/control/{i['asked']['id']}/take-back") if i["asked"]["status"] == "open" else ""
    facts = f'{P.tag(i["channel"]) if channel else ""}<span>{e(" ".join(x for x in (extra, i["viewer_interest"]) if x))}</span>'
    return Raw(f'<li class="vrow idea"><div class="vwhat">{link(f"/ideas/{i["id"]}", i["working_title"], cls="vt")}<div class="meta">{facts}</div></div>'
               f'<div class="vstate">{research(i) if b == "open" else ""}{badge("Compared", "info", ic="scale") if i["compared"] else ""}{right}</div><div class="vact">{act}</div></li>')


def _ranked(conn, c) -> str:
    """The order from comparisons for one channel, only when there are any."""
    rk = compare.ranking(conn, c["id"])
    if not rk["ranked"]:
        return ""
    rows = [[r["position"], link(f"/ideas/{r['idea']}", r["title"]), "Too few comparisons to say" if r["under_compared"] else f"{r['plausible_positions'][0]} to {r['plausible_positions'][1]}" if r["plausible_positions"][0] != r["plausible_positions"][1] else str(r["plausible_positions"][0]),
             "" if r["under_compared"] else r["vs_next"] or "last", r["comparisons"]] for r in rk["ranked"]]
    more = "".join(callout("These judgements disagree", ", ".join(x["ideas"]) + ": " + x["detail"] + ".", tone="warn") for x in rk["conflicts"])
    return card(table(["Place", "Idea", "Could really be", "Against the next one", "Times compared"], rows, numeric=(4,)), title=f"{'First comparisons' if all(r['under_compared'] for r in rk['ranked']) else 'Strongest'} on {c['name']}", ic="scale", flush=True,
                sub="your judgements, not a measurement. An idea needs three comparisons before its place means much") + more


def page(conn, me, *, show="open", channel=None) -> str:
    g, base = gather(conn, me, channel), P.area_href("ideas", channel)
    n = {k: 0 for k, _ in FILTERS}
    taken = {i["slot"]["id"] for i in g["ideas"] if i["slot"]}
    direct = [v for v in g["planned"]["items"] if v["phase"] != "open" and v["id"] not in taken]          # topics Claude put straight into the plan
    n["plan"] = len(direct)
    for i in g["ideas"]:
        n[bucket(i)] += 1
        n["approved"] += i["status"] == "approved"
        n["compared"] += i["compared"]
    show = show if show in n else "open"
    chans = [(str(c["id"]), c["name"]) for c in g["channels"]]
    new = button("Add an idea", ic="plus", kind="primary", act="/api/v1/ideas", done="Idea added", form={
        "title": "Add an idea", "body": "A title and why somebody would watch it. It gets no date and nobody starts on it yet.",
        "fields": [{"name": "working_title", "label": "Title", "min": 1}, {"name": "viewer_interest", "label": "Why somebody would click", "required": False}]
        + [{"name": "channel_id", "label": "Channel", "type": "select", "options": chans}], }) if chans else ""
    up = [i for i in g["planned"]["items"] if i["timing"] in ("upcoming", "today")]
    opens = [i for i in up if i["phase"] == "open"]
    chosen = len(up) - len(opens)
    out = header("Ideas", lede="Titles that could be made. An idea has no date. Once it is in the plan it is a video, and you find it under Videos and on the Calendar.",
                 actions=(button("Compare two ideas", ic="scale", href=f"{base}/compare" if channel else "/ideas/compare") if n["open"] > 1 else "") + new)
    # what the plan still needs
    if opens:
        per = {}
        for o in opens:
            per.setdefault(o["channel"]["id"], []).append(o)
        words = "; ".join(f"{v[0]['channel']['name']}: " + ", ".join(clock.day(o["at"]) for o in v) for v in per.values())
        out += callout(f"{len(opens)} slot{'s' if len(opens) != 1 else ''} in the plan {'have' if len(opens) != 1 else 'has'} no topic yet",
                       f"{words}. Claude picks one before each slot. Want to choose yourself? Press “Use this one” beside an idea.", tone="info", ic="lightbulb")
    elif up:
        out += callout("Every slot in the plan has a topic", f"{chosen} upcoming videos. These ideas are for later.", tone="ok")
    out += ('<div class="toolbar"><nav class="chips" aria-label="Show">' + "".join(f'<a href="{base}?show={k}"{' aria-current="true"' if k == show else ""}>{e(lab)} <b>{n[k]}</b></a>' for k, lab in FILTERS if n[k] or k == show)
            + f'</nav><label class="filter"><span class="sr-only">Find an idea</span>{icon("filter", 15)}<input class="input sm" type="search" placeholder="Find an idea" data-filter-list="#ideas li.vrow"></label></div>')
    pick = {"open": lambda i: bucket(i) == "open", "plan": lambda i: bucket(i) == "plan", "away": lambda i: bucket(i) == "away", "approved": lambda i: i["status"] == "approved", "compared": lambda i: i["compared"]}[show]
    body = ""
    for c in g["channels"]:
        mine = [i for i in g["ideas"] if i["channel"]["id"] == c["id"] and pick(i)]
        ranked = _ranked(conn, c) if show in ("open", "compared") else ""
        put = [v for v in direct if v["channel"]["id"] == c["id"]] if show == "plan" else []
        if not mine and not ranked and not put:
            continue
        mine.sort(key=lambda i: (i["order"] is None, i["order"] or 0, i["created_at"]) if show != "plan" else (i["slot"] is None, i["slot"]["at"].timestamp() if i["slot"] else 0, 0))
        slots = free_slots(g["planned"], c["id"])
        top, rest = (mine, []) if channel or len(mine) <= 4 else (mine[:3], mine[3:])
        rows = "".join(idea_row(i, slots) for i in top)
        more = f'<details class="fold in"><summary>Show {len(rest)} more</summary><ul class="vlist">{"".join(idea_row(i, slots) for i in rest)}</ul></details>' if rest else ""
        sub = ("" if show != "open" else "In the order of the comparisons above, where there are any." if ranked else "Nobody has compared these, so none is called strongest. They are in the order Claude's research put them.")
        if put:
            sub = "Claude's research chose most of these. They are videos now."
            rows += "".join(P.video_row(v, channel=False) for v in put)
        body += section(Raw(f'{P.mark(c)} {e(c["name"])}'), ranked + (card(Raw(f'<ul class="vlist">{rows}</ul>{more}'), flush=True) if mine or put else ""), sub=sub)
    if g["homeless"] and show == "open":
        body += section("No channel chosen", card(table(["Idea", "Added"], [[link(f"/ideas/{r['id']}", r["working_title"]), time_rel(r["created_at"])] for r in g["homeless"]]), flush=True),
                        sub="These belong to no channel, so they show on none.")
    if not body:
        body = card(empty({"open": "No ideas waiting", "plan": "None of these ideas is in the plan yet", "approved": "No approved ideas", "compared": "Nothing compared yet", "away": "Nothing turned down"}[show],
                          {"open": "Add one, or wait: Claude's Sunday research chooses topics straight into the plan.", "compared": "Compare two ideas on the same channel and the order appears here."}.get(show, "Ideas appear here once that is true of them."), ic="lightbulb"))
    return Raw(out + f'<div id="ideas">{body}</div>' + _lessons(conn, g))


def _lessons(conn, g) -> str:
    ls = conn.execute("select l.statement, l.strength, e.channel_id, c.name from lesson l join experiment e on e.id = l.experiment_id left join channel c on c.id = e.channel_id order by l.created_at desc limit 50").fetchall()
    ok = {c["id"] for c in g["channels"]}
    rows = [[x["statement"], x["name"] or "this video only", x["strength"].replace("_", " ")] for x in ls if x["channel_id"] in ok or x["channel_id"] is None]
    return section("Lessons from real results", card(table(["Lesson", "Channel", "Rests on"], rows), flush=True)) if rows else ""


def one(conn, me, iid) -> tuple[str, dict] | None:
    """One idea: where it stands, why, and what can be done with it."""
    try:
        i = I.get(conn, uuid.UUID(str(iid)))
    except ValueError:                                       # not an id, or not there
        return None
    if i["channel_id"] and not auth.may_reach_channel(conn, str(me["user_id"]), i["channel_id"]):
        return None
    g = gather(conn, me, i["channel_id"])
    x = next((y for y in g["ideas"] if y["id"] == i["id"]), None)
    c = x["channel"] if x else None
    s = x["slot"] if x else None
    b = bucket(x) if x else ("away" if i["status"] in ("rejected", "archived") else "open")
    at = {"rejected": 0, "archived": 0}.get(i["status"], 0)
    if i["status"] in ("approved", "planned", "in_production", "published"):
        at = 1
    if b == "plan":
        at = 4 if (x["out"] or (s and s["phase"] == "uploaded")) else 3 if s and s["phase"] in ("making", "check", "ready", "stuck") else 2
    names = ["Idea", "Approved idea", "Planned video", "Being made", "Uploaded"]
    skipped = at > 1 and i["status"] not in ("approved", "planned", "in_production", "published")
    bar = steps([(n, "done" if k < at or (k == at and at == 4) else "here" if k == at else "todo", "Claude put it straight in the plan" if k == 1 and skipped else None) for k, n in enumerate(names)])
    slots, can = free_slots(g["planned"], i["channel_id"]) if i["channel_id"] else [], []
    api, st = f"/api/v1/ideas/{i['id']}/status", i["status"]

    def row(label, text, btn):
        can.append(f'<div class="swrow"><div class="grow"><b>{e(label)}</b><div class="meta">{e(text)}</div></div>{btn}</div>')
    if s:
        row("It is a planned video now", f"For {clock.at(s['at'])}.", button("Open the video", href=s["url"], kind="primary"))
    if x and x["asked"]:
        row("You asked Claude to use it", f"For the slot on {clock.at(dt.datetime.fromisoformat(x['asked']['target']['slot']))}. Claude checks the topic at its next run.",
            button("Take back", act=f"/api/v1/control/{x['asked']['id']}/take-back") if x["asked"]["status"] == "open" else "")
    elif b == "open" and slots:
        row("Make it a video", "Claude checks the topic and puts it in the slot you choose, at its next run. This is all you need for the plan.", use_button(i, slots, size="", kind="primary"))
    if b == "open" and me["role"] == "owner":
        why = "Only needed to make it with CreatorOS's own production engine. It gives no date and starts nothing."
        if st in ("inbox", "researching"):
            row("Approve it for the production engine", why + " First step of two.", button("Ready to approve", act=api, body={"status": "ready"}, done="Marked as ready"))
        elif st in ("ready", "shortlisted"):
            row("Approve it for the production engine", why, button("Approve this idea", ic="circle-check", act=f"/api/v1/approvals/idea/{i['id']}", body={"decision": "approved"}, done="Approved",
                confirm={"title": "Approve this idea?", "body": "It is recorded as your decision. It gets no date and nothing is made or uploaded by this.", "confirmLabel": "Approve"})
                + (button("Not ready after all", act=api, body={"status": "researching"}, done="Taken back") if st == "ready" else ""))
    if b == "open" and st in ("inbox", "researching", "ready", "shortlisted"):
        row("I do not want it", "It is kept, and you can bring it back.", button("Turn it down", act=api, body={"status": "rejected"}, done="Turned down", confirm={"title": "Turn this idea down?", "body": "It is kept, and you can bring it back.", "confirmLabel": "Turn it down"}))
    if st in ("rejected", "archived"):
        row("Bring it back", "It joins the other ideas again.", button("Bring it back", act=api, body={"status": "inbox"}, done="It is an idea again"))
    ev = x["evidence"] if x else I.evidence_status(conn, i["id"])
    pairs = [("Channel", P.tag(c) if c else "None chosen"), ("Why", i["viewer_interest"] or "No reason is written down"), ("Researched", (f"Yes. Number {x['order']} in the order Claude's research gave this channel" if x["order"] else "Yes") if x and x["researched"] else "Not yet"),
             ("Best time, from the research", x["when"] if x and x["when"] else None), ("In the plan", Raw(f'{link(s["url"], clock.at(s["at"]))} {P.state(s)}') if s else "Yes, and it is on YouTube" if x and x["out"] else "No"),
             ("Looks like", Raw(f'{link(x["like"]["url"], x["like"]["title"])}, planned for {clock.at(x["like"]["at"])}') if x and x["like"] else None),
             ("Compared", "Yes" if x and x["compared"] else "Not yet, so it has no place in a ranking"), ("Added", time_rel(i["created_at"]))]
    out = header(i["working_title"], eyebrow="Idea", badges=badge(*STATE[st]) if b != "plan" else (P.state(s) if s else "")) + card(bar) + '<div class="section"></div>' + card(kv(pairs), title="About this idea", ic="lightbulb")
    if can:
        out += section("What you can do", card(Raw("".join(can))))
    if ev["claims"]:
        out += section("What it rests on", card(table(["Claim", "Backed by a checked source"], [[r["statement"], badge("Yes", "ok") if r["supported"] else badge("Not yet", "warn")] for r in ev["claims"]]), flush=True))
    words = {"created": "Added", "edited": "Changed", "status": "Moved on", "claim": "Claim added", "evidence": "Source added", "approval": "Decision"}
    hist = [[clock.at(h["created_at"]), words.get(h["kind"], h["kind"]), " to ".join(STATE.get((h[k] or {}).get("status"), ("",))[0] for k in ("before", "after") if h[k] and (h[k] or {}).get("status") in STATE) or h["note"]] for h in I.history(conn, i["id"])]
    out += f'<details class="fold"><summary>History <span class="count">{len(hist)}</span></summary>{card(table(["When", "What", "Detail"], hist), flush=True)}</details>'
    return Raw(out), i


def pair(conn, me, channel=None) -> tuple[dict, dict] | None:
    """The two ideas to compare next: same channel, still to choose from, seen together least and compared least."""
    g = gather(conn, me, channel)
    done, count = set(), {}
    for r in conn.execute("select idea_a, idea_b from comparison where judge_kind = 'person'").fetchall():
        done.add(frozenset((r["idea_a"], r["idea_b"])))
        for x in (r["idea_a"], r["idea_b"]):
            count[x] = count.get(x, 0) + 1
    best = None
    for c in g["channels"]:
        mine = [i for i in g["ideas"] if i["channel"]["id"] == c["id"] and bucket(i) == "open"]
        for a, x in enumerate(mine):
            for y in mine[a + 1:]:
                k = (count.get(x["id"], 0) + count.get(y["id"], 0), (x["order"] or 99) + (y["order"] or 99))
                if frozenset((x["id"], y["id"])) not in done and (best is None or k < best[0]):
                    best = (k, x, y)
    return best[1:] if best else None


def compare_page(conn, me, channel=None) -> str:
    out = header("Which would you rather make?", eyebrow="Compare two ideas", lede="Two ideas from the same channel. Your choices, with a reason, are the only thing the order of strongest ideas is built from. Skip it whenever you like.",
                 actions=button("Back to ideas", href=P.area_href("ideas", channel)))
    p = pair(conn, me, channel)
    if p is None:
        return Raw(out + card(empty("Nothing left to compare", "Every pair on this channel has been compared, or there are fewer than two ideas.", ic="scale")))
    a, b = p

    def side(i, outcome, name):
        return card(Raw(f'<p>{e(i["viewer_interest"] or "No reason is written down.")}</p><div class="row">{research(i)}</div>'
                        f'<div style="margin-top:14px">{button("This one", kind="primary", act="/api/v1/compare", body={"a": str(a["id"]), "b": str(b["id"]), "outcome": outcome}, done="Kept", form={"title": "Why this one?", "body": i["working_title"], "confirmLabel": "Keep my choice", "fields": [{"name": "reasoning", "label": "In a few words", "type": "textarea", "min": 10, "error": "At least ten characters"}]})}</div>'),
                    title=i["working_title"], level=2, sub=name)
    tie = button("Too close to call", act="/api/v1/compare", body={"a": str(a["id"]), "b": str(b["id"]), "outcome": "tie"}, done="Kept",
                 form={"title": "What makes it a tie?", "confirmLabel": "Keep it", "fields": [{"name": "reasoning", "label": "In a few words", "type": "textarea", "min": 10, "error": "At least ten characters"}]})
    return Raw(out + f'<p>{P.tag(a["channel"])}</p><div class="grid g2">{side(a, "a", "")}{side(b, "b", "")}</div><div class="row" style="margin-top:16px;justify-content:center">{tie}</div>')
