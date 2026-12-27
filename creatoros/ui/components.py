"""Server-side components. Every page builds its markup from these, so the whole application shares one visual
language. Each returns an HTML string; all text passes through `e()` (escape) unless a parameter is documented as
already-built HTML (`*_html` or a value from another component)."""
from __future__ import annotations

import datetime as dt
import html
import json
import re

from .. import clock
from .icons import icon

e = lambda x: html.escape(str(x if x is not None else ""))  # noqa: E731


class Raw(str):
    """Already-built HTML (a component's output)."""


def raw(x) -> Raw:
    return Raw(x)


def _h(x) -> str:
    return x if isinstance(x, Raw) else e(x)


# -- status vocabulary: one meaning per colour, always with an icon and a word -----------------------------------------
TONE_ICON = {"ok": "circle-check", "warn": "triangle-alert", "bad": "octagon-alert", "info": "info", "idle": "circle-dashed",
             "locked": "lock", "live": "loader-circle"}
STATUS = {  # status word -> tone
    "approved": "ok", "done": "ok", "completed": "ok", "pass": "ok", "passed": "ok", "verified": "ok", "active": "ok",
    "ready_for_approval": "info", "production_ready": "ok", "evidence_backed": "ok", "recommended": "ok", "adopted": "ok",
    "confirmed": "ok", "published": "ok", "scheduled": "info", "uploaded": "info", "live": "ok", "resolved": "ok",
    "running": "info", "producing": "info", "validating": "info", "in_review": "info", "in_progress": "info", "queued": "idle",
    "planned": "idle", "proposed": "idle", "draft": "idle", "hypothesis": "idle", "validating_opportunity": "info",
    "awaiting_approval": "warn", "needs_approval": "warn", "waiting_human": "warn", "changes_requested": "warn", "not_reviewed": "warn",
    "pending": "warn", "warn": "warn", "held": "warn", "paused": "warn", "tentative": "warn", "inconclusive": "warn",
    "partially_completed": "warn", "engineering_complete": "warn", "open": "warn", "expired": "idle",
    "blocked": "bad", "failed": "bad", "fail": "bad", "rejected": "bad", "refused": "bad", "stopped": "bad", "error": "bad",
    "cancelled": "idle", "archived": "idle", "skipped": "idle", "withdrawn": "idle", "retired": "idle", "not_run": "idle",
    "warning": "warn", "decision_needed": "warn", "needs_changes": "warn", "waiting": "warn", "uncertain": "warn",
    "not_checked": "idle", "short": "warn", "over": "bad", "on_target": "ok", "full": "ok", "needs_person": "warn", "low_confidence": "warn", "complete": "ok", "succeeded": "ok", "ok": "ok",
    "locked": "locked", "critical": "bad", "major": "warn", "minor": "idle", "unknown": "idle", "off": "idle",
}


# database words that say nothing to a person, and what they mean
WORDS = {"engineering_complete": "Made, not reviewed", "production_ready": "Ready to publish", "waiting_human": "Waits for you", "changes_requested": "Changes asked for", "not_reviewed": "Not reviewed",
         "in_review": "In review", "ready_for_approval": "Ready for your approval", "awaiting_approval": "Waits for approval", "active": "Connected", "done": "Done", "held": "On hold"}


def tone_of(status) -> str:
    return STATUS.get(str(status or "").lower().strip().replace(" ", "_").replace("-", "_"), "idle")


def badge(text, tone=None, *, ic=None, title=None, cls="") -> str:
    tone = tone or tone_of(text)
    word = str(text)
    if word.replace("_", "").isalpha():              # a status token such as ready_for_approval reads as words
        word = WORDS.get(word, word.replace("_", " "))
    word = re.sub(r"(?<=[a-z])_(?=[a-z])", " ", word)
    word = word[:1].upper() + word[1:]
    i = icon(ic or TONE_ICON.get(tone, "circle-dashed"), 13)
    t = f' title="{e(title)}"' if title else ""
    return Raw(f'<span class="badge {tone} {cls}"{t}>{i}{e(word)}</span>')


def status(value, *, title=None) -> str:
    """A status badge from a status word, using the shared vocabulary."""
    return badge(value, tone_of(value), title=title)


