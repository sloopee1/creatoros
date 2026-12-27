"""Shell routes: static assets, global search, notifications, the home control room, and the overview pages that
had no screen before (channels, activity, assets, settings). Every figure comes from CreatorOS's own records; where
there is no legitimate source the page says so instead of showing a number."""
from __future__ import annotations

import datetime as dt
import json
import pathlib

from fastapi import Depends, HTTPException, Query
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from .. import auth, finance, policy
from ..opportunity.common import visible_channels
from . import charts as CH
from .components import (Raw, badge, button, callout, card, e, empty, feed, grid, header, kv, link, meter, num, raw, section,
                         short_id, stat, status, table, tabs, time_rel)
from .icons import icon
from .identity_block import identity_block
from .shell import page

STATIC = pathlib.Path(__file__).parent / "static"


def render(conn, user_id, *, title, body, active=None, crumbs=None) -> HTMLResponse:
    return HTMLResponse(page(conn, user_id, title=title, body=body, active=active, crumbs=crumbs))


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
}


def humanise(action):
    if action in ACTION_WORDS:
        return ACTION_WORDS[action]
    head = action.split(".")[0]
    ic = {"production": "clapperboard", "review": "inbox", "publish": "send", "variant": "layers", "autonomy": "gauge", "idea": "lightbulb",
          "opportunity": "radar", "trial": "flask-conical", "lesson": "book-open", "pipeline": "workflow", "auth": "user", "youtube": "tv",
          "policy": "shield-check", "voice": "mic", "glossary": "languages", "derivative": "split", "readiness": "badge-check"}.get(head, "activity")
    tone = "bad" if any(w in action for w in ("fail", "refus", "denied", "reject", "stop")) else "info"
    return ic, tone, action.replace("_", " ").replace(".", ": ", 1)


def _who(conn, kind, ref, cache):
    if kind != "person":
        return "CreatorOS" if kind == "step" else kind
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
        out.append((ic, tone, raw(f"<b>{e(who)}</b> {e(words)} <span class=faint>· {e(r['action'])}</span>"), r["at"]))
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
    today = dt.date.today()
    rows = conn.execute("select period_start, value, is_sample from metric_value where channel_id = %s and yt_video_id = '' and"
                        " metric = 'views' and grain = 'day' and dimension = '' and period_start >= %s order by period_start",
                        (ch_id, today - dt.timedelta(days=days))).fetchall()
    by = {r["period_start"]: float(r["value"]) for r in rows}
    labels = [(today - dt.timedelta(days=days - k)) for k in range(days)]
    return [by.get(d) for d in labels], labels, any(r["is_sample"] for r in rows), bool(rows)


