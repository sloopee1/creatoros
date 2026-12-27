"""One clock for every page. The day, the week and every written time follow the timezone set in CREATOROS_TZ
(Australia/Sydney unless changed), never the clock of the machine, which runs on UTC inside a container.

A week is Monday to Sunday. `now` is always read when it is needed; nothing here remembers a date. Two things keep their
own calendar on purpose: YouTube's analytics days and API quota (Pacific time), and the cost ledger's month (UTC)."""
from __future__ import annotations

import datetime as dt
import os
from zoneinfo import ZoneInfo

UTC = dt.timezone.utc
PACIFIC = ZoneInfo("America/Los_Angeles")


def tz() -> ZoneInfo:
    return ZoneInfo(os.environ.get("CREATOROS_TZ", "Australia/Sydney"))


def place() -> str:
    """'Sydney': the word written beside a time."""
    return tz().key.split("/")[-1].replace("_", " ")


def now() -> dt.datetime:
    return dt.datetime.now(UTC)


def local(t: dt.datetime) -> dt.datetime:
    return (t if t.tzinfo else t.replace(tzinfo=UTC)).astimezone(tz())


def today(at: dt.datetime | None = None) -> dt.date:
    return local(at or now()).date()


def week_start(d: dt.date) -> dt.date:
    return d - dt.timedelta(days=d.weekday())


def start_of(d: dt.date) -> dt.datetime:
    """Midnight at the start of this day, here. Right across a daylight-saving change, when a day is 23 or 25 hours long."""
    return dt.datetime.combine(d, dt.time(), tz())


# -- words ------------------------------------------------------------------------------------------------

def day(d: dt.date) -> str:
    """Mon 28 Dec, with the year only when it is not this one."""
    d = local(d).date() if isinstance(d, dt.datetime) else d
    return f"{d:%a %-d %b}" + ("" if abs((d - today()).days) < 180 else f" {d:%Y}")


def at(t: dt.datetime) -> str:
    """Mon 28 Dec, 02:00"""
    return f"{day(t)}, {local(t):%H:%M}"


def full(t: dt.datetime) -> str:
    return f"{local(t):%A %-d %B %Y, %H:%M} {place()}"


def span(a: dt.date, b: dt.date) -> str:
    """Mon 28 Dec to Sun 3 Jan"""
    return f"{day(a)} to {day(b)}"


def near(d: dt.date, ref: dt.date | None = None) -> str:
    """'today', 'tomorrow', 'in 3 days', '2 days ago'."""
    n = (d - (ref or today())).days
    return {0: "today", 1: "tomorrow", -1: "yesterday"}.get(n) or (f"in {n} days" if n > 0 else f"{-n} days ago")


def week_word(monday: dt.date, ref: dt.date | None = None) -> str:
    """'This week', 'Next week', 'Last week', 'In 3 weeks', '2 weeks ago'."""
    n = (monday - week_start(ref or today())).days // 7
    return {0: "This week", 1: "Next week", -1: "Last week"}.get(n) or (f"In {n} weeks" if n > 0 else f"{-n} weeks ago")
