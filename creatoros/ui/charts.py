"""Charts drawn on the server as SVG, in one style: recessive grid, mono tick labels, 2px lines, rounded bar ends,
series colours in fixed order (validated reference palette), predictions dashed and labelled, missing data hatched
and said so, and a hover tooltip on every mark (keyboard-focusable). Each chart also carries a text alternative."""
from __future__ import annotations

import math

from .components import Raw, e, empty


def _nice(hi):
    if hi <= 0:
        return 1.0
    p = 10 ** math.floor(math.log10(hi))
    for m in (1, 2, 2.5, 5, 10):
        if hi <= m * p:
            return m * p
    return 10 * p


def _fmt(v):
    if v is None:
        return "no data"
    a = abs(v)
    if a >= 1e6:
        return f"{v / 1e6:.1f}M"
    if a >= 1e4:
        return f"{v / 1e3:.0f}k"
    if a >= 1e3:
        return f"{v / 1e3:.1f}k"
    return f"{v:g}" if isinstance(v, float) and not v.is_integer() else f"{int(v)}"


HATCH = ('<defs><pattern id="hatch" width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">'
         '<line x1="0" y1="0" x2="0" y2="6" stroke="#cfd4dc" stroke-width="2"/></pattern></defs>')


def line(series, labels, *, height=220, unit="", title="", y_label="", empty_title="No data yet", empty_body="") -> str:
    """series: list of dicts {name, values (None = missing), slot (1-5), predicted: bool}. labels: x labels."""
    if not labels or not any(v is not None for s in series for v in s["values"]):
        return empty(empty_title, empty_body or "This chart fills in when the data exists. Nothing is estimated.", ic="chart-line", compact=True)
    W, H, L, R, T, B = 720, height, 44, 16, 14, 26
    pw, ph = W - L - R, H - T - B
    hi = _nice(max((v for s in series for v in s["values"] if v is not None), default=1) * 1.08)
    n = len(labels)
    x = lambda i: L + (pw * (i / (n - 1) if n > 1 else .5))  # noqa: E731
    y = lambda v: T + ph - ph * (v / hi)  # noqa: E731
    out = [f'<svg class="chart" viewBox="0 0 {W} {H}" role="img" aria-label="{e(title or "Line chart")}">{HATCH}<g class="grid">']
    for k in range(5):
        v = hi * k / 4
        out.append(f'<line x1="{L}" x2="{W - R}" y1="{y(v):.1f}" y2="{y(v):.1f}"/>')
    out.append('</g><g class="axis">')
    for k in range(5):
        v = hi * k / 4
        out.append(f'<text x="{L - 8}" y="{y(v) + 4:.1f}" text-anchor="end">{_fmt(v)}</text>')
    step = max(1, n // 6)
    for i in range(0, n, step):
        out.append(f'<text x="{x(i):.1f}" y="{H - 6}" text-anchor="middle">{e(labels[i])}</text>')
    out.append("</g>")
    for s in series:
        slot = s.get("slot", 1)
        segs, cur = [], []
        for i, v in enumerate(s["values"]):
            if v is None:
                if cur:
                    segs.append(cur)
                cur = []
            else:
                cur.append((x(i), y(v)))
        if cur:
            segs.append(cur)
        for seg in segs:
            d = " ".join(f"{'M' if k == 0 else 'L'}{px:.1f},{py:.1f}" for k, (px, py) in enumerate(seg))
            if not s.get("predicted") and len(seg) > 1:
                out.append(f'<path class="area f{slot}" d="{d} L{seg[-1][0]:.1f},{T + ph} L{seg[0][0]:.1f},{T + ph} Z"/>')
            out.append(f'<path class="line s{slot}{" pred" if s.get("predicted") else ""}" d="{d}"/>')
        last = next(((x(i), y(v)) for i, v in reversed(list(enumerate(s["values"]))) if v is not None), None)
        if last and len(series) > 1:
            out.append(f'<text class="lbl" x="{min(last[0] + 6, W - R):.1f}" y="{last[1] - 6:.1f}" text-anchor="end">{e(s["name"])}'
                       f'{" (predicted)" if s.get("predicted") else ""}</text>')
    # missing days: hatched columns, said in the tooltip
    for i in range(n):
        if all(s["values"][i] is None for s in series if not s.get("predicted")):
            out.append(f'<rect class="missing" x="{x(i) - pw / max(n, 1) / 2:.1f}" y="{T}" width="{pw / max(n, 1):.1f}" height="{ph}" opacity=".5"/>')
    for i in range(n):
        tip = f"<b>{e(labels[i])}</b><br>" + "<br>".join(
            f"{e(s['name'])}{' (predicted)' if s.get('predicted') else ''}: <b>{e(_fmt(s['values'][i]))}{e(unit) if s['values'][i] is not None else ''}</b>"
            for s in series)
        out.append(f'<rect class="hit" x="{x(i) - pw / max(n - 1, 1) / 2:.1f}" y="{T}" width="{pw / max(n - 1, 1):.1f}" height="{ph}"'
                   f' data-tip-h="{e(tip)}"/>')
    out.append("</svg>")
    leg = ""
    if len(series) > 1:
        leg = '<div class="legend">' + "".join(
            f'<span><i style="background:var(--series-{s.get("slot", 1)});{"opacity:.5" if s.get("predicted") else ""}"></i>{e(s["name"])}'
            f'{" — predicted, dashed" if s.get("predicted") else ""}</span>' for s in series) + "</div>"
    yl = f'<div class="meta">{e(y_label)}</div>' if y_label else ""
    return Raw(yl + "".join(out) + leg)


def bars(rows, *, unit="", title="", max_value=None, slot=1, empty_title="No data yet", empty_body="") -> str:
    """Horizontal bars, each labelled. rows: list of (label, value or None, note)."""
    if not rows:
        return empty(empty_title, empty_body or "Nothing to show yet.", ic="chart-line", compact=True)
    hi = max_value or _nice(max((v for _, v, _ in rows if v is not None), default=1))
    W, rh = 720, 30
    L = 180
    H = rh * len(rows) + 8
    out = [f'<svg class="chart" viewBox="0 0 {W} {H}" role="img" aria-label="{e(title or "Bar chart")}">{HATCH}']
    for k, (label, v, note) in enumerate(rows):
        yy = 4 + k * rh
        out.append(f'<text class="lbl" x="{L - 10}" y="{yy + 18}" text-anchor="end">{e(str(label)[:28])}</text>')
        out.append(f'<rect x="{L}" y="{yy + 6}" width="{W - L - 70}" height="16" rx="4" fill="var(--surface-3)"/>')
        tip = f"<b>{e(label)}</b><br>{e(_fmt(v))}{e(unit) if v is not None else ''}{('<br>' + e(note)) if note else ''}"
        if v is None:
            out.append(f'<rect class="missing" x="{L}" y="{yy + 6}" width="{W - L - 70}" height="16" rx="4" data-tip-h="{e(tip)}" tabindex="0"/>')
            out.append(f'<text class="val" x="{W - 62}" y="{yy + 18}">no data</text>')
        else:
            w = max(2, (W - L - 70) * min(v / hi, 1))
            out.append(f'<rect class="bar f{slot}" x="{L}" y="{yy + 6}" width="{w:.1f}" height="16" rx="4" data-tip-h="{e(tip)}" tabindex="0"/>')
            out.append(f'<text class="val" x="{W - 62}" y="{yy + 18}">{e(_fmt(v))}{e(unit)}</text>')
    out.append("</svg>")
    return Raw("".join(out))


def spark(values, *, slot=1, title="trend") -> str:
    vals = [v for v in values if v is not None]
    if len(vals) < 2:
        return Raw('<div class="meta">not enough data for a trend</div>')
    W, H = 160, 36
    hi, lo = max(vals), min(vals)
    span = (hi - lo) or 1
    n = len(values)
    pts = [(W * i / (n - 1), H - 3 - (H - 6) * ((v - lo) / span)) for i, v in enumerate(values) if v is not None]
    d = " ".join(f"{'M' if k == 0 else 'L'}{px:.1f},{py:.1f}" for k, (px, py) in enumerate(pts))
    return Raw(f'<svg class="spark chart" viewBox="0 0 {W} {H}" preserveAspectRatio="none" role="img" aria-label="{e(title)}">'
               f'<path class="line s{slot}" d="{d}" vector-effect="non-scaling-stroke"/></svg>')


def stacked(parts, *, title="") -> str:
    """One horizontal bar split into labelled parts: list of (label, value, tone_css_var)."""
    tot = sum(v for _, v, _ in parts) or 1
    segs = "".join(f'<div data-tip-h="<b>{e(l)}</b><br>{e(_fmt(v))}" tabindex="0" style="flex:{v};background:var({c});min-width:{4 if v else 0}px"></div>'
                   for l, v, c in parts if v)
    leg = "".join(f'<span><i style="background:var({c})"></i>{e(l)} <span class="num">{e(_fmt(v))}</span></span>' for l, v, c in parts)
    return Raw(f'<div role="img" aria-label="{e(title)}" style="display:flex;gap:2px;height:10px;border-radius:99px;overflow:hidden;background:var(--surface-3)">'
               f'{segs if tot else ""}</div><div class="legend">{leg}</div>')


def predicted_vs_actual(rows, *, title="Predicted against actual") -> str:
    """One line per prediction: the predicted range as a band, the prediction as a dashed tick, the actual figure as a solid
    dot (or 'waiting' when YouTube has not reported it yet). rows: list of dicts {label, low, high, predicted, actual, note}."""
    rows = [r for r in rows if r.get("predicted") is not None]
    if not rows:
        return empty("No predictions to compare", "Predictions are recorded before a video goes out; actual figures arrive 2–3 days later.",
                     ic="target", compact=True)
    W, rh, L, R = 720, 34, 190, 90
    hi = _nice(max(max(x for x in (r.get("high"), r.get("predicted"), r.get("actual")) if x is not None) for r in rows))
    sx = lambda v: L + (W - L - R) * min(max(v, 0) / hi, 1)  # noqa: E731
    H = rh * len(rows) + 26
    out = [f'<svg class="chart" viewBox="0 0 {W} {H}" role="img" aria-label="{e(title)}">{HATCH}']
    for t in range(0, 5):
        x = L + (W - L - R) * t / 4
        out.append(f'<line class="grid" x1="{x:.1f}" y1="0" x2="{x:.1f}" y2="{H - 20}"/><text class="tick" x="{x:.1f}" y="{H - 6}" text-anchor="middle">{e(_fmt(hi * t / 4))}</text>')
    for k, r in enumerate(rows):
        y = 6 + k * rh
        cy = y + 13
        out.append(f'<text class="lbl" x="{L - 10}" y="{cy + 4}" text-anchor="end">{e(str(r["label"])[:30])}</text>')
        if r.get("low") is not None and r.get("high") is not None:
            out.append(f'<rect x="{sx(r["low"]):.1f}" y="{cy - 7}" width="{max(2, sx(r["high"]) - sx(r["low"])):.1f}" height="14" rx="4" class="band s2"/>')
        px = sx(r["predicted"])
        out.append(f'<line x1="{px:.1f}" y1="{cy - 10}" x2="{px:.1f}" y2="{cy + 10}" class="line s2 pred"/>')
        a = r.get("actual")
        rng = f'{_fmt(r["low"])}–{_fmt(r["high"])}' if r.get("low") is not None else "no range"
        tip = (f'<b>{e(r["label"])}</b><br>predicted {e(_fmt(r["predicted"]))} ({e(rng)})<br>'
               f'actual {e(_fmt(a)) if a is not None else "waiting"}{("<br>" + e(r["note"])) if r.get("note") else ""}')
        if a is None:
            out.append(f'<text class="val" x="{W - R + 8}" y="{cy + 4}">waiting</text>')
            out.append(f'<rect x="{L}" y="{y}" width="{W - L - R}" height="{rh - 6}" fill="transparent" data-tip-h="{e(tip)}" tabindex="0"/>')
        else:
            ax = sx(a)
            out.append(f'<circle cx="{ax:.1f}" cy="{cy}" r="5.5" class="dotm s1" data-tip-h="{e(tip)}" tabindex="0"/>')
            out.append(f'<text class="val" x="{W - R + 8}" y="{cy + 4}">{e(_fmt(a))}</text>')
    out.append("</svg>")
    leg = ('<div class="legend"><span><i class="sw s1 dot-sw"></i>actual</span><span><i class="sw s2 dash-sw"></i>predicted (dashed)</span>'
           '<span><i class="sw s2 band-sw"></i>predicted range</span></div>')
    return Raw('<figure class="chart-wrap">' + "".join(out) + leg + "</figure>")
