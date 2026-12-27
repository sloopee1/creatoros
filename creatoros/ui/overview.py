"""The two overviews: Morning (all channels together) and one channel's own. Both answer where am I, how do things stand,
and what should happen next, from the same board as every other page."""
from __future__ import annotations

import datetime as dt

from .. import board, clock, control, morning, postplan
from . import charts as CH, components as U, parts as P
from .components import Raw, badge, button, callout, card, e, kv, link, num, section, status, table, time_rel
from .identity_block import identity_block

SHOWN = 6


def _soon(its):
    return [i for i in its if i["risk"] and i["timing"] in ("today", "upcoming") and i["phase"] not in ("ready", "uploaded")]


def todos(conn, me, b, *, channel=None) -> list[str]:
    """What needs him now, most urgent first. Each one comes from a record or a file and says what to press."""
    from .web import attention
    from ..opportunity.common import visible_channels
    its, out, one = b["items"], [], channel is not None
    if not one:
        for tone, ic, title, detail, href, label in attention(conn, visible_channels(conn, ("person", str(me["user_id"])))):
            act = button(label, size="sm", onclick="document.querySelector('.top [aria-label^=Notifications]').click()") if href == "#bell" else button(label, href=href, size="sm")
            out.append(P.todo(tone, ic, title, detail, act))
    for i in its:
        if i["timing"] == "overdue":
            ask = P.uploaded_button(i, "primary") + button("It did not", href=i["url"], size="sm") if i["phase"] == "ready" else button("Give it a new time", href=i["url"], size="sm")
            out.append(P.todo("bad", "clock", Raw(f"Did {link(i['url'], i['title'])} go out?") if i["phase"] == "ready" else Raw(f"{link(i['url'], i['title'])} missed its time"),
                              f"{i['channel']['name']}. Its time was {clock.at(i['at'])}.", ask, i["channel"]))
    for i in its:
        if i["phase"] == "stuck" and i["timing"] in ("today", "upcoming"):
            out.append(P.todo("bad", "octagon-alert", Raw(f"{link(i['url'], i['title'])}: {e(i['word'][:1].lower() + i['word'][1:])}"), f"{i['hold']} {i['next']}", button("Open", href=i["url"], size="sm"), i["channel"]))
        elif i["risk"] and i["risk"][0] == "Late" and i["timing"] in ("today", "upcoming"):
            out.append(P.todo("bad", "clock", Raw(f"{link(i['url'], i['title'])} is not finished"), f"{i['channel']['name']}. It goes out {clock.at(i['at'])}, in under 24 hours. {'Claude is building it now.' if i['phase'] == 'making' else i['next']}",
                              button("Give it a new time", href=i["url"], size="sm"), i["channel"]))
    missing, due = {}, []                                      # uploads, and the channels they need first, by when they go out
    for i in its:
        if i["phase"] == "ready" and not i["linked"]:
            missing.setdefault(i["channel"]["id"], []).append(i)
    for v in missing.values():
        c = v[0]["channel"]
        due.append((v[0]["at"], 0, P.todo("warn", "tv", f"Create the YouTube channel for {c['name']}", f"{len(v)} finished video{'s are' if len(v) != 1 else ' is'} waiting and CreatorOS knows no YouTube channel for it. First time out: {clock.at(v[0]['at'])}."
                          " The name, description and pictures are in “3 New channels” in your start folder.", button("See its videos", href=P.area_href("videos", c["id"]), size="sm"), c)))
    ready = [i for i in its if i["phase"] == "ready" and i["timing"] in ("today", "upcoming")]
    for i in ready[:3]:
        due.append((i["at"], 1, P.todo("ok", "send", Raw(f"Upload {link(i['url'], i['title'])}"), f"{i['channel']['name']}. Goes out {clock.at(i['at'])}, {clock.near(clock.today(i['at']))}.", button("Get the upload pack", href=i["url"], size="sm", kind="primary"), i["channel"])))
    out += [x for *_, x in sorted(due, key=lambda d: d[:2])]
    if len(ready) > 3:
        out.append(P.todo("ok", "send", f"{len(ready) - 3} more finished videos to upload", "Soonest first on the Videos page.", button("Show them", href=P.area_href("videos", channel) + "?state=ready", size="sm")))
    if not one and not b["ruled"]["voice_allowed"]:
        out.append(P.todo("warn", "mic", "CreatorOS may not voice videos by itself yet", "It uses credits you already paid for, so it needs your word once. Never a new charge.", button("See the switch", href="/#switches", size="sm")))
    return out


