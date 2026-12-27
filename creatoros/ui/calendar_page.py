"""The calendar: what goes out when, for every channel or one. Week, month and list, all from the live plan.

It shows a plan. Entries YouTube really has are marked as such, and nothing on the page uploads or schedules anything."""
from __future__ import annotations

import datetime as dt

from .. import board, clock
from . import parts as P
from .components import Raw, badge, button, callout, card, e, empty, header, icon

VIEWS = (("week", "Week"), ("month", "Month"), ("list", "List"))


def _date(s) -> dt.date | None:
    try:
        return dt.date.fromisoformat(s) if s else None
    except ValueError:
        return None


def paused(b, c) -> bool:
    return not b["ruled"]["making"] or c["name"] in b["ruled"]["paused_channels"]


def entry(i, small=False) -> str:
    """One planned video on a day, in its channel's colours, with its state in words."""
    k = i["channel"]["look"]
    late = i["timing"] in ("overdue", "missed")
    return Raw(f'<a class="cal-e {i["phase"]}{" late" if late else ""}{" sm" if small else ""}" href="{i["url"]}" style="--g:{k["ground"]};--a:{k["accent"]}"'
               f' title="{e(i["channel"]["name"])}, {e(clock.at(i["at"]))}: {e(i["title"])}. {e(i["word"])}"><span class="cc">{e(i["channel"]["name"])}</span>'
               f'<span class="ct"><b>{clock.local(i["at"]):%H:%M}</b> {e(i["title"])}</span><span class="cs {i["tone"] if not late else "bad"}">{icon(board.PHASES[i["phase"]][2], 12)}'
               f'{e("Overdue: " + i["word"][:1].lower() + i["word"][1:] if late else i["word"])}</span>{f'<span class="cs info">{icon("hand", 12)}Change asked for</span>' if i["asked"] else ""}</a>')


def went_out(p, small=False) -> str:
    """A video YouTube has that was not a slot in the plan."""
    k = p["channel"]["look"]
    inner = (f'<span class="cc">{e(p["channel"]["name"])}</span><span class="ct"><b>{clock.local(p["at"]):%H:%M}</b> {e(p["title"])}</span><span class="cs ok">{icon("check", 12)}On YouTube</span>')
    cls = f'cal-e uploaded{" sm" if small else ""}'
    return Raw(f'<a class="{cls}" href="{e(p["url"])}" target="_blank" rel="noopener" style="--g:{k["ground"]};--a:{k["accent"]}">{inner}</a>' if p["url"] else
               f'<div class="{cls}" style="--g:{k["ground"]};--a:{k["accent"]}">{inner}</div>')


def _days(a, b, its, pubs, *, small=False, month=None, today) -> str:
    by = {}
    for x, f in [(i, entry) for i in its] + [(p, went_out) for p in pubs]:
        by.setdefault(clock.today(x["at"]), []).append((x["at"], f(x, small)))
    out, d = [], a
    while d < b:
        got = "".join(h for _, h in sorted(by.get(d, []), key=lambda y: y[0]))
        cls = " ".join(x for x in ("cal-d", "today" if d == today else "past" if d < today else "", "out" if month and d.month != month else "", "none" if not got else "") if x)
        out.append(f'<div class="{cls}"><h3><span class="dn">{d:%a}</span> <span class="dd">{d:%-d}{f" {d:%b}" if not small or d.day == 1 else ""}</span>{"<em>Today</em>" if d == today else ""}</h3>'
                   f'{got or "<p class=nothing>Nothing planned</p>"}</div>')
        d += dt.timedelta(days=1)
    return "".join(out)


