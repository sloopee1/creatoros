"""Shell routes: static assets, global search, notifications, the home control room, and the overview pages that
had no screen before (channels, activity, assets, settings). Every figure comes from CreatorOS's own records; where
there is no legitimate source the page says so instead of showing a number."""
from __future__ import annotations

import datetime as dt
import json
import pathlib

from fastapi import Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from .. import auth, clock, finance, policy
from ..opportunity.common import visible_channels
from . import charts as CH
from .components import (Raw, badge, button, callout, card, e, empty, feed, grid, header, kv, link, meter, num, raw, section,
                         short_id, stat, status, table, tabs, time_rel)
from .icons import icon
from .identity_block import identity_block
from .shell import page

STATIC = pathlib.Path(__file__).parent / "static"


def render(conn, user_id, *, title, body, active=None, crumbs=None, channel=None) -> HTMLResponse:
    """channel: the id of the one channel this page is about, so the shell names it and every link stays inside it."""
    return HTMLResponse(page(conn, user_id, title=title, body=body, active=active, crumbs=crumbs, channel=channel))


def uid(p):
    conn, me = p
    return conn, me, str(me["user_id"])


def _vis(conn, user_id):
    return visible_channels(conn, ("person", user_id))


def _in(vis, ch):
    return vis is None or ch is None or ch in vis


# -- human-readable audit actions ---------------------------------------------------------------------------------------
ACTION_WORDS = {
    "production.started": ("clapperboard", "info", "started a production"), "production.done": ("circle-check", "ok", "finished a render"),
    "production.failed": ("octagon-alert", "bad", "a render failed"), "review.decision": ("badge-check", "ok", "decided on a video"),
    "intervention.raised": ("hand", "warn", "asked for a person"), "intervention.resolved": ("check", "ok", "resolved an intervention"),
    "autonomy.run_started": ("gauge", "info", "started a supervised run"), "batch_consent.given": ("shield-check", "info", "gave a batch consent"),
    "batch_consent.withdrawn": ("x", "warn", "withdrew a batch consent"), "stop_switch.engaged": ("octagon", "bad", "engaged the stop switch"),
    "stop_switch.released": ("play", "ok", "released the stop switch"), "variant.planned": ("layers", "info", "planned a variant"),
    "publish.package_created": ("send", "info", "prepared a publishing package"), "idea.created": ("lightbulb", "info", "added an idea"),
    "opportunity.created": ("radar", "info", "added an opportunity"), "trial.created": ("flask-conical", "info", "registered an experiment"),
    "session.start": ("user", "info", "signed in"), "session.end": ("log-out", "info", "signed out"), "plan.slot": ("calendar", "info", "put a video in the plan"),
    "plan.slot_dropped": ("calendar", "warn", "took a slot out of the plan"), "plan.template": ("film", "info", "took over this week's winning video"),
    "standin.go": ("circle-check", "ok", "passed a check"), "standin.fix": ("triangle-alert", "warn", "asked for fixes"), "standin.stop": ("octagon-alert", "bad", "stopped a video"),
    "making.delivered": ("circle-check", "ok", "finished a video"), "making.refused": ("octagon-alert", "bad", "sent a job back"), "making.failed": ("octagon-alert", "bad", "could not make a video"),
    "channel.setup": ("tv", "info", "saved a channel's settings"), "control.taken_back": ("x", "info", "took a request back"),
}
WHO = {"stand-in": "Claude's checker", "claude-run": "Claude", "posting-plan": "CreatorOS", "maker": "CreatorOS"}