def sample_badge() -> str:
    return Raw('<span class="badge sample" title="Demonstration data, not real performance">Sample</span>')


def dot(tone="idle", label=None) -> str:
    lab = f'<span class="sr-only">{e(label)}</span>' if label else ""
    return Raw(f'<span class="dot {tone}" aria-hidden="{str(not label).lower()}"></span>{lab}')


def time_rel(t) -> str:
    """A time, shown relative ('3 hours ago') with the exact time on hover; plain text if JavaScript is off."""
    if not t:
        return Raw('<span class="faint">never</span>')
    if isinstance(t, str):
        try:
            t = dt.datetime.fromisoformat(t)
        except ValueError:
            return e(t)
    if isinstance(t, dt.date) and not isinstance(t, dt.datetime):
        return Raw(f'<time datetime="{t.isoformat()}">{clock.day(t)}</time>')
    return Raw(f'<time data-rel datetime="{t.isoformat()}" title="{e(clock.full(t))}">{clock.at(t)}</time>')


def num(v, digits=0, unit="") -> str:
    if v is None:
        return Raw('<span class="faint" title="No data">—</span>')
    if isinstance(v, (int, float)):
        s = f"{v:,.{digits}f}"
    else:
        s = str(v)
    return Raw(f'<span class="num">{e(s)}{e(unit)}</span>')


def short_id(x) -> str:
    s = str(x or "")
    return Raw(f'<code title="{e(s)}">{e(s[:8])}</code>') if s else Raw('<span class="faint">—</span>')


def link(href, text, *, cls="") -> str:
    return Raw(f'<a href="{e(href)}" class="{cls}">{_h(text)}</a>')


# -- buttons -------------------------------------------------------------------------------------------------------------

def button(label, *, act=None, body=None, kind="", size="", ic=None, href=None, confirm=None, form=None, done=None,
           go=None, onclick=None, disabled=False, title=None, attrs="") -> str:
    """A button. `act` posts JSON to that URL (with the same-site header) and shows the result; `confirm` asks first
    ({title, body, confirmLabel, danger}); `form` asks for fields first ({title, body, fields:[{name,label,...}]})."""
    cls = " ".join(x for x in ("btn", kind, size, "icon" if (ic and not label) else "") if x)
    inner = (icon(ic, 15) if ic else "") + (f"<span>{_h(label)}</span>" if label else "")
    a = attrs
    if title:
        a += f' title="{e(title)}"' + ("" if label else f' aria-label="{e(title)}"')
    if href:
        return Raw(f'<a class="{cls}" href="{e(href)}"{a}>{inner}</a>')
    if act:
        a += f' data-act="{e(act)}"'
        if body is not None:
            a += f" data-body='{e(json.dumps(body, default=str))}'"
        if confirm:
            if isinstance(confirm, str):
                confirm = {"title": confirm}
            a += f" data-confirm='{e(json.dumps(confirm))}'"
        if form:
            a += f" data-form='{e(json.dumps(form))}'"
        if done:
            a += f' data-done="{e(done)}"'
        if go:
            a += f' data-go="{e(go)}"'
    if onclick:
        a += f' onclick="{e(onclick)}"'
    if disabled:
        a += ' disabled aria-disabled="true"'
    return Raw(f'<button type="button" class="{cls}"{a}>{inner}</button>')


def menu(label_html, items, *, kind="ghost", size="sm", up=False, title="More actions") -> str:
    """A dropdown. items: list of (label, href) or Raw menuitem HTML, or None for a separator."""
    rows = []
    for it in items:
        if it is None:
            rows.append('<div class="sep" role="separator"></div>')
        elif isinstance(it, Raw):
            rows.append(it)
        else:
            rows.append(f'<a role="menuitem" href="{e(it[1])}">{e(it[0])}</a>')
    return Raw(f'<div class="menu{" up" if up else ""}"><button type="button" class="btn {kind} {size}" data-menu aria-haspopup="menu"'
               f' aria-expanded="false" aria-label="{e(title)}">{label_html}</button><div role="menu">{"".join(rows)}</div></div>')


# -- page structure ------------------------------------------------------------------------------------------------------

