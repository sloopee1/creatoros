"""The chat with Claude on screen: a page of its own, and a panel that opens beside any page. The same parts draw both.

Everything Claude writes is escaped first and only then given a few plain shapes (headings, lists, bold, tables, code). Addresses in it
are never links and pictures are never loaded, so text it picked up somewhere cannot send anything anywhere."""
from __future__ import annotations

import re

from .. import chat, clock
from .components import Raw, badge, e
from .icons import icon

LIMITS = ("This is its own chat. It cannot see your chats on claude.ai, and cannot make or change scheduled tasks. It uses the same plan limits as all your other Claude work.")


# -- text -----------------------------------------------------------------------------------------------

def _inline(t: str) -> str:
    keep = []
    t = re.sub(r"`([^`\n]{1,500})`", lambda m: keep.append(m.group(1)) or f"\0{len(keep) - 1}\0", t)
    t = re.sub(r"\[([^\[\]\n]{1,300})\]\((https?://[^)\s]{1,500})\)", r"\1 (\2)", t)
    t = re.sub(r"\*\*(\S(?:[^*\n]*\S)?)\*\*", r"<b>\1</b>", t)
    t = re.sub(r"(?<![\w*])\*(\S(?:[^*\n]*\S)?)\*(?![\w*])", r"<i>\1</i>", t)
    return re.sub(r"\0(\d+)\0", lambda m: f"<code>{keep[int(m.group(1))]}</code>", t)