def humanise(action):
    if action in ACTION_WORDS:
        return ACTION_WORDS[action]
    head = action.split(".")[0]
    if head == "control":                                     # his own buttons, in the words on them
        from ..control import NAMES
        return "hand", "info", "asked: " + NAMES.get(action.split(".", 1)[1], action.split(".", 1)[1].replace("_", " ").replace(".", " ")).lower()
    ic = {"production": "clapperboard", "review": "inbox", "publish": "send", "variant": "layers", "autonomy": "gauge", "idea": "lightbulb",
          "opportunity": "radar", "trial": "flask-conical", "lesson": "book-open", "pipeline": "workflow", "auth": "user", "youtube": "tv",
          "policy": "shield-check", "voice": "mic", "glossary": "languages", "derivative": "split", "readiness": "badge-check"}.get(head, "activity")
    tone = "bad" if any(w in action for w in ("fail", "refus", "denied", "reject", "stop")) else "info"
    return ic, tone, action.replace("_", " ").replace(".", ": ", 1)


def _who(conn, kind, ref, cache):
    if kind != "person":
        return WHO.get(ref) or ("CreatorOS" if kind == "step" else str(ref or kind).replace("-", " ").capitalize())
    if ref not in cache:
        import uuid as _u
        try:
            _u.UUID(str(ref))
            r = conn.execute("select display_name, email from user_account where id = %s", (ref,)).fetchone()
        except ValueError:
            r = None
        cache[ref] = (r["display_name"] or r["email"]) if r else "someone"
    return cache[ref]


def activity_items(conn, limit=12, prefix=None):
    q = "select * from audit_log" + (" where action like %s" if prefix else "") + " order by seq desc limit %s"
    rows = conn.execute(q, ([prefix + "%"] if prefix else []) + [limit]).fetchall()
    cache, out = {}, []
    for r in rows:
        ic, tone, words = humanise(r["action"])
        who = _who(conn, r["author_kind"], r["author_ref"], cache)
        d = r["detail"] if isinstance(r["detail"], dict) else {}
        about = d.get("title") or d.get("summary") or (d.get("target") or {}).get("title") if isinstance(d.get("target") or {}, dict) else ""
        about = " · ".join(str(x) for x in (d.get("channel") if isinstance(d.get("channel"), str) and len(d["channel"]) < 30 else "", about) if x)
        out.append((ic, tone, raw(f'<b>{e(who)}</b> {e(words)}{f"<div class=meta>{e(about[:160])}</div>" if about else ""}<span class="sr-only"> ({e(r["action"])})</span>'), r["at"]))
    return out


# -- dashboard data ----------------------------------------------------------------------------------------------------

def _latest_readiness(conn):
    return conn.execute("select distinct on (r.production_id) r.production_id, r.state, p.title, p.channel_id, r.created_at from"
                        " readiness_record r join production p on p.id = r.production_id order by r.production_id, r.created_at desc"
                        ).fetchall()


def attention(conn, vis):
    """Things that need a person, most urgent first: (tone, icon, title, detail, href, action label)."""
    out = []
    stop = conn.execute("select * from (select distinct on (channel_id) channel_id, state, reason, created_at from stop_switch order by channel_id,"
                        " created_at desc, id desc) s where state = 'engaged' order by channel_id nulls first limit 1").fetchone()
    if stop:
        out.append(("bad", "octagon", "The stop switch is engaged", stop["reason"], "/autonomy", "Review"))
    ivs = [i for i in conn.execute("select * from intervention where status = 'open' order by created_at").fetchall() if _in(vis, i["channel_id"])]
    if ivs:
        kinds = {}
        for i in ivs:
            kinds[i["kind"]] = kinds.get(i["kind"], 0) + 1
        out.append(("warn", "hand", f"{len(ivs)} request{'s need' if len(ivs) != 1 else ' needs'} a person",
                    ", ".join(f"{n} {k.replace('_', ' ')}" for k, n in kinds.items()), "/interventions", "Decide"))
    failed = [p for p in conn.execute("select id, title, status, status_reason, channel_id, created_at from production where status in"
                                      " ('failed', 'blocked') and created_at > now() - interval '14 days' order by created_at desc").fetchall()
              if _in(vis, p["channel_id"])]
    if failed:
        out.append(("bad", "octagon-alert", f"{len(failed)} production{'s' if len(failed) != 1 else ''} failed or blocked in 14 days",
                    f"Latest: {failed[0]['title']} — {failed[0]['status_reason'][:140]}", f"/review/{failed[0]['id']}", "Inspect"))
    ready = [r for r in _latest_readiness(conn) if r["state"] == "ready_for_approval" and _in(vis, r["channel_id"])]
    if ready:
        out.append(("info", "badge-check", f"{len(ready)} video{'s' if len(ready) != 1 else ''} ready for your decision",
                    ", ".join(r["title"] for r in ready[:3]), "/inbox", "Open inbox"))
    bad_conn = [g for g in conn.execute("select distinct on (channel_id, access) g.*, c.name from youtube_grant g join channel c on"
                                        " c.id = g.channel_id order by channel_id, access, g.created_at desc").fetchall()
                if g["status"] not in ("active", "revoked") and _in(vis, g["channel_id"])]
    for g in bad_conn:
        out.append(("warn", "unplug", f"{g['name']}: YouTube {g['access']} connection {g['status']}", g["last_error"] or "", "/channels",
                    "Check"))
    scope, args = ("", []) if vis is None else (" and (channel_id is null or channel_id = any(%s))", [list(vis)])
    probs = conn.execute("select count(*) as n from notification where read_at is null and severity = 'problem'" + scope, args).fetchone()["n"]
    if probs:
        out.append(("bad", "bell", f"{probs} unread problem notification{'s' if probs != 1 else ''}", "Open the bell in the top bar to read them.",
                    "#bell", "Read"))
    return out


