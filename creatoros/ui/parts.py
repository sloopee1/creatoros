"""The pieces the planning pages share: a channel's mark, one planned video as a row or a calendar entry, one to-do."""
from __future__ import annotations

from .. import board, clock
from .components import Raw, badge, button, e, icon, link
from .shell import area_href

MARK_UP = "Mark as uploaded"


def mark(c, cls="") -> str:
    """The channel's letter in its own two colours. Always beside or inside something that says the name."""
    k = c["look"]
    return Raw(f'<span class="ch-mark {cls}" style="--g:{k["ground"]};--a:{k["accent"]}" aria-hidden="true">{e(c["name"][:1])}</span>')


def tag(c) -> str:
    return Raw(f'<span class="ch-tag">{mark(c, "sm")}{e(c["name"])}</span>')


def state(i) -> str:
    """The one state badge of a planned video, with its word."""
    p = board.PHASES[i["phase"]]
    return badge(i["word"], i["tone"], ic=p[2], title=p[3])


def when(i) -> str:
    return clock.near(clock.today(i["at"])) if i["timing"] in ("today", "upcoming") else {"overdue": "time has passed", "missed": "long past", "done": ""}[i["timing"]]


def uploaded_button(i, kind="") -> str:
    return button(MARK_UP, act="/api/v1/control", body={"action": "uploaded", "slot_id": i["id"]}, size="sm", kind=kind)


def action(i) -> str:
    """The one thing to do next with this video, where there is one."""
    if i["phase"] == "ready":
        return uploaded_button(i, "primary") if i["timing"] in ("overdue", "missed") else button("Get the upload pack", href=i["url"], size="sm", kind="primary")
    if i["phase"] == "uploaded":
        return button("Open", href=i["url"], size="sm")
    return button("Change", href=i["url"], size="sm", title=f"Change the {clock.at(i['at'])} video")


def line(i) -> str:
    """What to know about it, in one or two sentences. Nothing is repeated that the badge already says."""
    hold = "" if i["hold"] == "Nothing." else i["hold"].replace("Its script and shots are not made yet.", "").replace("No topic has been chosen.", "").strip()
    if i["timing"] in ("overdue", "missed"):
        return ("Its time has passed. CreatorOS has not seen it on YouTube. If it went out, say so; if not, give it a new time." if i["phase"] == "ready" else
                "Its time has passed and it was not finished. " + hold)
    if i["phase"] == "ready":
        return "" if i["linked"] else "Its YouTube channel has to exist first."
    if i["phase"] == "uploaded":
        return (i["x"].get("up_how") or "")[:1].upper() + (i["x"].get("up_how") or "")[1:] + "."
    if i["phase"] == "topic" and i["word"] != "Topic chosen":
        return f"{hold} {i['next']}".strip()
    if i["phase"] in ("topic", "open"):
        note = board.topic_check(i["slot"]["note"])
        why = i["slot"].get("why") or ""
        return " ".join(x for x in (hold if i["phase"] == "topic" or hold.startswith("You") else series(i), note[0] + "." if note else "", why) if x)
    return f"{hold} {i['next']}".strip()


def series(i) -> str:
    """'For Breaking Bad.' when the plan says which series an open slot is for."""
    import re
    m = re.match(r"Series: ([^.]+)\.", i["slot"]["note"] or "")
    return f"For {m.group(1)}." if m else ""


def asked(i) -> str:
    """A change he asked for that Claude has not made yet."""
    from .. import control
    return badge("Change asked for", "info", ic="hand", title=control.what(i["asked"])) if i.get("asked") else ""


def video_row(i, *, channel=True, day=True) -> str:
    late = {"overdue": "bad", "missed": "warn"}.get(i["timing"], "")
    text = line(i)
    risk = badge(*(("Under 24 hours left", "bad") if i["risk"][0] == "Late" else ("At risk", "warn")), title=f"Goes out {when(i)} and is not ready") if i["risk"] and not late else ""
    return Raw(f'<li class="vrow {late or ("bad" if i["tone"] == "bad" else "")}"><div class="vwhen"><b>{clock.day(i["at"]) if day else ""}</b><span>{clock.local(i["at"]):%H:%M}'
               f'{f" · {when(i)}" if when(i) else ""}</span></div><div class="vwhat">{link(i["url"], i["title"], cls="vt")}'
               f'<div class="meta">{tag(i["channel"]) if channel else ""}{f"<span>{e(text)}</span>" if text else ""}</div></div>'
               f'<div class="vstate">{state(i)}{badge("Overdue", "bad") if late == "bad" else ""}{risk}{asked(i)}</div><div class="vact">{action(i)}</div></li>')


def published_row(p, *, channel=True) -> str:
    """A video YouTube has that was never a slot in the plan."""
    return Raw(f'<li class="vrow"><div class="vwhen"><b>{clock.day(p["at"])}</b><span>{clock.local(p["at"]):%H:%M}</span></div><div class="vwhat"><span class="vt">{e(p["title"])}</span>'
               f'<div class="meta">{tag(p["channel"]) if channel else ""}</div></div><div class="vstate">{badge("On YouTube", "ok", ic="check")}</div><div class="vact"></div></li>')


def video_list(its, **kw) -> str:
    return Raw(f'<ul class="vlist">{"".join(video_row(i, **kw) for i in its)}</ul>')


def todo(tone, ic, title, detail, act="", channel=None) -> str:
    return Raw(f'<li class="need {tone}"><span class="ti">{mark(channel) if channel else icon(ic, 18)}</span><div class="grow"><b>{title if isinstance(title, Raw) else e(title)}</b>'
               f'<div class="meta">{detail if isinstance(detail, Raw) else e(detail)}</div></div><div class="ta">{act}</div></li>')


def pips(w) -> str:
    """The week's target as marks: uploaded, ready, planned, missing. The words beside it say the same."""
    kinds = (["up"] * (w["n"]["uploaded"] + w["other"]) + ["ok"] * w["n"]["ready"] + ["bad"] * w["n"]["stuck"] + ["go"] * (w["n"]["making"] + w["n"]["check"]) + ["to"] * (w["n"]["topic"] + w["n"]["open"]))
    kinds += ["none"] * w["short"]
    return Raw(f'<span class="pips" aria-hidden="true">{"".join(f"<i class={k}></i>" for k in kinds)}</span>')


def counted(w) -> str:
    """'2 of 2 ready' in words, from the same counts."""
    n, t = w["n"], w["target"]
    if not t:
        return f"{w['planned']} planned, no weekly target"
    if w["past"] and not w["planned"] and not w["other"]:
        return "nothing on record"
    out = [f"{w['planned']} of {t} planned"] if not w["past"] else []
    if n["uploaded"] + w["other"]:
        out.append(f"{n['uploaded'] + w['other']} uploaded")
    if n["ready"]:
        out.append(f"{n['ready']} ready")
    if n["making"] + n["check"]:
        out.append(f"{n['making'] + n['check']} being made")
    if n["stuck"]:
        out.append(f"{n['stuck']} stuck")
    if n["topic"] and not w["past"]:
        out.append(f"{n['topic']} still to make")
    if n["open"]:
        out.append(f"{n['open']} without a topic")
    return ", ".join(out)


__all__ = ["action", "area_href", "counted", "line", "mark", "pips", "state", "tag", "todo", "uploaded_button", "video_list", "video_row", "when"]