def _todo_card(rows, nothing) -> str:
    if not rows:
        return callout("Nothing needs you right now", nothing, tone="ok")
    more = f'<details class="fold in"><summary>Show {len(rows) - SHOWN} more</summary><ul class="needs">{"".join(rows[SHOWN:])}</ul></details>' if len(rows) > SHOWN else ""
    return card(Raw(f'<ul class="needs">{"".join(rows[:SHOWN])}</ul>{more}'), title="What needs you", ic="list-checks", flush=True, sub=f"{len(rows)} thing{'s' if len(rows) != 1 else ''}")


def _views(conn, c) -> str:
    from .web import channel_views
    vals, days, sample, has = channel_views(conn, c["id"])
    if not has:
        return '<span class="meta">No YouTube figures yet</span>'
    last = max(d for v, d in zip(vals, days) if v is not None)
    return f'<span class="meta"><b class="num">{sum(v for v in vals if v is not None):,.0f}</b> views in 28 days, counted up to {last:%-d %b}{" (sample)" if sample else ""}</span>'


def channel_card(conn, c, its, monday, paused=False) -> str:
    w, nw = board.week(c, its, monday), board.week(c, its, monday + dt.timedelta(days=7))
    nxt = next((i for i in its if i["channel"]["id"] == c["id"] and i["timing"] in ("today", "upcoming") and i["phase"] != "uploaded"), None)
    k = c["look"]
    return Raw(f'<a class="card ch-card" href="{P.area_href("home", c["id"])}" style="--g:{k["ground"]};--a:{k["accent"]}"><div class="cch"><span class="ch-mark" aria-hidden="true">{e(c["name"][:1])}</span><b>{e(c["name"])}</b>{badge("Paused", "warn") if paused else ""}</div>'
               f'<div class="ccb"><div class="row spread">{P.pips(w)}{badge(w["word"], w["tone"])}</div><p class="wk"><b>This week:</b> {e(P.counted(w))}</p><p class="wk"><b>Next week:</b> {e(P.counted(nw))}</p>'
               f'<p class="wk nx">{f"<b>Next out:</b> {e(nxt["title"])}, {clock.at(nxt["at"])}" if nxt else "Nothing is planned next"}</p>{_views(conn, c)}</div></a>')


def _facts(b) -> str:
    """The files the page rests on, when one of them could not be read."""
    out = "".join(callout("Not read", p, tone="bad") for p in b["problems"])
    return out + ("" if b["plan"] else callout("The posting plan file is missing", "Nothing below can be trusted to be complete until episodes/_plan/plan.json is back.", tone="bad"))


def _downloads_paused(conn) -> str:
    """' until Mon 28 Dec, 11:00' while the clip fetcher says it is paused, else ''. From its own last report."""
    from ..acquisition import health
    d = health.downloader(conn)
    if not d or not d.get("paused"):
        return ""
    try:
        t = dt.datetime.fromisoformat(str(d["paused_until"]).replace("Z", "+00:00"))
        return f" until {clock.at(t)}" if t > clock.now() else ""
    except (KeyError, ValueError):
        return " for now"


def _since():
    return clock.start_of(clock.week_start(clock.today()) - dt.timedelta(days=14))


def morning_page(conn, me) -> str:
    control.take_answers(conn)
    b = board.items(conn, me, start=_since())
    now, its, chans = clock.local(b["now"]), b["items"], board.channels(conn, me["user_id"])
    monday, live = clock.week_start(now.date()), [i for i in its if i["timing"] in ("today", "upcoming")]
    ready, soon, late = [i for i in live if i["phase"] == "ready"], _soon(its), [i for i in its if i["timing"] == "overdue"]
    bits = [f"{len(ready)} finished and waiting for you to upload" if ready else "nothing is waiting to be uploaded"]
    if late:
        bits.append(f"{len(late)} overdue")
    if soon:
        bits.append(f"{len(soon)} still to make in the next {morning.DAYS} days")
    lede = ", ".join(bits)
    out = U.header("Morning", eyebrow=f"{now:%A %-d %B, %H:%M} {clock.place()}", lede=lede[:1].upper() + lede[1:] + ".", actions=button("Open the calendar", ic="calendar", href="/calendar")) + _facts(b)
    if not its:
        out += U.empty("No videos are planned", "Claude's Sunday research fills the plan, and the videos appear here by themselves.", ic="calendar")
    out += _todo_card(todos(conn, me, b), "No video is overdue, stuck or waiting to be uploaded, and nothing in CreatorOS asks for a decision.")
    out += section("Your channels", Raw(f'<div class="grid g4 ch-cards">{"".join(channel_card(conn, c, its, monday, not b["ruled"]["making"] or c["name"] in b["ruled"]["paused_channels"]) for c in chans)}</div>') if chans else U.empty("No channels you can reach", "An owner grants access to channels.", ic="tv"),
                   sub=f"This week is {clock.span(monday, monday + dt.timedelta(days=6))}. Press a channel to open it.")
    doing = [i for i in live if i["phase"] in ("making", "check")]
    if doing:
        out += section("Being made now", card(P.video_list(doing), flush=True))
    if soon or any(i["at"] < b["now"] + dt.timedelta(days=morning.DAYS) for i in live):      # with nothing planned there is nothing to call finished
        out += section(f"Still to make in the next {morning.DAYS} days", card(P.video_list(soon) if soon else U.empty("Nothing is at risk", f"Every planned video in the next {morning.DAYS} days is finished and checked.", ic="circle-check", compact=True), flush=True),
                       sub=f"Not ready yet. The next run is {control.next_run()}." if soon else None)
    if any(i["phase"] == "topic" and "clip" in i["slot"]["footage"].lower() + i["hold"].lower() for i in live) and (until := _downloads_paused(conn)):
        out += callout("Clip downloads are paused" + until, "YouTube asked the clip fetcher to stop for a while. Videos that wait for clips wait for this. It carries on by itself; you do nothing.", tone="info", ic="folder-open")
    out += control.asked_section(conn, me)
    return Raw(out + '<div class="section"></div>' + control.switches(conn, b["ruled"], b["maker"]))