def channel_views(conn, ch_id, days=28):
    today = clock.now().astimezone(clock.PACIFIC).date()             # YouTube's analytics days are Pacific days
    rows = conn.execute("select period_start, value, is_sample from metric_value where channel_id = %s and yt_video_id = '' and"
                        " metric = 'views' and grain = 'day' and dimension = '' and period_start >= %s order by period_start",
                        (ch_id, today - dt.timedelta(days=days))).fetchall()
    by = {r["period_start"]: float(r["value"]) for r in rows}
    labels = [(today - dt.timedelta(days=days - k)) for k in range(days)]
    return [by.get(d) for d in labels], labels, any(r["is_sample"] for r in rows), bool(rows)


def system_body(conn, user_id, me):
    """Is CreatorOS itself running correctly: the video maker, the engine, the queue, the lock, the money and the clip fetcher."""
    from .. import control
    from ..acquisition import health
    from ..publishing import controls
    from . import chat_page
    vis = _vis(conn, user_id)
    w = conn.execute("select count(*) filter (where revoked_at is null and last_seen_at > now() - interval '2 minutes') as live,"
                     " count(*) filter (where revoked_at is null) as total, max(last_seen_at) as seen from worker").fetchone()
    q = {r["status"]: r["n"] for r in conn.execute("select status, count(*) as n from task where created_at > now() - interval '7 days' group by status")}
    cap, spent, locked = finance.current_cap(conn, "USD"), finance.month_spend(conn, "USD"), controls.locked(conn)
    stop = conn.execute("select stop_engaged(null) as s").fetchone()["s"]
    mk, dl = control.maker(), health.downloader(conn)
    fetched = conn.execute("select max(finished_at) as t from ingest_run where kind = 'analytics' and status in ('done', 'partial')").fetchone()["t"]
    rows = [
        ("Video maker", ("Running", "ok") if mk["alive"] else ("Not running", "bad"), "Turns the jobs Claude hands over into finished videos." + ("" if mk["alive"] else " It has not reported in the last 3 minutes. Start CreatorOS with START.cmd.")),
        ("Production engine", ("Running", "ok") if w["live"] else ("Not answering", "warn") if w["total"] else ("Not set up", "idle"), Raw(f"{w['live']} of {w['total']} helper programs answered in the last 2 minutes. Last seen {time_rel(w['seen'])}.")),
        ("Work in the last 7 days", (f"{q.get('failed', 0)} failed", "bad") if q.get("failed") else ("No failures", "ok"), ", ".join(f"{n} {k.replace('_', ' ')}" for k, n in sorted(q.items())) or "Nothing was asked of the engine."),
        ("Clip fetcher", ("No report", "idle") if dl is None else ("Paused", "warn") if dl.get("paused") else ("Running", "ok"),
         "It has not reported yet." if dl is None else Raw(f"{e(dl.get('pause_reason') or 'Nothing wrong')}. A separate program. Reported {time_rel(dl['reported_at'])}.")),
        *([chat_page.system_row()] if me.get("role") == "owner" else []),
        ("YouTube figures", ("Fetched", "ok") if fetched else ("Never fetched", "idle"), Raw(f"Last fetch that worked: {time_rel(fetched)}.") if fetched else "No channel has been read yet."),
        ("Publishing", ("Locked", "locked") if locked else ("Unlocked", "bad"), "Nothing can be uploaded, scheduled or published from here." if locked else "Real uploads are possible."),
        ("Stop switch", ("On", "bad") if stop else ("Off", "ok"), "Everything automatic is stopped." if stop else "Automatic work may run within its limits."),
        ("Money this month", (f"US${spent / 1e6:,.2f}", "bad" if cap is not None and spent > cap else "ok"), f"The cap is US${cap / 1e6:,.2f}." if cap is not None else "No budget is set, so every paid step is refused."),
    ]
    out = header("System health", lede=f"Whether CreatorOS itself runs correctly. Checked {clock.at(clock.now())}, {clock.place()} time.") + card(
        table(["Part", "State", "What that means"], [[Raw(f"<b>{e(n)}</b>"), badge(*s), d] for n, s, d in rows]), flush=True)
    act = conn.execute("select p.id, p.title, p.status, p.created_at, p.channel_id, (select count(*) from step_run s where s.production_id = p.id"
                       " and s.status in ('done', 'reused')) as done, (select count(*) from step_run s where s.production_id = p.id) as total"
                       " from production p where p.status in ('running', 'held') order by p.created_at desc limit 6").fetchall()
    act_rows = [[link(f"/review/{a['id']}", a["title"]), status(a["status"]), Raw(f'<div style="min-width:120px">{CH_progress(a)}</div>'), time_rel(a["created_at"])] for a in act if _in(vis, a["channel_id"])]
    if act_rows:
        out += section("The engine is rendering", card(table(["Render", "State", "Steps", "Started"], act_rows), flush=True))
    if me.get("role") == "owner":
        out += section("Latest actions", card(feed(activity_items(conn, 8)), flush=True), actions=link("/activity", "Whole log"))
    return out


