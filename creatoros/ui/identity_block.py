"""Who a channel is: a read-only block in the channel's own colours, for any page that shows one channel.

    identity_block(channel["name"], channel["profile"])     the whole block, or "" when the channel has no preset

It reads only profile.creatoros, which channel_setup writes from phase10/channels/setup.json. It has no buttons: a change
is asked for in chat, made in the preset, and arrives with the next update. Its styles are the .ident rules in creatoros.css.
"""
from __future__ import annotations

import re

from .components import Raw, e

FOLLOWS = "Claude follows this preset for every video. To change it, ask Claude in chat; it cannot be edited here."


def _colour(x) -> str | None:
    return x if re.fullmatch(r"#[0-9A-Fa-f]{6}", str(x)) else None


def _items(xs) -> str:
    return "<ul>" + "".join(f"<li>{e(x)}</li>" for x in xs) + "</ul>"


def _part(title, inner, cls="") -> str:
    return f'<div class="{("p " + cls).strip()}"><h3>{e(title)}</h3>{inner}</div>'


def identity_block(name: str, profile: dict | None) -> str:
    s = (profile or {}).get("creatoros") or {}
    i, shared = s.get("identity"), s.get("shared") or {}
    if not i:
        return Raw("")
    colours = [(n, c) for n, c in i["look"]["colours"] if _colour(c)]
    ground, accent, light = colours[0][1], colours[1][1], colours[-1][1]
    shows = "".join(f"<li>{e(x)}</li>" for x in i["shows"])
    note = f'<p class="n">{e(i["shows_note"])}</p>' if i.get("shows_note") else ""
    length, n = shared.get("length") or {}, s.get("uploads_per_week_now")
    facts = [f"{n} uploads a week" if n else "", f"{length['from']} to {length['to']} long" if length else "", f"Voice tempo {s['tempo']}" if s.get("tempo") else ""]
    swatches = "".join(f'<li><i style="background:{c}"></i>{e(n)}</li>' for n, c in colours)
    parts = [_part("Shows", f'<ul class="chips">{shows}</ul>{note}', "wide"), _part("Not on this channel", _items(i["not"])),
             _part("Who it is for", f"<p>{e(i['viewer'])}</p>"), _part("Host", f"<p><b>{e(i['host'])}.</b> {e(i['host_note'])}</p>"),
             _part("Always", _items(i["always"])), _part("Never", _items(i["never"])), _part("How it ends", f"<p>{e(i['ending'])}</p>"),
             _part("Look", f'<ul class="sw">{swatches}</ul><p class="n">{e(", ".join(i["look"]["fonts"]))}. Feels like: {e(i["feels_like"][0].lower() + i["feels_like"][1:])}.</p>')]
    more = ""
    if shared:
        more = (f'<details><summary>Rules all four channels share, and the topic test</summary><div class="g">'
                f'{_part("Same on all four", _items(shared["rules"]))}{_part("A topic goes ahead only if all are true", _items(shared["topic_test"]))}</div></details>')
    return Raw(f'<section class="ident" aria-label="{e(name)}: who this channel is" style="--id-ground:{ground};--id-accent:{accent};--id-light:{light}">'
               f'<div class="top-band"><p class="k">{e(i["niche"])}</p><h2>{e(i["one_line"])}</h2><p class="q">{e(i["question"])}</p>'
               f'<p class="f">{e(" · ".join(x for x in facts if x))}</p></div>'
               f'<div class="g">{"".join(parts)}</div>{more}<p class="follows">{e(FOLLOWS)}</p></section>')
