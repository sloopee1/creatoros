"""The application shell. One navigation with three clearly separate parts:

    the channel bar      All channels, then one tab for each channel. Always on screen; one press switches, and keeps you in the same area
    the areas            Overview, Calendar, Videos, Ideas, Review, Publishing, Analytics, Experiments and lessons: for all channels
                         together, or for the one channel in the address. The address decides, so a page can never show an old choice
    shared               what every channel uses: the production engine, clips, shorts, automation, the system, research records

Every page renders through `page()`, so navigation, status and behaviour are the same everywhere."""
from __future__ import annotations

import re
import time

from .. import clock, policy
from .components import Raw, e, menu, time_rel
from .icons import icon

# key: (label for all channels, label for one channel, address for all, address under /channels/ID, icon, what it is for)
AREAS = {
    "home": ("Morning", "Overview", "/", "", "layout-dashboard", "What needs you, and how every channel stands"),
    "calendar": ("Calendar", "Calendar", "/calendar", "calendar", "calendar", "What goes out when"),
    "videos": ("Videos", "Videos", "/videos", "videos", "clapperboard", "Every planned video and where it stands"),
    "ideas": ("Ideas", "Ideas", "/ideas", "ideas", "lightbulb", "What could be made next"),
    "review": ("Review", "Review", "/inbox", "review", "inbox", "Videos and checks waiting for a decision"),
    "publishing": ("Publishing", "Publishing", "/publishing", "publishing", "send", "What is ready to go out. Uploading stays locked"),
    "analytics": ("Analytics", "Analytics", "/measure", "analytics", "chart-line", "How published videos are doing"),
    "learning": ("Experiments and lessons", "Experiments and lessons", "/experiments", "lessons", "flask-conical", "What was tested, and what it taught"),
    "channel-settings": (None, "Channel settings", None, "settings", "settings", "Who this channel is, its target, connection and limits"),
}
# key: (label, icon, what it is for, [(page key, label, address)]). The first page is where the menu item goes.
SHARED = {
    "engine": ("Production engine", "workflow", "CreatorOS's own video engine: renders, scripts, footage and pipelines",
               [("productions", "Renders", "/productions"), ("episodes", "Scripts", "/episodes"), ("sourcing", "Footage finder", "/sourcing"), ("pipelines", "Pipelines", "/pipelines")]),
    "library": ("Clips and assets", "folder-open", "The show clips you hold, and the rights on every file",
                [("clips", "Clips", "/clips"), ("assets", "Assets and rights", "/assets")]),
    "versions": ("Shorts and languages", "layers", "Shorts, clips and language versions of approved videos",
                 [("variants", "Shorts and languages", "/variants"), ("localisation", "Voices and glossary", "/localisation")]),
    "automation": ("Automation", "gauge", "Supervised work, its limits and the stop switch",
                   [("autonomy", "Automation and stop switch", "/autonomy"), ("interventions", "Needs a person", "/interventions")]),
    "system": ("System", "server", "Whether CreatorOS runs correctly, connections, the log and global settings",
               [("system", "Health", "/system"), ("channels", "Channels and connections", "/channels"), ("activity", "Activity log", "/activity"), ("settings", "Global settings", "/settings")]),
    "records": ("Research records", "book-open", "Kept for Claude. You never need to open these",
                [("templates", "Winning videos", "/winning-videos"), ("opportunities", "Opportunities", "/opportunities"), ("proposals", "Channel proposals", "/proposals")]),
}
# other words people type for a page
ALSO = {"assets": "rights licence copyright", "autonomy": "stop switch stop all pause automatic", "settings": "budget money people notifications workspace", "system": "health working broken status",
        "channels": "connection connect youtube", "clips": "footage downloads", "sourcing": "footage sourcing wikimedia", "productions": "productions renders engine", "episodes": "episodes scripts",
        "pipelines": "pipeline editor", "activity": "audit log history", "calendar": "posting plan schedule week month", "videos": "productions upload pack ready", "review": "inbox approve approval",
        "home": "control room today", "publishing": "upload lock", "templates": "research template", "variants": "shorts derivatives translations", "channel-settings": "identity voice target"}