def CH_progress(a):
    from .components import progress
    if not a["total"]:
        return Raw('<span class="meta">waiting for a worker</span>')
    return Raw(f'{progress(a["done"] / a["total"], label="steps done")}<div class="meta num">{a["done"]} of {a["total"]} steps</div>')


def _cols(conn, t):
    return conn.execute("select to_regclass(%s) is not null as ok", (t,)).fetchone()["ok"]


# -- channels -------------------------------------------------------------------------------------------------------------

def channels_body(conn, me):
    """Every channel side by side: this week, what is next, its connection."""
    from .. import board
    from . import overview, parts as P
    monday = clock.week_start(clock.today())
    got, rows = board.items(conn, me, start=overview._since()), []
    its = got["items"]
    for c in board.channels(conn, me["user_id"]):
        g = conn.execute("select status, last_ok_at from youtube_grant where channel_id = %s and access = 'read' order by created_at desc limit 1", (c["id"],)).fetchone()
        w = board.week(c, its, monday)
        off = not got["ruled"]["making"] or c["name"] in got["ruled"]["paused_channels"]
        rows.append([Raw(f'<a href="{P.area_href("home", c["id"])}">{P.tag(c)}</a> {badge("Paused", "warn") if off else ""}'), Raw(f'{P.pips(w)} {badge(w["word"], w["tone"])}<div class="meta">{e(P.counted(w))}</div>'),
                     Raw(status(g["status"]) + f'<div class="meta">worked {time_rel(g["last_ok_at"])}</div>') if g else badge("Not connected", "idle", ic="unplug"),
                     overview.MODES.get(policy._mode(conn, c["id"], "production.start"), ""), link(P.area_href("channel-settings", c["id"]), "Channel settings")])
    return header("Channels and connections", lede="Every channel side by side. To work in one, choose it in the bar at the top.") + card(
        table(["Channel", "This week", "YouTube figures", "Who starts work", ""], rows,
              empty_state=empty("No channels you can reach", "An owner grants access to channels. Ask the workspace owner.", ic="tv")), flush=True)


