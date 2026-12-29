"""Which step of a video was the first weak one, or that nobody can tell yet.

The path is the one in the research (claude/research/winning/04-diagnosis.md, section 6): is there anything to read, was it
shown, was it clicked, did the opening hold, did the middle hold. It stops at the first weak step and gives a code, never a mark.

A step is weak only when two things are true: the 95% range of the reading leaves out the middle of the comparison videos, and
this video sits at the edge of that group. Everything else is "same" or "cannot tell", and both are normal answers. The
comparison is the same channel at the same age, up to ten videos; with fewer than three there is no verdict at all.

What YouTube does not give us is listed as "read this in Studio" and never filled in. A diagnosis says what to look at first.
It does not prove a cause.
"""
from __future__ import annotations

import datetime as dt
import statistics

from . import analytics, clock, ledger
from .opportunity.common import wilson

MIN_COMPARED, MOST_COMPARED = 3, 10
GAP = 0.25               # the drop we would act on, set before looking: a quarter below the middle video. A choice of ours, not YouTube's
MIN_SHOWN, MIN_VIEWS = 1000, 100       # below these no fault is named, however the count falls. Ours, from the tables in 04-diagnosis.md
OPENING_S = 30           # YouTube's own intro report looks at 30 seconds
COUNTING = ((dt.date(2026, 8, 27), "YouTube began to count a public view the moment a video starts to play"),
            (dt.date(2026, 11, 16), "YouTube began to count people watching together in views and watch time"))
STUDIO = ["Copyright claims, blocked countries and age limits (Content tab)", "Click rate for each traffic source (Reach tab)", "New, casual and regular viewers (Audience tab)"]
NO_FIX = ("WAIT_DATA", "NOT_ENOUGH_DATA", "UNRESOLVED", "NO_FAULT_FOUND", "EXPANSION")       # nothing on this video should be changed

# code: (title, two or more rival explanations, the one thing to change first, what would prove it wrong)
CODES = {
    "STATUS_PROBLEM": ("Nobody saw it at all", ["It is private, blocked or still being processed", "YouTube has not offered it to anyone yet"],
                       "Open it in Studio and check that it is public and not blocked.", "Studio shows it public everywhere, with no claim that blocks it."),
    "WAIT_DATA": ("Too early to say", ["The first days are not the whole audience", "YouTube is still filling in the last days"],
                  "Nothing. Wait for the review date.", "Nothing can be right or wrong yet."),
    "NOT_ENOUGH_DATA": ("Not enough to tell", ["It is an ordinary video that has had few chances", "There is a real fault that the numbers are too small to show"],
                        "Nothing. Look again at the next review.", "A larger count that leaves the usual reading outside its range."),
    "REACH_OR_TOPIC": ("It was shown less, and clicked as usual", ["The topic interests fewer people", "Stronger videos competed for the same viewers that week"],
                       "The next topic: the same show and format, a wider question. Leave this thumbnail alone.", "Showings climb later with nothing changed, or a wider topic stalls the same way."),
    "PACKAGE_OR_TOPIC": ("People saw it and passed", ["The title and thumbnail do not say clearly enough what it is or why to care", "The topic was offered to people it does not interest"],
                         "The packaging idea: test a clearly different title and thumbnail with YouTube's Test & Compare.", "Clearly different packages do no better. Then it is the topic."),
    "EXPANSION": ("YouTube is showing it to a wider crowd", ["A colder audience clicks less, which is normal as reach grows", "The first viewers have had enough of the topic"],
                  "Nothing. Leave the title and thumbnail alone while showings grow.", "Click rate keeps falling inside one traffic source and showings shrink too."),
    "OPENING_OR_PROMISE": ("They clicked, then left early", ["The opening does not show what the title and thumbnail promised", "It does show it, but too late"],
                           "Put the title, the thumbnail and the first 30 seconds side by side. If the promise comes late, move it forward in the next script.", "Later videos that reach the promise sooner lose people just as early."),
    "STRUCTURE": ("The opening held, the middle did not", ["A section repeats a point or wanders off", "The question was already answered, so people left satisfied"],
                  "Watch the 30 seconds before the steepest part, and fix that one fault in the next script.", "The slide comes back at the same place after that is fixed."),
    "NO_FAULT_FOUND": ("No step is clearly weak", ["It did as well as this channel's videos do", "All of them share the same weakness, which a comparison among them cannot show"],
                       "Nothing on this video.", "A larger group of videos shows one step well below it."),
    "UNRESOLVED": ("Still unclear after 28 days", ["It is an ordinary video that had few chances", "There is a real fault that the numbers never became large enough to show"],
                   "Nothing on this video. Take the question to the next one.", "The video wakes up later. Then look again."),
}