def home_body(conn, store, user_id, me):
    vis = _vis(conn, user_id)
    chans = [c for c in auth.channels_for(conn, user_id)]
    name = conn.execute("select display_name from user_account where id = %s", (user_id,)).fetchone()
    att = attention(conn, vis)
    now = dt.datetime.now().astimezone()
    out = [header(f"Control room", eyebrow=now.strftime("%A %-d %B"),
                  lede=f"Hello {name['display_name'] if name and name['display_name'] else ''}. What is happening, what needs you,"
                       " and whether CreatorOS is running correctly.", ic=None,
                  actions=button("Search", ic="search", onclick="document.querySelector('.search-trigger').click()") +
                  button("New idea", ic="plus", kind="primary", href="/plan"))]
    # 1. what needs attention
    if att:
        rows = "".join(
            f'<li style="display:flex;gap:12px;align-items:center;padding:12px 16px;border-bottom:1px solid var(--line)">'
            f'<span class="feed"><span class="ico {t}" style="width:30px;height:30px">{icon(ic, 16)}</span></span>'
            f'<div class="grow"><b style="color:var(--text);font-weight:600">{e(ti)}</b><div class="meta">{e(d)}</div></div>'
            + (button(lab, size="sm", onclick="document.querySelector('.top [aria-label^=Notifications]').click()") if href == "#bell" else
               button(lab, href=href, size="sm", kind="primary" if t == "bad" else "")) + '</li>' for t, ic, ti, d, href, lab in att)
        out.append(card(f'<ul style="list-style:none;margin:0;padding:0">{rows}</ul>', title="Needs your attention", ic="triangle-alert",
                        flush=True, cls="attn" if any(a[0] == "bad" for a in att) else "warn", sub=f"{len(att)} item{'s' if len(att) != 1 else ''}"))
    else:
        out.append(callout("Nothing needs you right now", "No open requests, failures, stuck connections or decisions waiting.", tone="ok"))
    # 2. headline numbers (all counted from records)
    running = conn.execute("select count(*) as n from production where status = 'running'").fetchone()["n"]
    ready = sum(1 for r in _latest_readiness(conn) if r["state"] == "ready_for_approval" and _in(vis, r["channel_id"]))
    runs = conn.execute("select count(*) filter (where status = 'running') as r, count(*) filter (where status = 'waiting_human') as w"
                        " from autonomy_run").fetchone()
    cap = finance.current_cap(conn, "USD")
    spent = finance.month_spend(conn, "USD")
    out.append(Raw('<div style="height:16px"></div>'))
    out.append(grid(
        stat("Rendering now", num(running), ic="clapperboard", sub="productions in progress", href="/productions"),
        stat("Waiting for your decision", num(ready), ic="badge-check", sub="passed their checks and review", href="/inbox",
             tone="warn" if ready else ""),
        stat("Supervised runs", num(runs["r"] + runs["w"]), ic="gauge", sub=f"{runs['w']} waiting for a person" if runs["w"] else "none waiting",
             href="/autonomy", tone="warn" if runs["w"] else ""),
        stat("Spend this month", Raw(f"US${spent / 1e6:,.2f}"), ic="wallet",
             sub=f"cap US${cap / 1e6:,.2f}" if cap is not None else "no budget set: nothing paid is allowed", href="/settings",
             tone="bad" if cap is not None and spent > cap else ""),
        cols=4))
    # 3. idea -> published flow
    ideas = conn.execute("select count(*) filter (where status in ('candidate', 'proposed', 'new', 'draft')) as c, count(*) as n from idea"
                         ).fetchone() if _cols(conn, "idea") else {"c": 0, "n": 0}
    slots = conn.execute("select count(*) as n from calendar_slot where publish_date >= current_date").fetchone()["n"]
    states = {}
    for r in _latest_readiness(conn):
        states[r["state"]] = states.get(r["state"], 0) + 1
    pubs = conn.execute("select count(*) as n from publication").fetchone()["n"]
    approved = conn.execute("select count(*) as n from (select distinct on (subject_id) decision from approval where subject_type = 'video'"
                            " order by subject_id, created_at desc) a where decision = 'approved'").fetchone()["n"]
    flow = [("Ideas", ideas["n"], "/plan"), ("On the calendar", slots, "/plan"), ("Rendering", running, "/productions"),
            ("In review", sum(v for k, v in states.items() if k in ("not_reviewed", "in_review", "changes_requested", "blocked")), "/inbox"),
            ("Approved", approved, "/productions"), ("Published", pubs, "/measure")]
    fl = "".join((f'<span class="arrow">{icon("chevron-right", 16)}</span>' if k else "") +
                 f'<a class="stage" href="{h}" style="color:inherit;text-decoration:none"><div class="n">{n}</div><div class="t">{e(t)}</div></a>'
                 for k, (t, n, h) in enumerate(flow))
    out.append(section("From idea to published", card(f'<div class="flow">{fl}</div>'),
                       sub="Counted from ideas, the calendar, productions, review records and publications."))
    # 4. channels and upcoming
    ch_cards = []
    for c in chans:
        vals, labels, smp, has = channel_views(conn, c["id"])
        tot = sum(v for v in vals if v is not None)
        g = conn.execute("select status from youtube_grant where channel_id = %s and access = 'read' order by created_at desc limit 1",
                         (c["id"],)).fetchone()
        body = (f'<div class="row" style="justify-content:space-between"><b>{e(c["name"])}</b>'
                f'{status(g["status"]) if g else badge("not connected", "idle", ic="unplug")}</div>'
                + (f'<div class="row" style="margin-top:8px;align-items:baseline"><span class="num" style="font-size:22px;font-weight:600">'
                   f'{tot:,.0f}</span><span class="meta">views, last 28 days</span>{badge("sample", "warn", cls="sample") if smp else ""}</div>'
                   f'{CH.spark(vals, title="daily views, 28 days")}' if has else
                   '<p class="meta" style="margin-top:8px">No analytics ingested for this channel, so no views are shown.</p>'))
        ch_cards.append(f'<a class="card" href="/channels/{c["id"]}" style="padding:16px">{body}</a>')
    up = conn.execute("select s.publish_date, s.status, i.working_title, c.name as ch, s.channel_id from calendar_slot s left join idea i on"
                      " i.id = s.idea_id left join channel c on c.id = s.channel_id where s.publish_date >= current_date order by"
                      " s.publish_date limit 8").fetchall()
    up = [u for u in up if _in(vis, u["channel_id"])]
    up_html = table(["Date", "Video", "Channel", "Status"], [
        [Raw(f'<span class="num">{u["publish_date"]:%a %-d %b}</span>'), u["working_title"] or "untitled", u["ch"] or "", status(u["status"])]
        for u in up], empty_state=empty("Nothing scheduled", "Slots appear when ideas are put on the calendar.", ic="calendar", compact=True,
                                        actions=button("Open the calendar", href="/plan", size="sm")))
    out.append(section("Channels and what is next", Raw(
        f'<div class="grid g-main"><div class="grid g2">{"".join(ch_cards) or card(empty("No channels you can reach", "An owner grants channel access in settings.", ic="tv", compact=True))}</div>'
        f'{card(up_html, title="Upcoming on the calendar", ic="calendar", flush=True, actions=link("/plan", "Calendar"))}</div>')))
    # 5. active work + activity
    act = conn.execute("select p.id, p.title, p.status, p.created_at, p.channel_id, (select count(*) from step_run s where s.production_id = p.id"
                       " and s.status in ('done', 'reused')) as done, (select count(*) from step_run s where s.production_id = p.id) as total"
                       " from production p where p.status in ('running', 'held') order by p.created_at desc limit 6").fetchall()
    act_rows = [[link(f"/review/{a['id']}", a["title"]), status(a["status"]),
                 Raw(f'<div style="min-width:120px">{CH_progress(a)}</div>'), time_rel(a["created_at"])] for a in act if _in(vis, a["channel_id"])]
    out.append(section("Activity", Raw(
        '<div class="grid g2">' +
        card(table(["Production", "Status", "Steps", "Started"], act_rows,
                   empty_state=empty("Nothing rendering", "Productions appear here while their steps run on a worker.", ic="clapperboard",
                                     compact=True)), title="Rendering now", ic="clapperboard", flush=True, actions=link("/productions", "All")) +
        (card(feed(activity_items(conn, 10)), title="Recent actions", ic="history", flush=True, actions=link("/activity", "Audit log"))
         if me.get("role") == "owner" else card(empty("The audit log is shown to the owner", "Your own actions are recorded there too.",
                                                      ic="history", compact=True), title="Recent actions", ic="history")) +
        "</div>")))
    # 6. system health + learning
    w = conn.execute("select count(*) filter (where revoked_at is null and last_seen_at > now() - interval '2 minutes') as live,"
                     " count(*) filter (where revoked_at is null) as total from worker").fetchone()
    q = {r["status"]: r["n"] for r in conn.execute("select status, count(*) as n from task where created_at > now() - interval '7 days'"
                                                  " group by status")}
    from ..publishing import controls
    sys_kv = kv([
        ("Publishing", badge("locked", "locked") if controls.locked(conn) else badge("unlocked", "bad")),
        ("Stop switch", badge("engaged", "bad", ic="octagon") if conn.execute("select * from (select distinct on (channel_id) channel_id, state, reason, created_at from stop_switch order by channel_id,"
                        " created_at desc, id desc) s where state = 'engaged' order by channel_id nulls first limit 1").fetchone()
         else badge("off", "ok", ic="circle-check")),
        ("Workers", Raw(f'{num(w["live"])} live of {num(w["total"])} registered')),
        ("Task queue, 7 days", Raw(" ".join(f'{badge(f"{k} {n}", "bad" if k == "failed" else "idle")}' for k, n in sorted(q.items())) or "empty")),
        ("Budget", f"US${spent / 1e6:,.2f} of US${cap / 1e6:,.2f}" if cap is not None else "no budget set (US$0: nothing paid runs)"),
    ])
    tri = {r["status"]: r["n"] for r in conn.execute("select status, count(*) as n from trial group by status")}
    les = {r["status"]: r["n"] for r in conn.execute("select status, count(*) as n from lesson_card group by status")}
    learn = kv([
        ("Experiments running", num(tri.get("running", 0))), ("Awaiting approval", num(tri.get("awaiting_approval", 0))),
        ("Finished", num(tri.get("completed", 0) + tri.get("inconclusive", 0))),
        ("Lessons adopted", num(les.get("adopted", 0))), ("Lessons to review", num(les.get("proposed", 0) + les.get("in_review", 0))),
    ])
    out.append(section("System and learning", Raw(
        '<div class="grid g2">' + card(sys_kv, title="Is CreatorOS running correctly?", ic="server", actions=link("/autonomy", "Automation")) +
        card(learn, title="Experiments and lessons", ic="flask-conical", actions=link("/experiments", "Experiments")) + "</div>")))
    return "".join(out)


