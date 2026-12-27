"""Every planned video, grouped by where it stands. The groups that need somebody come first."""
from __future__ import annotations

import datetime as dt

from .. import board, clock, control
from . import parts as P
from .components import Raw, badge, callout, card, e, empty, header, icon, link, section, status, table, time_rel

ORDER = ("stuck", "ready", "check", "making", "topic", "open", "uploaded")


def page(conn, me, *, state="", channel=None) -> str:
    since = clock.now() - dt.timedelta(days=60)
    b = board.items(conn, me, channel=channel, start=since)
    its, base = b["items"], P.area_href("videos", channel)
    pubs = board.published(conn, me, since, clock.now(), channel=channel, its=its)
    by = {p: [i for i in its if i["phase"] == p] for p in ORDER}
    late = [i for i in its if i["timing"] in ("overdue", "missed")]
    chips = [("", "All", len(its) + len(pubs))] + ([("overdue", "Overdue", len(late))] if late else []) + [(p, board.PHASES[p][0], len(by[p]) + (len(pubs) if p == "uploaded" else 0)) for p in ORDER if by[p] or (p == "uploaded" and pubs)]
    state = state if state in {k for k, *_ in chips} else ""
    out = header("Videos", lede="Every video in the plan, from topic to uploaded. Open one to get its upload pack, move it, stop it or ask for something else.")
    for p in b["problems"]:
        out += callout("Not read", p, tone="bad")
    if not its and not pubs:
        return Raw(out + card(empty("No videos are planned", "Claude's Sunday research fills the plan, and the videos appear here by themselves.", ic="clapperboard")) + renders(conn, me, channel))
    out += ('<div class="toolbar"><nav class="chips" aria-label="Filter by state">' + "".join(
        f'<a href="{base}{f"?state={k}" if k else ""}"{' aria-current="true"' if k == state else ""}>{e(lab)} <b>{n}</b></a>' for k, lab, n in chips) + "</nav>"
        f'<label class="filter"><span class="sr-only">Find a video</span>{icon("filter", 15)}<input class="input sm" type="search" placeholder="Find a video" data-filter-list="#videos li.vrow"></label></div>')
    groups = [("Overdue", late, "The time has passed and nobody has said it went out.")] if state == "overdue" else [
        (board.PHASES[p][0], by[p], board.PHASES[p][3] + (f" The next run is {control.next_run()}." if p in ("topic", "open") else "")) for p in ORDER if (by[p] or (p == "uploaded" and pubs)) and state in ("", p)]
    body = ""
    for name, rows, sub in groups:
        inner = P.video_list(rows, channel=not channel)
        if name == "Uploaded":                                  # newest first, with the ones that went out before there was a plan
            both = [(i["at"], P.video_row(i, channel=not channel)) for i in rows] + [(p["at"], P.published_row(p, channel=not channel)) for p in pubs]
            inner, rows = Raw(f'<ul class="vlist">{"".join(h for _, h in sorted(both, key=lambda x: x[0], reverse=True))}</ul>'), both
        if name == "Uploaded" and not state:
            body += f'<details class="fold"><summary>{e(name)} <span class="count">{len(rows)}</span></summary>{card(inner, flush=True)}</details>'
        else:
            body += section(name, card(inner, flush=True), sub=sub)
    return Raw(out + f'<div id="videos">{body}</div>' + (renders(conn, me, channel) if not state else ""))


def renders(conn, me, channel) -> str:
    """Videos CreatorOS's own engine made for this channel. A render is a run of the engine, not a slot in the plan."""
    if channel is None:
        return ""
    rows = conn.execute("select id, title, status, created_at from production where channel_id = %s order by created_at desc limit 12", (channel,)).fetchall()
    if not rows:
        return ""
    return section("Made with the production engine", card(table(["Render", "State", "Started"], [[link(f"/review/{r['id']}", r["title"]), status(r["status"]), time_rel(r["created_at"])] for r in rows]), flush=True),
                   sub="Runs of CreatorOS's own engine for this channel. They are not slots in the plan.")


__all__ = ["badge", "clock", "page"]