def stage(conn, publication_id) -> tuple[int | None, int]:
    """(28, 7 or None: which look its age allows; how many whole days YouTube has settled)."""
    p = ledger._pub(conn, publication_id)
    if p["published_at"] is None or p["yt_video_id"] is None:
        return None, 0
    settled = (analytics.today_pt() - dt.timedelta(days=analytics.PROVISIONAL_DAYS) - analytics.publish_day(p["published_at"])).days + 1
    return (28 if settled >= 28 else 7 if settled >= 7 else None), max(0, settled)


def kept(conn, publication_id) -> list[dict]:
    """The diagnoses on record for a video, newest first."""
    got = [{**e["diagnosis"], "at": r["created_at"]} for r in conn.execute("select findings, created_at from autopsy where publication_id = %s", (publication_id,))
           for f in r["findings"] if f.get("topic") == "diagnosis" for e in f["evidence"] if "diagnosis" in e]
    return sorted(got, key=lambda d: (d["at"], d["day"] or 0), reverse=True)


def compared(conn, p, day: int) -> list[dict]:
    """This channel's other videos with settled showings and click rate at the same age: the ten nearest in time."""
    out = []
    for q in conn.execute("select id, title, yt_video_id, published_at from publication where channel_id = %s and id <> %s and yt_video_id is not null and published_at is not null"
                          " order by abs(extract(epoch from published_at - %s))", (p["channel_id"], p["id"], p["published_at"])).fetchall():
        c, n = ledger.actual(conn, q["id"], ledger.CTR, day * 24), ledger.actual(conn, q["id"], ledger.REACH, day * 24)
        if n["value"] and c["value"] is not None:
            out.append({**q, "ctr": c["value"], "shown": n["value"]})
        if len(out) == MOST_COMPARED:
            break
    return out


def _curve(conn, vid: str) -> dict[float, float]:
    return {float(r["dim_value"]): r["value"] for r in conn.execute("select dim_value, value from metric_value where yt_video_id = %s and grain = 'window' and dimension ="
                                                                   " 'elapsedVideoTimeRatio' and metric = 'audienceWatchRatio'", (vid,))}


def _length(conn, vid: str) -> float | None:
    """The video's length in seconds, from YouTube's average time watched and average share watched on its busiest day."""
    r = conn.execute("select max(value) filter (where metric = 'averageViewDuration') as d, max(value) filter (where metric = 'averageViewPercentage') as s,"
                     " max(value) filter (where metric = 'views') as v from metric_value where yt_video_id = %s and grain = 'day' group by period_start"
                     " having max(value) filter (where metric = 'averageViewPercentage') > 0 and max(value) filter (where metric = 'averageViewDuration') > 0 order by v desc nulls last limit 1", (vid,)).fetchone()
    return r["d"] / (r["s"] / 100) if r else None


def _at(curve: dict, x: float) -> float | None:
    k = min(curve, key=lambda c: abs(c - x), default=None)
    return min(1.0, curve[k]) if k is not None and abs(k - x) <= 0.03 else None


def _views(conn, vid: str) -> float:
    r = conn.execute("select coalesce(sum(value), 0) as v from metric_value where yt_video_id = %s and grain = 'day' and metric = 'views'", (vid,)).fetchone()
    return r["v"]


def weigh(share: float, n: float, others: list[float], *, pct="{:.1%}") -> dict:
    """One reading against the comparison videos: lower, same, higher or cannot tell, and why."""
    lo, hi = wilson(round(share * n), round(n)) if round(n) else (0.0, 1.0)
    mid = statistics.median(others)
    f = pct.format
    said = f"{f(share)} from {n:,.0f}; a count this size fits {f(lo)} to {f(hi)}. The middle of {len(others)} videos is {f(mid)}"
    if hi < mid:
        v = "lower" if share <= min(others) else "same"
        said += "." if v == "lower" else ", but another of our videos reads lower still, so this is inside our usual spread."
    elif lo > mid:
        v, said = "higher" if share >= max(others) else "same", said + "."
    elif lo >= (1 - GAP) * mid:
        v, said = "same", said + f", and a drop of a quarter ({f((1 - GAP) * mid)}) is ruled out."
    else:
        v, said = "cannot tell", said + f", and a drop of a quarter ({f((1 - GAP) * mid)}) is still possible."
    return {"verdict": v, "range": [lo, hi], "middle": mid, "said": said}