def CH_progress(a):
    from .components import progress
    if not a["total"]:
        return Raw('<span class="meta">waiting for a worker</span>')
    return Raw(f'{progress(a["done"] / a["total"], label="steps done")}<div class="meta num">{a["done"]} of {a["total"]} steps</div>')


def _cols(conn, t):
    return conn.execute("select to_regclass(%s) is not null as ok", (t,)).fetchone()["ok"]


# -- channels -------------------------------------------------------------------------------------------------------------

def channels_body(conn, user_id):
    chans = auth.channels_for(conn, user_id)
    rows = []
    for c in chans:
        g = conn.execute("select status, last_ok_at from youtube_grant where channel_id = %s and access = 'read' order by created_at desc"
                         " limit 1", (c["id"],)).fetchone()
        mode = policy._mode(conn, c["id"], "production.start")
        prods = conn.execute("select count(*) filter (where status = 'running') as r, count(*) as n from production where channel_id = %s",
                             (c["id"],)).fetchone()
        pubs = conn.execute("select count(*) as n from publication where channel_id = %s", (c["id"],)).fetchone()["n"]
        rows.append([link(f"/channels/{c['id']}", c["name"]), status(g["status"]) if g else badge("not connected", "idle", ic="unplug"),
                     badge(mode, "info" if mode != "manual" else "idle", ic="gauge"), num(prods["n"]), num(prods["r"]), num(pubs)])
    return header("Channels", lede="Every channel you can reach: its YouTube connection, operating mode and work.", ic=None) + card(
        table(["Channel", "YouTube (read)", "Mode", "Productions", "Rendering", "Published"], rows, numeric=(3, 4, 5),
              empty_state=empty("No channels you can reach", "An owner grants access to channels. Ask the workspace owner.", ic="tv")),
        flush=True)