# -- activity, assets, settings -------------------------------------------------------------------------------------------

def activity_body(conn, prefix):
    opts = [("", "Everything"), ("production", "Production"), ("review", "Review"), ("publish", "Publishing"), ("autonomy", "Automation"),
            ("variant", "Variants"), ("policy", "Policy"), ("auth", "Sign-in")]
    chips = "".join(f'<a class="pill" href="/activity{"?prefix=" + k if k else ""}" {"aria-current=page style=background:var(--ink);color:#fff;border-color:var(--ink)" if (prefix or "") == k else ""}>{e(l)}</a>'
                    for k, l in opts)
    from .. import audit
    ok, bad = audit.verify(conn)
    integ = callout("The audit log is intact", "Every entry's hash links to the one before it; nothing was altered or removed.", tone="ok") if ok \
        else callout("The audit log failed its integrity check", f"First broken entry: {bad}.", tone="bad")
    return (header("Activity log", lede="Every action by people, Claude and CreatorOS, newest first. Nothing in it can be changed.") + integ +
            f'<div class="row" style="margin-bottom:12px">{chips}</div>' +
            card(feed(activity_items(conn, 80, prefix or None)), flush=True))


def assets_body(conn):
    rows = conn.execute("select a.*, (select count(*) from production p where a.id = any(p.asset_ids)) as used from asset a order by"
                        " created_at desc limit 300").fetchall()
    def rights(a):
        t = "ok" if a["verification"] == "verified" else "bad" if a["verification"] == "rejected" else "warn"
        return badge(f"{a['rights_basis']}, {a['verification']}", t, ic="shield-check")
    return (header("Assets and rights", lede="Every picture, clip and sound the production engine holds, with the right to use it. Rights are checked before"
                                  " anything renders.") +
            card(table(["Asset", "Kind", "Rights", "Licence", "Expires", "Used by", "Added"],
                       [[Raw(f"<b>{e(a['title'])}</b>" + (" " + badge("placeholder", "warn") if a["placeholder"] else "")), a["kind"], rights(a),
                         a["licence"] or "—", time_rel(a["expires_at"]) if a["expires_at"] else "—", num(a["used"]), time_rel(a["created_at"])]
                        for a in rows], filter_placeholder="Filter assets", numeric=(5,),
                       empty_state=empty("No assets registered", "Footage, images and audio appear here when a production registers"
                                                                 " them with their rights.", ic="folder-open")), flush=True))