LEARNING = [("experiments", "Experiments", "/experiments"), ("lessons", "Lessons", "/lessons"), ("rules", "Launch and stop rules", "/rules"), ("comparer", "Comparison accuracy", "/comparer")]
PARENT = {k: (z, lab, href) for z, s in SHARED.items() for k, lab, href in s[3]} | {k: ("learning", lab, href) for k, lab, href in LEARNING}
OLD_KEYS = {"morning": "home", "inbox": "review", "measure": "analytics", "schedule": "calendar", "plan": "ideas"}      # what older pages call themselves


def area_href(area: str, channel_id=None) -> str:
    """The address of an area, for all channels or for one."""
    _, _, everywhere, one, *_ = AREAS[area]
    if channel_id is None:
        return everywhere or "/"
    return f"/channels/{channel_id}" + (f"/{one}" if one else "")


MARK = ('<svg class="mark" viewBox="0 0 32 32" aria-hidden="true"><rect x="1" y="1" width="30" height="30" rx="8" fill="#1e2430"'
        ' stroke="#2f3746"/><path d="M21.5 11.2a7 7 0 1 0 0 9.6" fill="none" stroke="#e6e9ef" stroke-width="2.6" stroke-linecap="round"/>'
        '<circle cx="22.6" cy="16" r="2.4" fill="#c8f25a"/></svg>')

JS_ICONS = ("circle-check", "octagon-alert", "info", "triangle-alert", "arrow-right", "clapperboard", "lightbulb", "radar", "layers",
            "workflow", "tv", "folder-open", "flask-conical", "book-open", "file-text")


def _ctx(conn, user_id):
    me = conn.execute("select u.display_name, u.email, m.role from user_account u left join membership m on m.user_id = u.id and"
                      " m.revoked_at is null where u.id = %s", (user_id,)).fetchone() or {}
    ws = conn.execute("select name from workspace where id = app_workspace()").fetchone()
    stop = conn.execute("select * from (select distinct on (channel_id) channel_id, state, reason, created_at from stop_switch order by channel_id,"
                        " created_at desc, id desc) s where state = 'engaged' order by channel_id nulls first limit 1").fetchone() if _has(conn, "stop_switch") else None
    try:
        from ..publishing import controls
        with conn.transaction():
            locked = controls.locked(conn)
    except Exception:  # noqa: BLE001 - the shell never fails a page; it says so instead
        locked = None
    workers = conn.execute("select count(*) filter (where revoked_at is null and last_seen_at > now() - interval '2 minutes') as live,"
                           " count(*) filter (where revoked_at is null) as total from worker").fetchone()
    # a person sees notifications about the channels they may see, and workspace-wide ones
    from ..opportunity.common import visible_channels
    vis = visible_channels(conn, ("person", str(user_id)))
    scope, args = ("", []) if vis is None else (" and (channel_id is null or channel_id = any(%s))", [list(vis)])
    unread = conn.execute("select count(*) as n from notification where read_at is null" + scope, args).fetchone()["n"]
    notes = conn.execute("select id, severity, title, body, channel_id, created_at, read_at from notification where true" + scope
                         + " order by created_at desc limit 8", args).fetchall()
    open_i = conn.execute("select count(*) as n from intervention where status = 'open'").fetchone()["n"] if _has(conn, "intervention") else 0
    sample = conn.execute("select exists(select 1 from channel where is_sample) as s").fetchone()["s"]
    return {"me": me, "ws": ws["name"] if ws else "Workspace", "stop": stop, "locked": locked, "workers": workers, "unread": unread,
            "notes": notes, "open_i": open_i, "sample": sample}


_TABLES: set = set()


def _has(conn, t) -> bool:
    if t in _TABLES:
        return True
    ok = conn.execute("select to_regclass(%s) is not null as ok", (t,)).fetchone()["ok"]
    if ok:
        _TABLES.add(t)
    return ok


def _item(href, label, ic, tip, on, count=0) -> str:
    cnt = f'<span class="count hot" aria-label="{count} open">{count}</span>' if count else ""
    return (f'<li><a href="{href}"{' aria-current="page"' if on else ""} data-tip="{e(label)}" data-label="{e(label)}" title="{e(tip)}">{icon(ic, 17)}'
            f'<span class="nav-label">{e(label)}</span>{cnt}</a></li>')