def _growing(daily) -> dict | None:
    """Showings up and click rate down between the first and the second half of the days, from this video alone."""
    h = len(daily) // 2
    a, b = daily[:h], daily[h:]
    na, nb = sum(n for n, _ in a) / max(1, len(a)), sum(n for n, _ in b) / max(1, len(b))
    ta, tb = sum(n for n, _ in a), sum(n for n, _ in b)
    if not ta or not tb or nb <= na:
        return None
    ca, cb = sum(n * c for n, c in a) / ta, sum(n * c for n, c in b) / tb
    return {"first": ca, "then": cb, "shown_first": ta, "shown_then": tb} if cb < ca else None


def diagnose(conn, publication_id) -> dict:
    p = ledger._pub(conn, publication_id)
    day, settled = stage(conn, publication_id)
    d0 = analytics.publish_day(p["published_at"]) if p["published_at"] else None
    out = {"version": ledger.AUTOPSY_VERSION, "day": day, "sample": None, "range": None, "compared": 0, "steps": [], "studio": STUDIO, "notes": [],
           "confidence": "low"}

    def step(name, said, verdict):
        out["steps"].append({"step": name, "said": said, "verdict": verdict})

    def end(code, why, first=None, **kw):
        if code == "NOT_ENOUGH_DATA" and day == 28:
            code = "UNRESOLVED"
        title, rivals, change, wrong = CODES[code]
        # day 7 is looked at again on day 28; before day 7, on day 7. YouTube needs three more days to settle each
        nxt = None if d0 is None or day == 28 else d0 + dt.timedelta(days=(7 if day is None else 28) + analytics.PROVISIONAL_DAYS)
        review = nxt.isoformat() if nxt else (clock.today() + dt.timedelta(days=28)).isoformat()
        out.update(code=code, title=title, why=why, rivals=list(rivals), change_first=first or change, wrong_if=wrong, review_on=review, fix_allowed=code not in NO_FIX, **kw)
        return out

    if d0 is None or p["yt_video_id"] is None:
        return end("WAIT_DATA", "CreatorOS has not seen it on YouTube.")
    for when, what in COUNTING:
        if d0 <= when <= d0 + dt.timedelta(days=(day or 7)):
            out["notes"].append(f"{what} on {when:%-d %B %Y}, inside this video's own days. Its views before and after are not counted alike.")
    if day is None:
        step("Is it old enough?", f"{settled} settled day{'s' if settled != 1 else ''}. The first look needs 7.", "wait")
        return end("WAIT_DATA", f"YouTube has settled {settled} day{'s' if settled != 1 else ''} of it. A verdict before 7 would be a guess.", sample=f"{settled} days")
    step("Is it old enough?", f"{settled} settled days. This is the day-{day} look.", "yes")

    shown, rate = ledger.actual(conn, publication_id, ledger.REACH, day * 24), ledger.actual(conn, publication_id, ledger.CTR, day * 24)
    views = ledger.actual(conn, publication_id, "views", day * 24)
    if shown["value"] == 0 and not views["value"] and views["value"] is not None:
        step("Was it shown?", f"No showings and no views in {day} days.", "no")
        return end("STATUS_PROBLEM", f"YouTube reports no showings and no views in {day} settled days. That is unusual even for a weak video.", sample="0 showings")
    if shown["value"] is None or rate["value"] is None:
        why = ledger.plain(shown.get("why") or rate.get("why"))
        step("Was it shown?", f"Not known: {why}.", "cannot tell")
        return end("NOT_ENOUGH_DATA", f"There are no complete figures for showings and click rate ({why}). Without them the first step cannot be read.",
                   first="Check that the impressions report is on for this channel, then fetch.")
    n, c = shown["value"], rate["value"]
    group = compared(conn, p, day)
    k = len(group)
    out.update(sample=f"{n:,.0f} showings, {round(n * c):,} clicks", compared=k, range=wilson(round(n * c), round(n)), compared_with=[g["title"] for g in group])
    for when, what in COUNTING:
        crossed = [g for g in group if (analytics.publish_day(g["published_at"]) < when) != (d0 < when)]
        if crossed:
            out["notes"].append(f"{what} on {when:%-d %B %Y}. {len(crossed)} of the comparison videos went out on the other side of that date, so compare views and watch time with care.")
    if k < MIN_COMPARED:
        step("Is there anything to compare it with?", f"{k} other video{'s' if k != 1 else ''} with figures at the same age. It takes {MIN_COMPARED}.", "no")
        return end("NOT_ENOUGH_DATA", f"Only {k} other video{'s' if k != 1 else ''} on this channel {'have' if k != 1 else 'has'} figures at day {day}. With fewer than {MIN_COMPARED} there is no usual to compare with.")
    step("Is there anything to compare it with?", f"{k} other videos on this channel at the same age. An ordinary video is the lowest of the group by luck about 1 time in {k + 1}.", "yes")

    mid = statistics.median(g["shown"] for g in group)
    low = n < min(g["shown"] for g in group) and n < (1 - GAP) * mid            # last by a hair is still ordinary
    step("Was it shown?", f"{n:,.0f} times in {day} days. The others ran from {min(g['shown'] for g in group):,.0f} to {max(g['shown'] for g in group):,.0f}, with {mid:,.0f} in the middle.", "lower" if low else "same")
    w = weigh(c, n, [g["ctr"] for g in group])
    step("Was it clicked?", w["said"] + " All traffic sources are mixed in this figure.", w["verdict"])
    if w["verdict"] == "lower" and n < MIN_SHOWN:
        w["verdict"] = "cannot tell"
        out["steps"][-1].update(verdict="cannot tell", said=out["steps"][-1]["said"] + f" Under {MIN_SHOWN:,} showings that is one small crowd on a few days, so it is not called a fault.")
    clicks, usual = n * c, statistics.median(g["ctr"] * g["shown"] for g in group)
    got = [x for x in (ledger.actual(conn, g["id"], "views", day * 24)["value"] for g in group) if x is not None]
    many = views["value"] is not None and len(got) >= MIN_COMPARED and views["value"] >= 2 * max(1, statistics.median(got))
    wide = clicks >= usual and n >= 2 * mid                       # it reached far more people than this channel's videos do: such a crowd clicks less and leaves sooner
    if wide:
        did = f"It was shown {n:,.0f} times and brought {clicks:,.0f} clicks; the middle video had {mid:,.0f} and {usual:,.0f}."
        step("Did it reach far more people than usual?", did, "yes")
        if w["verdict"] == "lower":
            return end("EXPANSION", did + " A lower click rate is what reaching many more people looks like.")
    if low and many:
        return end("NO_FAULT_FOUND", f"It had {views['value']:,.0f} views against a middle of {statistics.median(got):,.0f}, though few came through a thumbnail YouTube counts. Read each source alone.")
    if low and n < MIN_SHOWN:
        return end("NOT_ENOUGH_DATA", f"It was shown {n:,.0f} times, less than any video it is compared with. Under {MIN_SHOWN:,} showings nothing can be said about the topic or the packaging.")
    if low:
        if w["verdict"] == "cannot tell":
            return end("NOT_ENOUGH_DATA", "It was shown less than any video it is compared with, too little to say whether people wanted to click.")
        if w["verdict"] == "lower":
            return end("PACKAGE_OR_TOPIC", "It was shown less than the others, and the people who saw it clicked less. Reach was thin, so this is a weak sign.")
        return end("REACH_OR_TOPIC", "Fewer people were shown it than any video it is compared with, and they clicked " + ("more than usual." if w["verdict"] == "higher" else "about as usual."))
    if w["verdict"] == "cannot tell":
        return end("NOT_ENOUGH_DATA", "It was shown about as usual, but the clicks are too few to say whether the rate differs.")
    if w["verdict"] == "lower" and clicks >= usual:
        return end("EXPANSION", f"A smaller share clicked, but on {n:,.0f} showings that still made {clicks:,.0f} clicks, as many as the middle video ({usual:,.0f}). It reached more people rather than failing them.")
    if w["verdict"] == "lower":
        g = _growing(rate["daily"])
        if g and weigh(g["first"], g["shown_first"], [x["ctr"] for x in group])["verdict"] != "lower":
            step("Is that the crowd getting wider?", f"Click rate went from {g['first']:.1%} on {g['shown_first']:,.0f} showings to {g['then']:.1%} on {g['shown_then']:,.0f}.", "yes")
            return end("EXPANSION", "The first viewers clicked about as usual. The rate fell while YouTube showed it to more people, which is what reaching past the core audience looks like.")
        out["confidence"] = "medium" if k >= 5 else "low"
        return end("PACKAGE_OR_TOPIC", f"It was shown {n:,.0f} times and {c:.1%} clicked, clearly below this channel's middle video ({w['middle']:.1%}).")

    # the opening and the middle: the retention curve covers the whole life of a video so far, not only these days
    cv, length = _curve(conn, p["yt_video_id"]), _length(conn, p["yt_video_id"])
    v = _views(conn, p["yt_video_id"])
    mine = _at(cv, OPENING_S / length) if cv and length else None
    others = []
    for g in group:
        gc, gl = _curve(conn, g["yt_video_id"]), _length(conn, g["yt_video_id"])
        a = _at(gc, OPENING_S / gl) if gc and gl else None
        if a is not None and 0.5 <= gl / (length or gl) <= 2:                     # similar length only
            others.append({"open": a, "early": _at(gc, 0.1), "late": _at(gc, 0.7)})
    if mine is None or len(others) < MIN_COMPARED:
        step("Did the opening hold?", "No retention curve for this video yet." if mine is None else f"Only {len(others)} videos of similar length have a curve.", "cannot tell")
        return end("NOT_ENOUGH_DATA", "It was shown and clicked about as usual. How well it held people cannot be compared yet.")
    if v < MIN_VIEWS:
        step("Did the opening hold?", f"{v:,.0f} views so far. A curve from fewer than {MIN_VIEWS} people is not read.", "cannot tell")
        return end("NOT_ENOUGH_DATA", "It was shown and clicked about as usual. Too few people have watched to say how it held them.", sample=f"{v:,.0f} views")
    w = weigh(mine, v, [o["open"] for o in others], pct="{:.0%}")
    step("Did the opening hold?", f"Still watching at {OPENING_S} seconds: " + w["said"], w["verdict"])
    if w["verdict"] == "lower" and wide and mine >= w["middle"] / 2:
        return end("NO_FAULT_FOUND", did + f" Fewer stayed past {OPENING_S} seconds than usual, which a much wider crowd does.", range=w["range"], sample=f"{v:,.0f} views")
    if w["verdict"] == "lower":
        return end("OPENING_OR_PROMISE", f"Showings and clicks were ordinary, but only {mine:.0%} were still there after {OPENING_S} seconds, clearly fewer than usual here.", range=w["range"], sample=f"{v:,.0f} views")
    if w["verdict"] == "cannot tell":
        return end("NOT_ENOUGH_DATA", "Showings and clicks were ordinary. There are too few views to say whether the opening lost more people than usual.", range=w["range"], sample=f"{v:,.0f} views")
    early, late = _at(cv, 0.1), _at(cv, 0.7)
    both = [o["late"] / o["early"] for o in others if o["early"] and o["late"] is not None]
    if not early or late is None or len(both) < MIN_COMPARED:
        step("Did the middle hold?", "The curve has gaps there.", "cannot tell")
        return end("NOT_ENOUGH_DATA", "Everything up to the opening was ordinary. The middle cannot be read.", range=w["range"], sample=f"{v:,.0f} views")
    w = weigh(min(1.0, late / early), v * early, [min(1.0, x) for x in both], pct="{:.0%}")
    xs = [x for x in sorted(cv) if 0.1 <= x <= 0.7]
    drop = max(((cv[a] - cv[b], a, b) for a, b in zip(xs, xs[5:])), default=None)
    where = f" The steepest five hundredths run from {_clock(drop[1] * length)} to {_clock(drop[2] * length)}." if drop and drop[0] > 0 else ""
    step("Did the middle hold?", "Of those there a tenth of the way in, still there at seven tenths: " + w["said"] + where, w["verdict"])
    if w["verdict"] == "lower" and wide and late / early >= w["middle"] / 2:
        return end("NO_FAULT_FOUND", did + " Fewer stayed through the middle than usual, which a much wider crowd does.", range=w["range"], sample=f"{v:,.0f} views")
    if w["verdict"] == "lower":
        return end("STRUCTURE", f"The opening held as usual. Between the first tenth and seven tenths it lost clearly more people than usual here.{where}", range=w["range"], sample=f"{v:,.0f} views")
    if w["verdict"] == "cannot tell":
        return end("NOT_ENOUGH_DATA", "Everything up to the opening was ordinary. There are too few views to say whether the middle lost more people than usual.", range=w["range"], sample=f"{v:,.0f} views")
    return end("NO_FAULT_FOUND", f"Showings, clicks, the opening and the middle all read about as usual against {k} videos.", range=w["range"], sample=f"{v:,.0f} views")


def _clock(s: float) -> str:
    return f"{int(s) // 60}:{int(s) % 60:02d}"