def header(title, *, lede=None, eyebrow=None, actions="", badges="", ic=None) -> str:
    i = icon(ic, 22) if ic else ""
    return Raw(f'<header class="ph"><div class="ttl">{f"<div class=eyebrow>{e(eyebrow)}</div>" if eyebrow else ""}'
               f'<h1>{i}{_h(title)}{badges}</h1>{f"<p class=lede>{_h(lede)}</p>" if lede else ""}</div>'
               f'<div class="actions">{actions}</div></header>')


def section(title, body, *, sub=None, actions="", id=None) -> str:
    i = f' id="{e(id)}"' if id else ""
    return Raw(f'<section class="section"{i}><div class="sh"><h2>{_h(title)}</h2>{f"<p>{_h(sub)}</p>" if sub else ""}'
               f'{f"<div class=actions>{actions}</div>" if actions else ""}</div>{body}</section>')


def card(body, *, title=None, ic=None, actions="", foot=None, flush=False, cls="", id=None, sub=None, level=2) -> str:
    head = ""
    if title:
        head = (f'<div class="ch">{icon(ic, 16) if ic else ""}<h{level}>{_h(title)}</h{level}>'
                f'{f"<span class=meta>{_h(sub)}</span>" if sub else ""}{f"<div class=actions>{actions}</div>" if actions else ""}</div>')
    i = f' id="{e(id)}"' if id else ""
    return Raw(f'<div class="card {cls}"{i}>{head}<div class="cb{" flush" if flush else ""}">{body}</div>'
               f'{f"<div class=cf>{_h(foot)}</div>" if foot else ""}</div>')


def grid(*items, cols=3, cls="") -> str:
    return Raw(f'<div class="grid g{cols} {cls}">{"".join(items)}</div>')


def stat(label, value, *, sub=None, ic=None, tone="", href=None, unavailable=None, sample=False) -> str:
    """A headline number. `unavailable` (a reason) replaces the number when there is no legitimate source."""
    v = (f'<div class="val unavailable">{e(unavailable)}</div>' if unavailable is not None else
         f'<div class="val">{_h(value)}</div>')
    inner = (f'<div class="stat {tone}"><div class="lbl">{icon(ic, 15) if ic else ""}{e(label)}{sample_badge() if sample else ""}</div>'
             f'{v}{f"<div class=sub>{_h(sub)}</div>" if sub else ""}</div>')
    if href:
        return Raw(f'<a class="card" href="{e(href)}">{inner}</a>')
    return Raw(f'<div class="card">{inner}</div>')


def kv(pairs) -> str:
    return Raw('<dl class="kv">' + "".join(f"<dt>{_h(k)}</dt><dd>{_h(v)}</dd>" for k, v in pairs if v is not None) + "</dl>")


def callout(title, body="", *, tone="info", ic=None, actions="") -> str:
    return Raw(f'<div class="callout {tone}" role="{"alert" if tone == "bad" else "note"}">{icon(ic or TONE_ICON.get(tone, "info"), 16)}'
               f'<div class="grow"><b>{_h(title)}</b>{f"<p>{_h(body)}</p>" if body else ""}</div>{actions}</div>')


def empty(title, body, *, ic="circle-dashed", actions="", compact=False) -> str:
    """An empty state: what the area is for, why it is empty, what to do next."""
    return Raw(f'<div class="empty{" compact" if compact else ""}"><div class="art">{icon(ic, 24)}</div><h3>{_h(title)}</h3>'
               f'<p>{_h(body)}</p>{f"<div class=row style=justify-content:center>{actions}</div>" if actions else ""}</div>')


def table(head, rows, *, empty_state=None, id=None, dense=False, row_cls=None, filter_placeholder=None, numeric=()) -> str:
    """A data table. head: column labels; rows: lists of cells (text or Raw). row_cls: per-row extra class list.
    numeric: column indexes to right-align. With filter_placeholder, a filter box above it filters the rows."""
    if not rows:
        return empty_state or empty("Nothing here yet", "Rows appear here as soon as there are any.", compact=True)
    tid = id or f"t{abs(hash(tuple(head))) % 10 ** 6}"
    th = "".join(f'<th scope="col"{" class=num" if i in numeric else ""}>{_h(h)}</th>' for i, h in enumerate(head))
    body = []
    for k, r in enumerate(rows):
        rc = f' class="{row_cls[k]}"' if row_cls and row_cls[k] else ""
        body.append(f"<tr{rc}>" + "".join(f'<td{" class=num" if i in numeric else ""}>{_h(c)}</td>' for i, c in enumerate(r)) + "</tr>")
    filt = ""
    if filter_placeholder:
        filt = (f'<div class="toolbar"><label class="filter"><span class="sr-only">{e(filter_placeholder)}</span>{icon("filter", 15)}'
                f'<input class="input sm" type="search" placeholder="{e(filter_placeholder)}" data-filter="#{tid}"></label>'
                f'<span class="meta">{len(rows)} row{"s" if len(rows) != 1 else ""}</span></div>')
    return Raw(f'{filt}<div class="tbl-wrap"><table class="tbl{" dense" if dense else ""}" id="{tid}"><thead><tr>{th}</tr></thead>'
               f'<tbody>{"".join(body)}</tbody></table></div>')