def channel_page(conn, me, c) -> str:
    """One channel: how it stands, what it needs, what is next. Not a copy of the Morning page."""
    b = board.items(conn, me, channel=c["id"], start=_since())
    its, now, monday = b["items"], b["ruled"], clock.week_start(clock.today())
    w, nw = board.week(c, its, monday), board.week(c, its, monday + dt.timedelta(days=7))
    ident = ((c["profile"] or {}).get("creatoros") or {}).get("identity") or {}
    k = c["look"]
    out = (f'<header class="ch-hero" style="--g:{k["ground"]};--a:{k["accent"]}"><span class="ch-mark lg" aria-hidden="true">{e(c["name"][:1])}</span><div class="grow"><h1>{e(c["name"])}</h1>'
           f'<p>{e(ident.get("one_line") or "No fixed identity is saved for this channel yet.")}</p></div><div class="row">{badge("Paused", "warn") if c["name"] in now["paused_channels"] or not now["making"] else ""}'
           f'{badge("On YouTube", "ok") if morning.linked(conn, c) else badge("No YouTube channel on record", "warn")}{control.pause_button(U, now, c, size="sm")}</div></header>') + _facts(b)
    out += _todo_card(todos(conn, me, b, channel=c["id"]), "Nothing on this channel is overdue, stuck or waiting to be uploaded.")

    def wk(x, name):
        words = P.counted(x)
        return card(Raw(f'<div class="row spread">{P.pips(x)}{badge(x["word"], x["tone"])}</div><p style="margin:10px 0 0">{e(words[:1].upper() + words[1:])}.</p>'), title=name, ic="calendar", sub=clock.span(x["monday"], x["monday"] + dt.timedelta(days=6)))
    # what slows it down, counted, not guessed
    live = [i for i in its if i["timing"] in ("today", "upcoming")]
    slow = []
    if n := sum(i["phase"] == "stuck" for i in live):
        slow.append(f"{n} video{'s are' if n != 1 else ' is'} stuck")
    if n := sum("Clips:" in (i["hold"] or "") for i in live if i["phase"] == "topic"):
        slow.append(f"{n} video{'s wait' if n != 1 else ' waits'} for clips")
    if n := sum(i["phase"] == "open" for i in live):
        slow.append(f"{n} slot{'s have' if n != 1 else ' has'} no topic")
    if tp := postplan.template_problem(conn, c["id"]):
        slow.append(tp)
    out += '<div class="section"></div>' + U.grid(wk(w, "This week"), wk(nw, "Next week"), card(Raw(f'<ul class="plain">{"".join(f"<li>{e(x[:1].upper() + x[1:])}.</li>" for x in slow)}</ul>') if slow else Raw("Nothing holds this channel up."),
                                                                                                title="What slows it down", ic="triangle-alert" if slow else "circle-check"), cols=3)
    out += section("Coming up", card(P.video_list(live[:5], channel=False), flush=True) if live else card(U.empty("Nothing is planned", "Claude's Sunday research fills the plan.", ic="calendar", compact=True)),
                   actions=link(P.area_href("videos", c["id"]), "All videos") + link(P.area_href("calendar", c["id"]), "Calendar"))
    renders = conn.execute("select id, title, status, created_at from production where channel_id = %s and status in ('running', 'held') order by created_at desc limit 5", (c["id"],)).fetchall()
    if renders:
        out += section("The production engine is working on", card(table(["Render", "State", "Started"], [[link(f"/review/{r['id']}", r["title"]), status(r["status"]), time_rel(r["created_at"])] for r in renders]), flush=True))
    return Raw(out + _results(conn, c) + control.asked_section(conn, me, c["id"]))