def _nav(area, channel, counts) -> str:
    """The areas of what is on screen (all channels, or this one), then what all channels share."""
    cid = channel["id"] if channel else None
    rows = [_item(area_href(k, cid), a[1] if channel else a[0], a[4], a[5], k == area) for k, a in AREAS.items() if channel or a[0]]
    title = (f'<span class="ch-mark sm" style="--g:{channel["look"]["ground"]};--a:{channel["look"]["accent"]}">{e(channel["name"][:1])}</span><span>{e(channel["name"])}</span>'
             if channel else f'{icon("layout-dashboard", 13)}<span>All channels</span>')
    shared = [_item(v[3][0][2], v[0], v[1], v[2], k == area, counts.get(k, 0)) for k, v in SHARED.items()]
    return (f'<div class="nav-group"><div class="gh scope-h">{title}</div><ul>{"".join(rows)}</ul></div>'
            f'<div class="nav-group"><div class="gh"><span>Shared by all channels</span></div><ul>{"".join(shared)}</ul></div>')


def _scope(channels, channel, area) -> str:
    """The channel bar. Switching keeps the area; from a shared page it opens the channel's overview."""
    shared = area in SHARED
    keep = area if area in AREAS else "home"
    out = [f'<a class="scope-tab" href="{area_href(keep if AREAS[keep][2] else "home")}"{' aria-current="true"' if not channel and not shared else ""}>{icon("layout-dashboard", 15)}<span>All channels</span></a>']
    for c in channels:
        on = channel is not None and c["id"] == channel["id"]
        out.append(f'<a class="scope-tab" href="{area_href(keep, c["id"])}"{' aria-current="true"' if on else ""} style="--g:{c["look"]["ground"]};--a:{c["look"]["accent"]}">'
                   f'<span class="ch-mark" aria-hidden="true">{e(c["name"][:1])}</span><span>{e(c["name"])}</span></a>')
    now = clock.now()
    tail = '<span class="scope-note">Shared by all channels</span>' if shared else ""
    return (f'<nav class="scope" aria-label="Choose a channel"><div class="scope-tabs">{"".join(out)}{tail}</div>'
            f'<span class="scope-now" title="Every time in CreatorOS is {e(clock.place())} time unless it says otherwise">{icon("clock", 14)}{clock.at(now)} {e(clock.place())}</span></nav>')


def _pages(channels) -> str:
    """Every page there is, for the search box."""
    import json
    rows = [{"t": a[0], "u": a[2], "k": "All channels", "w": ALSO.get(k, "")} for k, a in AREAS.items() if a[0]]
    rows.append({"t": "Talk to Claude", "u": "/chat", "k": "Chat", "w": "chat ask claude message"})
    rows += [{"t": lab, "u": h, "k": s[0], "w": ALSO.get(k, "")} for s in SHARED.values() for k, lab, h in s[3]] + [{"t": lab, "u": h, "k": "Experiments and lessons", "w": ""} for _, lab, h in LEARNING[1:]]
    rows += [{"t": f"{c['name']}: {a[1]}", "u": area_href(k, c["id"]), "k": "Channel", "w": ALSO.get(k, "")} for c in channels for k, a in AREAS.items()]
    return '<script type="application/json" id="pages">' + json.dumps(rows).replace("<", "\\u003c") + "</script>"


def subnav(items, active) -> str:
    """The pages of one shared area, as links under the header."""
    return Raw('<nav class="subnav" aria-label="Pages in this area">' + "".join(
        f'<a href="{h}"{' aria-current="page"' if k == active else ""}>{e(lab)}</a>' for k, lab, h in items) + "</nav>")


def _status(c) -> str:
    pills = []
    if c["locked"] is None:
        pills.append('<a class="pill" href="/publishing">' + icon("triangle-alert", 14) + '<span class="lbl">Publishing state unknown</span></a>')
    elif c["locked"]:
        pills.append('<a class="pill locked" href="/publishing" title="Publishing is locked: nothing can be uploaded, scheduled or'
                     ' published">' + icon("lock", 14) + '<span class="lbl">Publishing locked</span></a>')
    else:
        pills.append('<a class="pill bad" href="/publishing">' + icon("send", 14) + '<span class="lbl">Publishing UNLOCKED</span></a>')
    if c["stop"]:
        pills.append('<a class="pill bad" href="/autonomy" title="The stop switch is engaged">' + icon("octagon", 14) +
                     '<span class="lbl">Stop switch on</span></a>')
    w = c["workers"]
    tone = "ok" if w["live"] else ("warn" if w["total"] else "idle")
    word = "Video engine on" if w["live"] else "Video engine not answering" if w["total"] else "Video engine not set up"
    pills.append(f'<a class="pill" href="/system" title="{w["live"]} of {w["total"]} seen in the last 2 minutes"><span class="dot '
                 f'{"live" if w["live"] else tone}" aria-hidden="true"></span><span class="lbl">{word}</span></a>')
    return '<div class="statusbar" aria-label="System status">' + "".join(pills) + "</div>"


