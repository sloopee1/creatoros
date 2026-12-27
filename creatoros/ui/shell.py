"""The application shell: graphite sidebar with grouped navigation, a top bar with breadcrumbs, search, live system
status (publishing lock, stop switch, workers), notifications and the person's menu. Every page renders through
`page()`, so navigation, status and behaviour are the same everywhere."""
from __future__ import annotations

import time

from .. import policy
from .components import Raw, e, menu, time_rel
from .icons import icon

# One entry per implemented area. (key, label, href, icon, tooltip). Grouped; nothing listed that does not work.
NAV = [
    (None, [("morning", "Morning", "/", "calendar", "What is ready to schedule, and what is late or at risk"),
            ("home", "Control room", "/control-room", "layout-dashboard", "What is happening and what needs you"),
            ("channels", "Channels", "/channels", "tv", "Each channel's connection, videos, work and permissions")]),
    ("Plan", [("schedule", "Posting plan", "/schedule", "calendar", "What goes out when, and this week's winning video"),
              ("opportunities", "Opportunities", "/opportunities", "radar", "Evidence-backed opportunities and comparisons"),
              ("proposals", "Channel proposals", "/proposals", "file-text", "Plans for new channels (planning only)"),
              ("plan", "Ideas & calendar", "/plan", "lightbulb", "Ideas, pairwise ranking, capacity and the calendar")]),
    ("Make", [("episodes", "Episodes", "/episodes", "file-text", "Scripts that are ready to be made into videos"),
              ("clips", "Clips", "/clips", "folder-open", "Search and watch the show clips you hold, and ask for more"),
              ("sourcing", "Footage sourcing", "/sourcing", "search", "Finds, checks and replaces footage by itself"),
              ("productions", "Productions", "/productions", "clapperboard", "Renders, their steps, checks and cost"),
              ("pipelines", "Pipelines", "/pipelines", "workflow", "Pipeline definitions, versions and the visual editor"),
              ("variants", "Derivatives & languages", "/variants", "layers", "Shorts, clips and language versions of approved videos"),
              ("localisation", "Voices & glossary", "/localisation", "languages", "Licensed voices, terminology and translations")]),
    ("Ship", [("inbox", "Review inbox", "/inbox", "inbox", "Videos waiting for review or a decision"),
              ("publishing", "Publishing", "/publishing", "send", "Packages, consent and uploads (locked)")]),
    ("Learn", [("measure", "Analytics", "/measure", "chart-line", "First-party YouTube analytics and predictions"),
               ("experiments", "Experiments", "/experiments", "flask-conical", "Registered experiments and their results"),
               ("lessons", "Lessons", "/lessons", "book-open", "Lessons people reviewed and adopted"),
               ("comparer", "Comparer accuracy", "/comparer", "scale", "How well comparisons predicted real results"),
               ("rules", "Launch & stop rules", "/rules", "list-checks", "Versioned rules behind recommendations")]),
    ("Operate", [("autonomy", "Automation", "/autonomy", "gauge", "Modes, supervised runs, limits and the stop switch"),
                 ("interventions", "Needs a person", "/interventions", "hand", "Requests for a human decision"),
                 ("activity", "Activity", "/activity", "history", "The audit log of every action"),
                 ("assets", "Assets", "/assets", "folder-open", "Registered assets and their rights"),
                 ("settings", "Settings", "/settings", "settings", "Workspace, members, budget and connections")]),
]
LABELS = {k: (lab, href, ic) for _, items in NAV for k, lab, href, ic, _ in items}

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
    notes = conn.execute("select id, severity, title, body, created_at, read_at from notification where true" + scope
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


def _nav(active, counts) -> str:
    out = []
    for group, items in NAV:
        lis = []
        for k, label, href, ic, tip in items:
            cur = ' aria-current="page"' if k == active else ""
            c = counts.get(k)
            cnt = f'<span class="count{" hot" if c else ""}" aria-label="{c} open">{c}</span>' if c else ""
            lis.append(f'<li><a href="{href}"{cur} data-tip="{e(label)}" data-label="{e(label)}" title="{e(tip)}">{icon(ic, 17)}'
                       f'<span class="nav-label">{e(label)}</span>{cnt}</a></li>')
        if group is None:
            out.append(f'<ul>{"".join(lis)}</ul>')
        else:
            gid = group.lower()
            out.append(f'<div class="nav-group" data-group="{gid}"><button type="button" class="gh" aria-expanded="true">'
                       f'<span>{e(group)}</span>{icon("chevron-down", 13)}</button><ul>{"".join(lis)}</ul></div>')
    return "".join(out)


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
    pills.append(f'<a class="pill" href="/autonomy#workers" title="{w["live"]} worker(s) seen in the last 2 minutes of {w["total"]}'
                 f' registered"><span class="dot {"live" if w["live"] else tone}" aria-hidden="true"></span><span class="lbl">'
                 f'{w["live"]} worker{"s" if w["live"] != 1 else ""} live</span></a>')
    return '<div class="statusbar" aria-label="System status">' + "".join(pills) + "</div>"


def _notifs(c) -> str:
    rows = []
    for n in c["notes"]:
        tone = {"problem": "bad", "action": "warn"}.get(n["severity"], "info")
        rows.append(f'<div role="menuitem" tabindex="-1" style="align-items:flex-start;cursor:default">'
                    f'<span class="dot {tone}" style="margin-top:6px"></span><div class="grow"><div style="font-weight:{500 if not n["read_at"] else 400}">'
                    f'{e(n["title"])}</div><div class="meta">{time_rel(n["created_at"])}</div></div></div>')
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


def page(conn, user_id, *, title, body, active=None, crumbs=None, wide=False) -> str:
    """A full page in the shell. crumbs: list of (label, href) after the section; the last is the current page."""
    t0 = time.perf_counter()
    c = _ctx(conn, user_id)
    me = c["me"]
    name = me.get("display_name") or me.get("email") or "You"
    initials = "".join(p[0] for p in name.split()[:2]).upper() or "?"
    counts = {"interventions": c["open_i"]}
    trail = [("Morning", "/")]
    if active and active != "morning" and active in LABELS:
        trail.append((LABELS[active][0], LABELS[active][1]))
    trail += list(crumbs or [])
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
        None, ("Settings", "/settings"), ("Activity", "/activity"), None,
        Raw('<button role="menuitem" class="danger" onclick="CreatorOS.api(\'/auth/logout\').finally(()=>location=\'/auth/login\')">'
            + icon("log-out", 15) + 'Sign out</button>')],
        kind="ghost", size="icon", title=f"{initials}: your account")
    icons = "".join(f'<template id="i-{n}">{icon(n, 16)}</template>' for n in JS_ICONS)
    ms = (time.perf_counter() - t0) * 1000
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{e(title)} · CreatorOS</title><link rel="icon" href="/static/mark.svg" type="image/svg+xml">
<link rel="preload" href="/static/fonts/inter-var.woff2" as="font" type="font/woff2" crossorigin>
<link rel="stylesheet" href="/static/creatoros.css?v={ASSET_V}"><script defer src="/static/creatoros.js?v={ASSET_V}"></script></head>
<body><a class="skip" href="#main">Skip to content</a>
<div class="app">
<aside class="side" aria-label="Main navigation">
<div class="brand"><a href="/" title="CreatorOS: the morning page">{MARK}<span class="wordmark">CreatorOS<span class="ws">{e(c['ws'])}</span></span></a></div>
<nav class="nav">{_nav(active, counts)}</nav>
<div class="side-foot"><div class="me"><span class="avatar">{e(initials)}</span><div class="who"><b>{e(name)}</b><span>{e(me.get('role') or '')}</span></div>
<button type="button" class="btn ghost icon sm collapse-btn" style="margin-left:auto" aria-label="Collapse the sidebar" aria-expanded="true">{icon('panel-left', 16)}</button></div></div>
</aside>
<div class="main">{banners}
<header class="top"><button type="button" class="btn ghost icon menu-btn" aria-label="Open navigation" aria-expanded="false">{icon('panel-left', 18)}</button>
<nav class="crumbs" aria-label="Breadcrumb">{"".join(cr)}</nav><div class="spacer"></div>
<button type="button" class="search-trigger" title="Search (Control K or /)">{icon('search', 15)}<span>Search CreatorOS</span><kbd>⌘K</kbd></button>
{_status(c)}{_notifs(c)}{user_menu}</header>
<main id="main" class="content{' wide' if wide else ''}" tabindex="-1">{body}</main></div></div>
<div class="palette" role="dialog" aria-modal="true" aria-label="Search"><div class="pbox"><div class="pin">{icon('search', 18)}
<input type="search" placeholder="Search videos, ideas, opportunities, pipelines…" aria-label="Search"></div><ul role="listbox"></ul>
<div class="pfoot"><span><kbd>↑</kbd> <kbd>↓</kbd> move</span><span><kbd>↵</kbd> open</span><span><kbd>esc</kbd> close</span></div></div></div>
{icons}<!-- shell {ms:.1f} ms --></body></html>"""


ASSET_V = "11"