def channel_body(conn, store, user_id, ch_id):
    c = conn.execute("select * from channel where id = %s", (ch_id,)).fetchone()
    if c is None or not auth.may_reach_channel(conn, user_id, c["id"]):
        raise HTTPException(404, "no such channel")
    g = conn.execute("select * from youtube_grant where channel_id = %s order by created_at desc", (c["id"],)).fetchall()
    mode = policy._mode(conn, c["id"], "production.start")
    vals, labels, smp, has = channel_views(conn, c["id"], 28)
    chart = CH.line([{"name": "Views", "values": vals, "slot": 1}], [f"{d:%-d %b}" for d in labels], unit=" views",
                    title=f"Daily views for {c['name']}, last 28 days", empty_title="No analytics for this channel",
                    empty_body="Connect this channel on the Analytics page and fetch; nothing is estimated here.")
    vids = conn.execute("select p.*, (select state from readiness_record r where r.production_id = p.id order by created_at desc limit 1)"
                        " as rstate from production p where channel_id = %s order by created_at desc limit 12", (c["id"],)).fetchall()
    vid_rows = [[link(f"/review/{v['id']}", v["title"]), status(v["status"]), status(v["rstate"]) if v["rstate"] else badge("no review", "idle"),
                 time_rel(v["created_at"])] for v in vids]
    up = conn.execute("select s.publish_date, s.status, i.working_title from calendar_slot s left join idea i on i.id = s.idea_id where"
                      " s.channel_id = %s and s.publish_date >= current_date order by s.publish_date limit 8", (c["id"],)).fetchall()
    people = conn.execute("select u.display_name, u.email, m.role from membership m join user_account u on u.id = m.user_id where"
                          " m.revoked_at is null order by m.role").fetchall()
    access = [[p["display_name"] or p["email"], badge(p["role"], "info" if p["role"] == "owner" else "idle", ic="user"),
               "all channels" if p["role"] == "owner" else "granted per channel"] for p in people]
    auths = conn.execute("select distinct on (action) action, max_per_day, revoked from mode_authorisation where channel_id = %s order by"
                         " action, created_at desc", (c["id"],)).fetchall()
    conn_rows = [[x["access"], status(x["status"]), time_rel(x["last_ok_at"]), e(x["last_error"] or "")] for x in g]
    body = header(c["name"], eyebrow="Channel", badges=" " + badge(mode, "info", ic="gauge") + (" " + badge("sample", "warn", cls="sample") if c["is_sample"] else ""),
                  lede=f"YouTube channel id {c['youtube_channel_id'] or 'not linked'}.",
                  actions=button("Analytics", href="/measure", ic="chart-line") + button("Ideas", href="/plan", ic="lightbulb"))
    body += grid(card(chart, title="Views, last 28 days", ic="chart-line", sub="first-party YouTube Analytics" + (" · sample data" if smp else "")),
                 card(kv([("Operating mode", badge(mode, "info", ic="gauge")),
                          ("Authorised system steps", ", ".join(f"{a['action']} ({a['max_per_day']}/day)" for a in auths if not a["revoked"]) or "none"),
                          ("YouTube read", status(g[0]["status"]) if g else "not connected"),
                          ("Upcoming slots", num(len(up)))]), title="Control", ic="gauge"), cols=2, cls="g-main")
    body += identity_block(c["name"], c["profile"])
    body += section("Recent videos", card(table(["Video", "Render", "Review", "Created"], vid_rows,
                                                empty_state=empty("No videos yet", "Productions for this channel appear here.", ic="clapperboard",
                                                                  compact=True)), flush=True))
    body += section("Connections and people", grid(
        card(table(["Access", "Status", "Last OK", "Last error"], conn_rows,
                   empty_state=empty("Not connected", "The owner connects YouTube read-only from the Analytics page.", ic="unplug", compact=True)),
             title="YouTube connections", ic="link", flush=True),
        card(table(["Person", "Role", "Channel access"], access), title="Who can work here", ic="users", flush=True), cols=2))
    return body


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
    return (header("Activity", lede="Every action by people and by CreatorOS, from the hash-chained audit log. Newest first.") + integ +
            f'<div class="row" style="margin-bottom:12px">{chips}</div>' +
            card(feed(activity_items(conn, 80, prefix or None)), flush=True))