def words(text: str) -> str:
    """Claude's text as safe HTML."""
    text = chat.OPEN_BLOCK.sub("", chat.BLOCK.sub("", chat.clean(text))).strip()
    out, para, lst, code, rows = [], [], None, None, []

    def shut():
        nonlocal para, lst, rows
        if para:
            out.append("<p>" + "<br>".join(para) + "</p>")
        if lst:
            out.append(f"</{lst}>")
        if rows:
            head, body = (rows[0], rows[1:]) if len(rows) > 1 else ([], rows)
            out.append('<div class="tw"><table class="tbl dense">' + ("<thead><tr>" + "".join(f"<th>{c}</th>" for c in head) + "</tr></thead>" if head else "")
                       + "<tbody>" + "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in body) + "</tbody></table></div>")
        para, lst, rows = [], None, []
    for raw in text.split("\n"):
        if raw.lstrip().startswith("```"):
            if code is None:
                shut()
                code = []
            else:
                out.append("<pre>" + "\n".join(code) + "</pre>")
                code = None
            continue
        ln = e(raw)
        if code is not None:
            code.append(ln)
            continue
        if not ln.strip():
            shut()
        elif m := re.match(r"\s*(#{1,6})\s+(.+)", ln):
            shut()
            out.append(f"<h3>{_inline(m.group(2).strip('# '))}</h3>")
        elif re.fullmatch(r"\s*(-{3,}|\*{3,})\s*", ln):
            shut()
            out.append("<hr>")
        elif ln.strip().startswith("|") and ln.strip().endswith("|") and ln.count("|") > 1:
            if para or lst:
                shut()
            cells = [_inline(c.strip()) for c in ln.strip()[1:-1].split("|")]
            if not all(re.fullmatch(r":?-+:?", c) for c in cells):
                rows.append(cells)
        elif m := re.match(r"\s*(?:([-*•])|(\d+)[.)])\s+(.+)", ln):
            kind = "ul" if m.group(1) else "ol"
            if lst != kind:
                shut()
                out.append(f'<ol start="{m.group(2)}">' if kind == "ol" else "<ul>")
                lst = kind
            out.append(f"<li>{_inline(m.group(3))}</li>")
        else:
            if lst or rows:
                shut()
            para.append(_inline(ln.strip()))
    if code is not None:
        out.append("<pre>" + "\n".join(code) + "</pre>")
    shut()
    return "".join(out)


# -- one message ----------------------------------------------------------------------------------------

def bubble(conn, m) -> str:
    if m["who"] == "him":
        said = e(m["body"]).replace("\n", "<br>")
        return f'<div class="cm him"><div class="cb">{said}</div><div class="meta">{clock.at(m["created_at"])}, from {e(m["page"].split(", slot_id")[0].split(". Channel")[0])}</div></div>'
    live = m["state"] in ("waiting", "working")
    head = f'<div class="cm claude" id="m-{m["id"]}" data-message="{m["id"]}" data-state="{m["state"]}">'
    if live:
        s = chat.read_stream(m["handover"])
        secs = max(0, int((clock.now() - m["created_at"]).total_seconds()))
        doing = s["doing"] or ("Writing" if s["live"] else "Thinking" if s["began"] else "Sending it to your PC")
        body = f'<div class="cb">{words(s["text"])}</div>' if s["text"].strip() else ""
        return (f'{head}{body}<div class="working"><span class="dot live" aria-hidden="true"></span><b>Claude is working</b><span class="meta doing">{e(doing)}, {secs // 60}:{secs % 60:02d}</span>'
                f'<button type="button" class="btn sm" data-chat-stop="{m["id"]}">Stop</button></div></div>')
    text = words(m["body"])
    body = f'<div class="cb">{text}</div>' if text else ""
    if m["state"] == "stopped":
        body += '<div class="note-line">You stopped this answer.' + (" What it had said so far is above." if text else "") + "</div>"
    if m["state"] == "failed":
        body += f'<div class="note-line bad">{icon("octagon-alert", 15)}<span>{e(m["problem"])}</span></div>'
    return f'{head}{body}<div class="cards">{cards(conn, m["id"])}</div></div>'


CARD = {"pressed": ("Sent", "ok"), "no": ("You said no", "idle"), "refused": ("Not done", "bad"), "kept": ("Kept", "ok"), "bad": ("Not possible", "warn")}


def cards(conn, mid) -> str:
    out = []
    for c in conn.execute("select * from chat_card where message_id = %s order by position", (mid,)).fetchall():
        words_ = c["asks"].get("words")
        said = f'<div class="ct">{e(c["says"])}</div>' + (f'<div class="meta">Your words as Claude has them: “{e(words_)}”</div>' if words_ else "")
        if c["state"] == "open":
            danger = " danger" if c["asks"].get("action") in ("skip", "refuse_topic") else " primary"
            foot = (f'<div class="meta">Nothing happens until you press.</div><div class="row"><button type="button" class="btn sm{danger}" data-chat-card="{c["id"]}" data-yes="1">Do it</button>'
                    f'<button type="button" class="btn sm" data-chat-card="{c["id"]}" data-yes="">No</button></div>')
        else:
            foot = f'<div>{badge(*CARD[c["state"]])} <span class="small">{e(c["answer"])}</span></div>' if c["kind"] == "request" else f'<div>{badge(*CARD[c["state"]])}</div>'
        out.append(f'<div class="ccard {c["state"]}">{said}{foot}</div>')
    return "".join(out)


# -- the panel ------------------------------------------------------------------------------------------

def status_line(h) -> str:
    if not h["ok"]:
        return f'<div class="cstate bad" role="status">{icon("octagon-alert", 16)}<div><b>{e(h["wrong"])}</b> {e(h["do"])}</div></div>'
    u = chat.used(h)
    return f'<div class="cstate"><span class="dot live" aria-hidden="true"></span><span>Connected to your PC.{f" Plan used: {e(u)}." if u else ""}</span></div>'


STARTERS = ("What needs me today?", "Which slot is most at risk this week, and why?", "How did the last video do?")


def panel(conn, me, talk, *, drawer: bool) -> str:
    h, rows = chat.health(), []
    if talk:
        rows = conn.execute("select * from (select * from chat_message where talk_id = %s order by seq desc limit 60) x order by seq", (talk["id"],)).fetchall()
    n = conn.execute("select count(*) as n from chat_message where talk_id = %s", (talk["id"],)).fetchone()["n"] if talk else 0
    log_ = (f'<p class="meta">The last 60 of {n} messages.</p>' if n > 60 else "") + "".join(bubble(conn, m) for m in rows)
    if not rows:
        log_ = ('<div class="cempty"><b>Ask about the plan, a video, the figures or a channel.</b><p>Claude reads the plan and your files as they are now. It can suggest changes. You press the button.</p>'
                + "".join(f'<button type="button" class="btn sm" data-chat-say="{e(s)}">{e(s)}</button>' for s in STARTERS) + "</div>")
    top = ""
    if drawer:
        top = (f'<div class="dh"><b>Talk to Claude</b><span style="flex:1"></span><button type="button" class="btn sm" data-chat-new>New chat</button><a class="btn sm" href="/chat{"/" + str(talk["id"]) if talk else "?new=1"}">Full page</a>'
               f'<button type="button" class="btn ghost icon sm" data-chat-close aria-label="Close the chat">{icon("x", 16)}</button></div>')
    c = chat.copied_at()
    foot = (f'<details class="cfoot"><summary>What this chat can and cannot do{f". Project notes copied {e(c)}" if c else ""}</summary><p>{LIMITS} For those, use <a href="https://claude.ai" target="_blank" rel="noopener noreferrer">claude.ai</a>.</p>'
            '<p>It can read your plan, videos, figures, checklists and playbook. It can ask for changes, and each one waits for your press. It cannot publish or upload, spend money or voice credits, delete or change files, read keys or sign-ins, or control your PC.</p>'
            f'<p>{"Its copy of the project notes was made " + e(c) + "." if c else "Its copy of the project notes is not on this PC yet."}</p></details>')
    return (f'<div class="chat" data-talk="{talk["id"] if talk else ""}">{top}<div class="cstatus">{status_line(h)}</div><div class="clog" role="log" aria-live="polite" aria-label="The conversation" tabindex="0">{log_}</div>'
            f'<form class="csay"><label class="sr-only" for="chat-text{"-d" if drawer else ""}">Your message</label><textarea id="chat-text{"-d" if drawer else ""}" class="input" rows="2" maxlength="{chat.MAX_TEXT}" placeholder="Write to Claude" {"" if h["ok"] else "disabled"}></textarea>'
            f'<button type="submit" class="btn primary icon" aria-label="Send" {"" if h["ok"] else "disabled"}>{icon("send", 16)}</button></form>{foot}</div>')


def full(conn, me, talk):
    from .web import render
    talks = conn.execute("select t.*, exists(select 1 from chat_message m where m.talk_id = t.id and m.state in ('waiting', 'working')) as busy from chat_talk t where author_ref = %s order by last_at desc limit 60", (str(me["user_id"]),)).fetchall()
    here = str(talk["id"]) if talk else ""
    old = "".join(f'<li><a href="/chat/{t["id"]}"{" aria-current=page" if str(t["id"]) == here else ""}><span>{e(t["title"])}</span><span class="meta">{"Claude is working" if t["busy"] else clock.at(t["last_at"])}</span></a></li>' for t in talks)
    side = (f'<aside class="ctalks card" aria-label="Your chats"><a class="btn primary" href="/chat?new=1">New chat</a><details open><summary>Older chats</summary><ul>{old or "<li class=meta>None yet</li>"}</ul></details></aside>')
    body = f'<h1 class="sr-only">Talk to Claude</h1><div class="cwrap">{side}<div class="card cmain">{panel(conn, me, talk, drawer=False)}</div></div>'
    return render(conn, str(me["user_id"]), title="Talk to Claude", body=Raw(body), active="chat", crumbs=[("Talk to Claude", None)])


def opener(role) -> str:
    """The button at the top of every page. The panel beside the page is filled when it is first opened. Without scripts it is a plain link."""
    if role != "owner":
        return ""
    return f'<a class="btn sm chat-open" href="/chat" data-chat-open title="Talk to Claude about this page">{icon("message-square", 16)}<span class="lbl">Talk to Claude</span></a>'


def drawer(role) -> str:
    return '<aside class="chat-drawer" aria-label="Talk to Claude" hidden></aside>' if role == "owner" else ""


def system_row() -> tuple:
    h = chat.health()
    u, v = chat.used(h), h["version"]
    what = (f"The helper on your PC that carries your chat to Claude Code{f' {v}' if v else ''}, on your own plan.{f' Plan used: {u}.' if u else ''}" if h["ok"] else f"{h['wrong']} {h['do']}")
    return ("Chat with Claude", (h["word"], h["tone"]), what)