def page(conn, me, *, view="week", start=None, to=None, channel=None) -> str:
    view = view if view in dict(VIEWS) else "week"
    today, base = clock.today(), P.area_href("calendar", channel)
    asked, note = _date(start), ""
    if view == "month":
        first = (asked or today).replace(day=1)
        nxt = (first + dt.timedelta(days=32)).replace(day=1)
        a, b = clock.week_start(first), clock.week_start(nxt - dt.timedelta(days=1)) + dt.timedelta(days=7)
        head, sub = f"{first:%B %Y}", ""
        prev, after, now_on = (first - dt.timedelta(days=1)).replace(day=1), nxt, first == today.replace(day=1)
    elif view == "list":
        a, z = asked or today, _date(to)
        a, to = (z, a.isoformat()) if z and z < a else (a, to)              # typed the wrong way round: the same days
        b = (_date(to) or a + dt.timedelta(days=27)) + dt.timedelta(days=1)
        b = min(max(b, a + dt.timedelta(days=1)), a + dt.timedelta(days=366))
        head, sub = clock.span(a, b - dt.timedelta(days=1)), ""
        prev, after, now_on = a - (b - a), b, a <= today < b
    else:
        a = clock.week_start(asked or today)
        b = a + dt.timedelta(days=7)
    got = board.items(conn, me, start=clock.start_of(a), end=clock.start_of(b), channel=channel)
    if view == "week":
        if not asked and not any(i["timing"] != "done" and clock.today(i["at"]) >= today or i["timing"] == "overdue" for i in got["items"]):
            later = board.items(conn, me, start=clock.start_of(b), end=clock.start_of(b + dt.timedelta(days=7)), channel=channel)
            if later["items"]:                                   # a Sunday evening with nothing left: the week that matters is the next one
                note = f"Nothing is left to go out this week ({clock.span(a, b - dt.timedelta(days=1))}), so the calendar opens on next week."
                a, b, got = b, b + dt.timedelta(days=7), later
        prev, after, now_on = a - dt.timedelta(days=7), b, a == clock.week_start(today)
        head, sub = clock.span(a, b - dt.timedelta(days=1)), clock.week_word(a)
    its = got["items"]
    pubs = board.published(conn, me, clock.start_of(a), clock.start_of(b), channel=channel, its=its)
    chans = [c for c in board.channels(conn, me["user_id"]) if channel in (None, c["id"], str(c["id"]))]
    one = chans[0] if channel and chans else None
    tone = "ok" if sub == "This week" else "idle"

    def go(label, **kw):
        q = {"view": view, **kw}
        return base + "?" + "&".join(f"{k}={v}" for k, v in q.items() if v)
    word = {"week": "week", "month": "month", "list": "dates"}[view]
    tools = (f'<div class="cal-tools"><div class="btn-group">{button("", ic="chevron-left", href=go("", start=prev, **({"to": a - dt.timedelta(days=1)} if view == "list" else {})), title=f"Earlier {word}")}'
             f'{button({"week": "This week", "month": "This month", "list": "From today"}[view], href=go("", start=today))}'
             f'{button("", ic="chevron-right", href=go("", start=after, **({"to": after + (b - a) - dt.timedelta(days=1)} if view == "list" else {})), title=f"Later {word}")}</div>'
             f'<h2>{e(head)}</h2>{badge(sub, tone, ic="calendar") if sub else ""}<span class="grow"></span><nav class="seg" aria-label="View">'
             + "".join(f'<a href="{base}?view={k}{f"&start={a if view != "month" else first}" if (asked or note) else ""}"{' aria-current="true"' if k == view else ""}>{lab}</a>' for k, lab in VIEWS) + "</nav></div>")
    if view == "list":
        tools += (f'<form class="row cal-range" method="get" action="{base}"><input type="hidden" name="view" value="list"><label>From <input class="input sm" type="date" name="start" value="{a}"></label>'
                  f'<label>to <input class="input sm" type="date" name="to" value="{b - dt.timedelta(days=1)}"></label><button class="btn sm" type="submit"><span>Show</span></button></form>')
    out = header("Calendar", lede=f"What {one['name'] if one else 'every channel'} plans to put out. This is the plan: CreatorOS uploads nothing, you do. Times are {clock.place()} time.")
    for p in got["problems"]:
        out += callout("Not read", p, tone="bad")
    if not got["plan"]:
        out += callout("The posting plan file is missing", "This may not be complete until episodes/_plan/plan.json is back.", tone="bad")
    if view == "week":
        cells = "".join(f'<a class="tgt" href="{P.area_href("calendar", w["channel"]["id"])}?view=week&start={a}">{P.mark(w["channel"], "sm")}<span class="grow"><b>{e(w["channel"]["name"])}{" (paused)" if paused(got, w["channel"]) else ""}</b>'
                        f'<span class="meta">{e(P.counted(w))}</span></span>{P.pips(w)}</a>' for w in (board.week(c, its, a, pubs) for c in chans))
        out += f'<div class="tgts" aria-label="Weekly targets">{cells}</div>'
    out += tools + (callout(note, tone="info", ic="calendar") if note else "")
    if view == "list":
        if its or pubs:
            rows = [(i["at"], P.video_row(i, channel=not one)) for i in its] + [(p["at"], P.published_row(p, channel=not one)) for p in pubs]
            out += card(Raw(f'<ul class="vlist">{"".join(h for _, h in sorted(rows, key=lambda r: r[0]))}</ul>'), flush=True)
        else:
            out += card(empty("Nothing is planned between these dates", "Claude's Sunday research fills the plan about three weeks ahead.", ic="calendar"))
    else:
        out += f'<div class="cal {view}">{_days(a, b, its, pubs, small=view == "month", month=first.month if view == "month" else None, today=today)}</div>'
        if not its and not pubs:
            out += callout("Nothing is planned here", "Claude's Sunday research fills the plan about three weeks ahead." if a >= today else "CreatorOS holds no planned or published video for these days.", tone="info", ic="calendar")
    out += ('<details class="fold cal-key"><summary>What the states mean</summary><ul class="plain">' + "".join(f"<li>{badge(p[0], p[1], ic=p[2])} {e(p[3])}</li>" for p in board.PHASES.values())
            + f'<li>{badge("On YouTube", "ok", ic="check")} YouTube has it, and it was never a slot in this plan.</li></ul></details>')
    return Raw(out)