def settings_body(conn, user_id, me):
    ws = conn.execute("select * from workspace where id = app_workspace()").fetchone()
    people = conn.execute("select u.display_name, u.email, m.role, m.created_at from membership m join user_account u on u.id = m.user_id"
                          " where m.revoked_at is null order by m.role, u.email").fetchall()
    cap = finance.current_cap(conn, "USD")
    spent = finance.month_spend(conn, "USD")
    from ..planning import capacity
    s = capacity.settings(conn)
    dests = conn.execute("select * from notify_destination order by created_at").fetchall() if _cols(conn, "notify_destination") else []
    from ..publishing import controls
    budget = (meter("This month", spent / 1e6, cap / 1e6, unit=" USD") if cap else
              callout("No monthly budget is set", "With no budget, every paid step is refused. The authorised cap is US$0.", tone="info"))
    return (header("Global settings", lede="For the whole of CreatorOS. What belongs to one channel is on that channel's own settings page.") +
            tabs([
                ("workspace", "Workspace", card(kv([("Name", ws["name"]), ("Workspace id", short_id(ws["id"])), ("Your role", badge(me["role"], "info", ic="user")),
                                                    ("Publishing", badge("locked", "locked") if controls.locked(conn) else badge("unlocked", "bad"))]),
                                                title="Workspace", ic="settings"), None),
                ("people", "People", card(table(["Person", "Email", "Role", "Since"], [[p["display_name"] or "—", p["email"],
                                                                                    badge(p["role"], "info" if p["role"] == "owner" else "idle"),
                                                                                    time_rel(p["created_at"])] for p in people]),
                                          flush=True), len(people)),
                ("money", "Budget", card(budget + '<p class="meta" style="margin-top:12px">Spend is recorded in the cost ledger; paid steps are'
                                                  ' refused before they run when they would exceed the cap.</p>', title="Monthly budget", ic="wallet"), None),
                ("capacity", "Capacity", card(kv([("Review hours a week", num(float(s["review_hours_per_week"]))),
                                                  ("Basis", s.get("basis") or "—")]), title="Review capacity", ic="clock"), None),
                ("notify", "Notifications", card(table(["Destination", "Kind", "Added"], [[d.get("label") or d.get("name") or short_id(d["id"]),
                                                                                         d.get("kind", ""), time_rel(d["created_at"])] for d in dests],
                                                       empty_state=empty("No destinations", "Notifications show in the bell. Delivery to ntfy or a"
                                                                         " webhook is added through the API.", ic="bell", compact=True)), flush=True), len(dests)),
            ], id="settings"))


# -- search ----------------------------------------------------------------------------------------------------------------

def search(conn, user_id, q):
    vis = _vis(conn, user_id)
    like = f"%{q}%"
    groups = []

    def add(name, icon_, rows):
        if rows:
            groups.append({"name": name, "icon": icon_, "items": rows[:6]})
    names = {c["id"]: c["name"] for c in auth.channels_for(conn, user_id)}
    add("Videos in the plan", "calendar", [{"title": r["title"], "url": f"/video/{r['id']}", "meta": f"{names[r['channel_id']]}, {clock.day(r['publish_at'])}"} for r in conn.execute(
        "select id, title, publish_at, channel_id from planned_slot where not dropped and slug is not null and title ilike %s order by publish_at desc limit 20", (like,)) if r["channel_id"] in names])
    add("Renders", "clapperboard", [{"title": r["title"], "url": f"/review/{r['id']}", "meta": r["status"]} for r in conn.execute(
        "select id, title, status, channel_id from production where title ilike %s order by created_at desc limit 20", (like,)) if _in(vis, r["channel_id"])])
    add("Ideas", "lightbulb", [{"title": r["working_title"], "url": f"/ideas/{r['id']}", "meta": names.get(r["channel_id"], "no channel")} for r in conn.execute(
        "select id, working_title, status, channel_id from idea where working_title ilike %s limit 20", (like,)) if _in(vis, r["channel_id"])])
    add("Opportunities", "radar", [{"title": r["name"], "url": f"/opportunities/{r['id']}", "meta": r["status"]} for r in conn.execute(
        "select id, name, status, channel_id from opportunity where name ilike %s limit 20", (like,)) if _in(vis, r["channel_id"])])
    add("Shorts and languages", "layers", [{"title": r["title"], "url": f"/variants/{r['id']}", "meta": f"{r['kind']} · {r['status']}"}
                                              for r in conn.execute("select id, title, kind, status, channel_id from variant where title ilike %s limit 20",
                                                                    (like,)) if _in(vis, r["channel_id"])])
    add("Pipelines", "workflow", [{"title": r["name"], "url": f"/pipelines/{r['name']}/edit", "meta": f"v{r['v']}"} for r in conn.execute(
        "select name, max(version) as v from pipeline_definition where name ilike %s group by name limit 10", (like,))])
    add("Experiments", "flask-conical", [{"title": r["name"], "url": f"/experiments/{r['id']}", "meta": r["status"]} for r in conn.execute(
        "select id, name, status, channel_id from trial where name ilike %s limit 10", (like,)) if _in(vis, r["channel_id"])])
    add("Channels", "tv", [{"title": r["name"], "url": f"/channels/{r['id']}", "meta": ""} for r in auth.channels_for(conn, user_id)
                           if q.lower() in r["name"].lower()])
    add("Assets", "folder-open", [{"title": r["title"], "url": "/assets", "meta": r["rights_basis"]} for r in conn.execute(
        "select title, rights_basis from asset where title ilike %s limit 10", (like,))])
    return {"groups": groups}