def _notifs(c) -> str:
    rows = []
    for n in c["notes"]:
        tone = {"problem": "bad", "action": "warn"}.get(n["severity"], "info")
        t = n["title"].lower()
        href = (area_href("analytics", n["channel_id"]) if n["channel_id"] else "/channels" if "youtube channel" in t else "/sourcing" if "clip fetcher" in t else "/settings" if "identity" in t else "/activity")
        rows.append(f'<a role="menuitem" tabindex="-1" href="{href}" style="align-items:flex-start">'
                    f'<span class="dot {tone}" style="margin-top:6px"></span><div class="grow"><div style="font-weight:{500 if not n["read_at"] else 400}">'
                    f'{e(n["title"])}</div><div class="meta">{time_rel(n["created_at"])}</div></div></a>')
    if not rows:
        rows.append('<div class="mh">No notifications yet. CreatorOS tells you here when something needs you.</div>')
    badge = f'<span class="count notif-count" style="position:absolute;top:2px;right:2px;min-width:16px;height:16px;border-radius:9px;' \
            f'background:var(--bad-solid);color:#fff;font:600 10px/16px var(--mono);text-align:center;padding:0 4px">{c["unread"]}</span>' \
        if c["unread"] else ""
    head = (f'<div class="mh row" style="justify-content:space-between"><b style="color:var(--text)">Notifications</b>'
            f'{"<a href=# data-read-all>Mark all read</a>" if c["unread"] else ""}</div>')
    return menu(Raw(f'<span style="position:relative;display:inline-flex">{icon("bell", 17)}{badge}</span>'),
                [Raw(head), None] + [Raw(r) for r in rows], kind="ghost", size="icon",
                title=f"Notifications, {c['unread']} unread")