def _results(conn, c) -> str:
    """Published videos and views, only from what YouTube reported for this channel."""
    from .. import launch
    from .web import channel_views
    vals, labels, sample, has = channel_views(conn, c["id"], 28)
    pubs = launch.live_views(conn, c["id"])[:5]
    rows = [[Raw(f"<b>{e(x['title'])}</b>"), clock.at(x["published_at"]), num(x["views"]) if x["views"] is not None else "Not read yet", f"{x['change_24h']:+,}" if x["change_24h"] is not None else "Not known"] for x in pubs]
    if not rows and not has:
        return section("Results", card(U.empty("No results yet", "Nothing from this channel is on YouTube as far as CreatorOS knows. Figures appear once the channel exists, is connected and has a video out.", ic="chart-line", compact=True)))
    chart = CH.line([{"name": "Views", "values": vals, "slot": 1}], [f"{d:%-d %b}" for d in labels], unit=" views", title=f"Daily views for {c['name']}, last 28 days", empty_title="No daily figures yet", empty_body="YouTube reports 2 to 3 days behind.")
    return section("Results", U.grid(card(table(["Published", "When", "Views now", "Last 24 hours"], rows, numeric=(2, 3)), title="On YouTube", ic="film", flush=True),
                                     card(chart, title="Views, last 28 days", ic="chart-line", sub="sample data" if sample else "from YouTube, 2 to 3 days behind"), cols=2), actions=link(P.area_href("analytics", c["id"]), "Analytics"))


MODES = {"assisted": "You approve each step", "supervised": "Runs by itself, within limits", "restricted": "Runs only under a consent you gave", "manual": "By hand only"}


def channel_settings(conn, me, c) -> str:
    """Everything that belongs to this one channel: who it is, its target, its connection, its mode and limits."""
    from .. import auth, policy
    from ..autonomy import runs as R
    s, owner = (c["profile"] or {}).get("creatoros") or {}, me["role"] == "owner"
    grants = conn.execute("select distinct on (access) access, status, last_ok_at, last_error from youtube_grant where channel_id = %s order by access, created_at desc", (c["id"],)).fetchall()
    lim, mode = R.limits(conn, c["id"]), policy._mode(conn, c["id"], "production.start")
    target = button("Change", size="sm", act="/api/v1/targets", body={"channel_id": str(c["id"])}, done="Saved", form={"title": f"Uploads a week on {c['name']}", "body": "For planning only. An update of CreatorOS sets it back to the number in the fixed identity.",
                    "fields": [{"name": "uploads_per_week", "label": "Uploads a week", "type": "number", "value": str(c["target"])}]}) if owner else ""
    people = [p for p in conn.execute("select u.id, u.display_name, u.email, m.role from membership m join user_account u on u.id = m.user_id where m.revoked_at is null order by m.role, u.email").fetchall() if auth.may_reach_channel(conn, p["id"], c["id"])]
    facts = kv([("Uploads a week", Raw(f"{c['target']} {target}")), ("Voice tempo", s.get("tempo") or "Not set"), ("Who starts work", Raw(f"{e(MODES.get(mode, mode))}. {link('/autonomy', 'Automation')}")),
                ("Limits", f"{lim['max_active_runs']} supervised run at a time, {lim['max_jobs_per_day']} jobs a day, stops after {lim['failure_budget_per_day']} failures a day"),
                ("YouTube channel", c["youtube_channel_id"] or "None on record")])
    words = {"read": "Read figures", "publish": "Publish (locked)"}
    con = table(["Connection", "State", "Last worked", "Last problem"], [[words.get(g["access"], g["access"]), status(g["status"]), time_rel(g["last_ok_at"]), g["last_error"] or ""] for g in grants],
                empty_state=U.empty("Not connected to YouTube", "Without a connection CreatorOS shows no figures for this channel. You connect it on its Analytics page.", ic="unplug", compact=True,
                                    actions=button("Open Analytics", href=P.area_href("analytics", c["id"]), size="sm")))
    return Raw(U.header("Channel settings", lede=f"These belong to {c['name']} only. Settings for the whole of CreatorOS are under Shared, System.")
               + U.grid(card(facts, title="How it runs", ic="settings"), card(con, title="YouTube connection", ic="link", flush=True), cols=2)
               + (identity_block(c["name"], c["profile"]) or callout("No fixed identity", "This channel has no saved identity yet.", tone="info"))
               + section("Who can work here", card(table(["Person", "Role"], [[p["display_name"] or p["email"], badge(p["role"], "info" if p["role"] == "owner" else "idle", ic="user")] for p in people]), flush=True)))