def assets_body(conn):
    rows = conn.execute("select a.*, (select count(*) from production p where a.id = any(p.asset_ids)) as used from asset a order by"
                        " created_at desc limit 300").fetchall()
    def rights(a):
        t = "ok" if a["verification"] == "verified" else "bad" if a["verification"] == "rejected" else "warn"
        return badge(f"{a['rights_basis']}, {a['verification']}", t, ic="shield-check")
    return (header("Assets", lede="Every registered asset with its rights basis, verification and use. Assets are registered by the"
                                  " production tools; rights are checked before anything renders.") +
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
    return (header("Settings", lede="Workspace, people, money, capacity, notifications and safety controls. Changes that matter go through"
                                    " the owner and are written to the audit log.") +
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
    add("Videos", "clapperboard", [{"title": r["title"], "url": f"/review/{r['id']}", "meta": r["status"]} for r in conn.execute(
        "select id, title, status, channel_id from production where title ilike %s order by created_at desc limit 20", (like,)) if _in(vis, r["channel_id"])])
    add("Ideas", "lightbulb", [{"title": r["working_title"], "url": "/plan", "meta": r["status"]} for r in conn.execute(
        "select working_title, status, channel_id from idea where working_title ilike %s limit 20", (like,)) if _in(vis, r["channel_id"])])
    add("Opportunities", "radar", [{"title": r["name"], "url": f"/opportunities/{r['id']}", "meta": r["status"]} for r in conn.execute(
        "select id, name, status, channel_id from opportunity where name ilike %s limit 20", (like,)) if _in(vis, r["channel_id"])])
    add("Derivatives & languages", "layers", [{"title": r["title"], "url": f"/variants/{r['id']}", "meta": f"{r['kind']} · {r['status']}"}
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

    @app.get("/control-room", response_class=HTMLResponse)
    def home(p=Depends(person, scope="function")):
        conn, me, u = uid(p)
        return render(conn, u, title="Control room", body=home_body(conn, store, u, me), active="home")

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
        return render(conn, u, title="Channels", body=channels_body(conn, u), active="channels")

    @app.get("/channels/{ch_id}", response_class=HTMLResponse)
    def channel(ch_id: str, p=Depends(person, scope="function")):
        conn, me, u = uid(p)
        try:
            body = channel_body(conn, store, u, ch_id)
        except (ValueError, TypeError):
            raise HTTPException(404, "no such channel") from None
        name = conn.execute("select name from channel where id = %s", (ch_id,)).fetchone()["name"]
        return render(conn, u, title=name, body=body, active="channels", crumbs=[(name, "")])

    @app.get("/activity", response_class=HTMLResponse)
    def activity(prefix: str = "", p=Depends(person, scope="function")):
        conn, me, u = uid(p)
        body = (activity_body(conn, prefix.strip()[:20]) if me["role"] == "owner" else
                header("Activity") + callout("The full audit log is shown to the owner", "It holds every channel's actions; ask the owner"
                                             " if you need an entry.", tone="info", ic="lock"))
        return render(conn, u, title="Activity", body=body, active="activity")

    @app.get("/assets", response_class=HTMLResponse)
    def assets(p=Depends(person, scope="function")):
        conn, me, u = uid(p)
        return render(conn, u, title="Assets", body=assets_body(conn), active="assets")

    @app.get("/settings", response_class=HTMLResponse)
    def settings(p=Depends(person, scope="function")):
        conn, me, u = uid(p)
        return render(conn, u, title="Settings", body=settings_body(conn, u, me), active="settings")