def page(conn, user_id, *, title, body, active=None, crumbs=None, wide=False, channel=None) -> str:
    """A full page in the shell. active: an area, or a page of a shared area. channel: the id of the one channel this page is about.
    crumbs: list of (label, href) after the area; the last is the current page."""
    t0 = time.perf_counter()
    c = _ctx(conn, user_id)
    me = c["me"]
    name = me.get("display_name") or me.get("email") or "You"
    initials = "".join(p[0] for p in name.split()[:2]).upper() or "?"
    from .. import board
    from . import chat_page
    chans = board.channels(conn, user_id)
    here = next((x for x in chans if channel is not None and str(x["id"]) == str(channel)), None)
    active = OLD_KEYS.get(active, active)
    area = PARENT[active][0] if active in PARENT else active if active in AREAS else "home"
    counts = {"automation": c["open_i"]}
    # where am I: the channel (or all of them, or shared), then the area, then the page
    if area in SHARED:
        trail = [("Shared", SHARED[area][3][0][2]), (SHARED[area][0], SHARED[area][3][0][2])]
    else:
        trail = [(here["name"] if here else "All channels", area_href("home", here["id"] if here else None)),
                 (AREAS[area][1] if here else AREAS[area][0] or AREAS[area][1], area_href(area, here["id"] if here else None))]
    if active in PARENT and PARENT[active][1] != trail[-1][0]:
        trail.append((PARENT[active][1], PARENT[active][2]))
    trail += list(crumbs or [])
    sub = ""
    if area in SHARED and len(SHARED[area][3]) > 1:
        sub = subnav(SHARED[area][3], active)
    elif active in PARENT and not here:
        sub = subnav(LEARNING, active)
    cr = []
    for k, (lab, href) in enumerate(trail):
        last = k == len(trail) - 1
        cr.append(f'<span aria-current="page">{e(lab)}</span>' if last else f'<a href="{e(href)}">{e(lab)}</a>{icon("chevron-right", 13)}')
    banners = ""
    if c["stop"]:
        banners += (f'<div class="banner stop" role="alert">{icon("octagon", 18)}<span>The stop switch is engaged'
                    f'{" for one channel" if c["stop"]["channel_id"] else ""}: nothing restricted runs. Reason: {e(c["stop"]["reason"])}.'
                    f' <a href="/autonomy">Open automation</a></span></div>')
    if c["sample"]:
        banners += (f'<div class="banner sample">{icon("info", 15)}<span>This workspace contains sample data made from test fixtures.'
                    ' Its figures are demonstrations, not real performance.</span></div>')
    user_menu = menu(Raw(f'<span class="avatar" style="width:24px;height:24px;font-size:11px">{e(initials)}</span>'), [
        Raw(f'<div class="mh"><b style="color:var(--text)">{e(name)}</b><br>{e(me.get("email", ""))} · {e(me.get("role") or "")}</div>'),
        None, ("Global settings", "/settings"), ("Activity log", "/activity"), None,
        Raw('<button role="menuitem" class="danger" onclick="CreatorOS.api(\'/auth/logout\').finally(()=>location=\'/auth/login\')">'
            + icon("log-out", 15) + 'Sign out</button>')],
        kind="ghost", size="icon", title=f"{initials}: your account")
    icons = "".join(f'<template id="i-{n}">{icon(n, 16)}</template>' for n in JS_ICONS)
    ms = (time.perf_counter() - t0) * 1000
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{e(title)}{" · " + e(here["name"]) if here and here["name"] != title else ""} · CreatorOS</title><link rel="icon" href="/static/mark.svg" type="image/svg+xml">
<link rel="preload" href="/static/fonts/inter-var.woff2" as="font" type="font/woff2" crossorigin>
<link rel="stylesheet" href="/static/creatoros.css?v={ASSET_V}"><script defer src="/static/creatoros.js?v={ASSET_V}"></script>
<link rel="stylesheet" href="/static/chat.css?v={ASSET_V}"><script defer src="/static/chat.js?v={ASSET_V}"></script></head>
<body data-day="{clock.today().isoformat()}" data-zone="{e(clock.tz().key)}"><a class="skip" href="#main">Skip to content</a>
<div class="app">
<aside class="side" aria-label="Main navigation">
<div class="brand"><a href="/" title="CreatorOS: the morning page">{MARK}<span class="wordmark">CreatorOS<span class="ws">{e(c['ws'])}</span></span></a></div>
<nav class="nav">{_nav(area, here, counts)}</nav>
<div class="side-foot"><div class="me"><span class="avatar">{e(initials)}</span><div class="who"><b>{e(name)}</b><span>{e(me.get('role') or '')}</span></div>
<button type="button" class="btn ghost icon sm collapse-btn" style="margin-left:auto" aria-label="Collapse the sidebar" aria-expanded="true">{icon('panel-left', 16)}</button></div></div>
</aside>
<div class="main">{banners}
<header class="top"><button type="button" class="btn ghost icon menu-btn" aria-label="Open navigation" aria-expanded="false">{icon('panel-left', 18)}</button>
<nav class="crumbs" aria-label="Breadcrumb">{"".join(cr)}</nav><div class="spacer"></div>
<button type="button" class="search-trigger" title="Search (Control K or /)">{icon('search', 15)}<span>Search CreatorOS</span><kbd>⌘K</kbd></button>
{_status(c)}{chat_page.opener(me.get("role"))}{_notifs(c)}{user_menu}</header>
{_scope(chans, here, area)}
<main id="main" class="content{' wide' if wide else ''}" tabindex="-1">{sub}{body}</main></div></div>
<div class="palette" role="dialog" aria-modal="true" aria-label="Search"><div class="pbox"><div class="pin">{icon('search', 18)}
<input type="search" placeholder="Search videos, ideas, channels, clips and pages" aria-label="Search"></div><ul role="listbox"></ul>
<div class="pfoot"><span><kbd>↑</kbd> <kbd>↓</kbd> move</span><span><kbd>↵</kbd> open</span><span><kbd>esc</kbd> close</span></div></div></div>
{_pages(chans)}{chat_page.drawer(me.get("role"))}{icons}<!-- shell {ms:.1f} ms --></body></html>"""


ASSET_V = "18a"