def mount(app, *, store, person, same_site_post):
    app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")
    post = {"dependencies": [Depends(same_site_post)]}

    @app.get("/system", response_class=HTMLResponse)
    def system(p=Depends(person, scope="function")):
        conn, me, u = uid(p)
        return render(conn, u, title="System health", body=system_body(conn, u, me), active="system")

    # addresses from before the navigation was rebuilt: old links and bookmarks still arrive
    for old, new in (("/control-room", "/"), ("/schedule", "/calendar"), ("/plan", "/ideas"), ("/review", "/inbox"), ("/analytics", "/measure")):
        app.add_api_route(old, (lambda n: lambda p=Depends(person, scope="function"): RedirectResponse(n, 307))(new), methods=["GET"], include_in_schema=False)

    @app.get("/calendar", response_class=HTMLResponse)
    def calendar(view: str = "week", start: str = "", to: str = "", p=Depends(person, scope="function")):
        from . import calendar_page
        conn, me, u = uid(p)
        return render(conn, u, title="Calendar", body=calendar_page.page(conn, me, view=view, start=start, to=to), active="calendar")

    @app.get("/videos", response_class=HTMLResponse)
    def videos(state: str = "", p=Depends(person, scope="function")):
        from . import videos_page
        conn, me, u = uid(p)
        return render(conn, u, title="Videos", body=videos_page.page(conn, me, state=state), active="videos")

    @app.get("/ideas", response_class=HTMLResponse)
    def ideas(show: str = "open", p=Depends(person, scope="function")):
        from . import ideas_page
        conn, me, u = uid(p)
        return render(conn, u, title="Ideas", body=ideas_page.page(conn, me, show=show), active="ideas")

    @app.get("/ideas/compare", response_class=HTMLResponse)
    def ideas_compare(p=Depends(person, scope="function")):
        from . import ideas_page
        conn, me, u = uid(p)
        return render(conn, u, title="Compare two ideas", body=ideas_page.compare_page(conn, me), active="ideas", crumbs=[("Compare two ideas", None)])

    @app.get("/ideas/{iid}", response_class=HTMLResponse)
    def idea(iid: str, p=Depends(person, scope="function")):
        from . import ideas_page
        conn, me, u = uid(p)
        got = ideas_page.one(conn, me, iid)
        if got is None:
            raise HTTPException(404, "no such idea")
        return render(conn, u, title=got[1]["working_title"], body=got[0], active="ideas", channel=got[1]["channel_id"], crumbs=[(got[1]["working_title"], None)])

    @app.get("/winning-videos", response_class=HTMLResponse)
    def winning(p=Depends(person, scope="function")):
        from .. import postplan
        conn, me, u = uid(p)
        return render(conn, u, title="Winning videos", body=postplan.templates_page(conn, me), active="templates")

    @app.get("/api/v1/search")
    def api_search(q: str = Query("", max_length=80), p=Depends(person, scope="function")):
        conn, me, u = uid(p)
        if len(q.strip()) < 2:
            return {"groups": []}
        return search(conn, u, q.strip())

    @app.post("/api/v1/notifications/read", **post)
    def read_all(p=Depends(person, scope="function")):
        conn, me, u = uid(p)
        vis = _vis(conn, u)
        scope, args = ("", []) if vis is None else (" and (channel_id is null or channel_id = any(%s))", [list(vis)])
        n = conn.execute("update notification set read_at = now() where read_at is null" + scope, args).rowcount
        return {"marked": n}

    @app.get("/channels", response_class=HTMLResponse)
    def channels(p=Depends(person, scope="function")):
        conn, me, u = uid(p)
        return render(conn, u, title="Channels and connections", body=channels_body(conn, me), active="channels")

    def one(conn, u, ch_id):
        from .. import board
        c = next((c for c in board.channels(conn, u) if str(c["id"]) == ch_id), None)
        if c is None:
            raise HTTPException(404, "no such channel")
        return c

    @app.get("/channels/{ch_id}", response_class=HTMLResponse)
    def channel(ch_id: str, p=Depends(person, scope="function")):
        from . import overview
        conn, me, u = uid(p)
        c = one(conn, u, ch_id)
        return render(conn, u, title=c["name"], body=overview.channel_page(conn, me, c), active="home", channel=c["id"])

    @app.get("/channels/{ch_id}/ideas/compare", response_class=HTMLResponse)
    def channel_compare(ch_id: str, p=Depends(person, scope="function")):
        from . import ideas_page
        conn, me, u = uid(p)
        c = one(conn, u, ch_id)
        return render(conn, u, title="Compare two ideas", body=ideas_page.compare_page(conn, me, c["id"]), active="ideas", channel=c["id"], crumbs=[("Compare two ideas", None)])

    @app.get("/channels/{ch_id}/{area}", response_class=HTMLResponse)
    def channel_area(ch_id: str, area: str, request: Request, p=Depends(person, scope="function")):
        """One area of one channel. The same page as for all channels, held to this one."""
        from .. import api, postplan
        from ..opportunity import web as opp
        from ..publishing import web as pub
        from ..review import inbox, web as rev
        from . import calendar_page, ideas_page, overview, videos_page
        conn, me, u = uid(p)
        c, q = one(conn, u, ch_id), request.query_params
        cid = c["id"]
        ws = me["workspace_id"]
        pages = {"calendar": ("Calendar", "calendar", lambda: calendar_page.page(conn, me, view=q.get("view", "week"), start=q.get("start"), to=q.get("to"), channel=cid)),
                 "videos": ("Videos", "videos", lambda: videos_page.page(conn, me, state=q.get("state", ""), channel=cid)),
                 "ideas": ("Ideas", "ideas", lambda: ideas_page.page(conn, me, show=q.get("show", "open"), channel=cid)),
                 "review": ("Review", "review", lambda: rev.render_inbox(inbox.items(conn, store, ws, channels={cid}, one=True), conn, me, cid)),
                 "publishing": ("Publishing", "publishing", lambda: pub.render(conn, me, cid)),
                 "analytics": ("Analytics", "analytics", lambda: api.render_dashboard(conn, me, cid)),
                 "lessons": ("Experiments and lessons", "learning", lambda: opp.render_learning(conn, ("person", u), cid)),
                 "settings": ("Channel settings", "channel-settings", lambda: overview.channel_settings(conn, me, c))}
        if area not in pages:
            raise HTTPException(404, "no such page")
        title, active, body = pages[area]
        return render(conn, u, title=title, body=body(), active=active, channel=cid)

    @app.get("/activity", response_class=HTMLResponse)
    def activity(prefix: str = "", p=Depends(person, scope="function")):
        conn, me, u = uid(p)
        body = (activity_body(conn, prefix.strip()[:20]) if me["role"] == "owner" else
                header("Activity log") + callout("The full audit log is shown to the owner", "It holds every channel's actions; ask the owner"
                                             " if you need an entry.", tone="info", ic="lock"))
        return render(conn, u, title="Activity log", body=body, active="activity")

    @app.get("/assets", response_class=HTMLResponse)
    def assets(p=Depends(person, scope="function")):
        conn, me, u = uid(p)
        return render(conn, u, title="Assets and rights", body=assets_body(conn), active="assets")

    @app.get("/settings", response_class=HTMLResponse)
    def settings(p=Depends(person, scope="function")):
        conn, me, u = uid(p)
        return render(conn, u, title="Global settings", body=settings_body(conn, u, me), active="settings")