def tabs(items, *, id="tabs") -> str:
    """items: list of (key, label, body_html, count or None). The selected tab is remembered per page."""
    t, p = [], []
    for k, (key, label, body, count) in enumerate(items):
        c = f'<span class="count">{e(count)}</span>' if count is not None else ""
        t.append(f'<button role="tab" id="{id}-{key}" aria-controls="{id}-p-{key}" aria-selected="{str(k == 0).lower()}"'
                 f' tabindex="{0 if k == 0 else -1}">{e(label)}{c}</button>')
        p.append(f'<div role="tabpanel" id="{id}-p-{key}" aria-labelledby="{id}-{key}"{"" if k == 0 else " hidden"}>{body}</div>')
    return Raw(f'<div class="tabs" role="tablist" id="{id}">{"".join(t)}</div>{"".join(p)}')


def progress(frac, *, tone="", label=None) -> str:
    f = max(0.0, min(1.0, float(frac or 0)))
    lab = f' aria-label="{e(label or f"{round(f * 100)}% complete")}"'
    return Raw(f'<div class="progress {tone}" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="{round(f * 100)}"{lab}>'
               f'<span style="width:{f * 100:.1f}%"></span></div>')


def meter(label, used, total, *, unit="", tone=None) -> str:
    frac = (used / total) if total else 0
    tone = tone or ("bad" if frac > 1 else "warn" if frac > .85 else "ok")
    return Raw(f'<div class="meter"><div class="mt"><span>{e(label)}</span><span>{e(f"{used:g}")}{e(unit)} of {e(f"{total:g}")}{e(unit)}</span></div>'
               f'{progress(frac, tone=tone, label=label)}</div>')


def steps(items) -> str:
    """items: list of (label, state, detail) with state in done/cur/bad/wait/todo."""
    lis = []
    for label, state, detail in items:
        ic = {"done": "check", "bad": "x", "wait": "circle-pause", "cur": "loader-circle", "here": "arrow-right"}.get(state)
        lis.append(f'<li class="{"cur" if state == "here" else state}"{" aria-current=step" if state in ("cur", "here") else ""}><div class="bar"></div><div class="st">{icon(ic, 12) if ic else ""}{e(label)}</div>'
                   f'{f"<div class=sd>{_h(detail)}</div>" if detail else ""}</li>')
    return Raw(f'<ol class="steps">{"".join(lis)}</ol>')


def feed(items) -> str:
    """items: list of (icon, tone, html_text, when)."""
    if not items:
        return empty("No activity yet", "Actions people and CreatorOS take appear here, newest first.", ic="history", compact=True)
    return Raw('<ul class="feed">' + "".join(
        f'<li><span class="ico {tone}">{icon(ic, 14)}</span><div class="grow">{_h(text)}</div><span class="when">{time_rel(when)}</span></li>'
        for ic, tone, text, when in items) + "</ul>")


def code_block(text) -> str:
    return Raw(f'<pre>{e(text)}</pre>')


def prose(html_) -> str:
    """Older page fragments (tables, headings) laid out in the house style."""
    return Raw(f'<div class="prose">{html_}</div>')


def sev(severity) -> str:
    ic = {"critical": "octagon-alert", "block": "octagon-alert", "major": "triangle-alert", "changes": "triangle-alert"}.get(severity, "info")
    return Raw(f'<span class="sev {e(severity)}">{icon(ic, 13)}{e(str(severity).replace("_", " "))}</span>')
