"""Presses every owner control and walks every page in a real browser, as Hamdan would, and checks what each one did.
Used on a demonstration copy, never on his PC. Needs a plan with an unfinished, a failed, a finished and an open video.

    BASE=http://127.0.0.1:8099 COOKIE=file CONTROL=folder SHOTS=folder python phase16/clickthrough.py"""
import datetime as dt
import json
import os
import pathlib
import re
import sys

from playwright.sync_api import sync_playwright

B, CTL, OUT = os.environ["BASE"], pathlib.Path(os.environ["CONTROL"]), pathlib.Path(os.environ["SHOTS"])
UNFINISHED, FAILED, FINISHED, IDEA_CH = os.environ.get("NAMES", "Classic Patrick;Hank Should Have Caught;Modern SpongeBob;Marlo Does Lore").split(";")
errors, done = [], []


def main():
    with sync_playwright() as p:
        b = p.chromium.launch()
        c = b.new_context(viewport={"width": 1440, "height": 900}, timezone_id="Europe/London")          # a browser elsewhere still sees Sydney times
        c.add_cookies([{"name": "cos_session", "value": pathlib.Path(os.environ["COOKIE"]).read_text().strip(), "url": B}])
        g = c.new_page()
        g.on("pageerror", lambda e: errors.append(str(e)))
        g.on("response", lambda r: errors.append(f"{r.status} {r.url}") if r.status >= 500 or r.status == 404 else None)
        state = lambda: json.loads((CTL / "state.json").read_text())  # noqa: E731
        reqs = lambda: json.loads((CTL / "requests.json").read_text())["requests"]  # noqa: E731

        def go(u):
            g.goto(B + u)
            g.wait_for_load_state("networkidle")

        def video(title):
            go("/videos")
            g.locator("#videos li", has_text=title).locator("a.vt").first.click()
            g.wait_for_load_state("networkidle")

        def press(name, fill=None, confirm=None, scope=None):
            (scope or g).get_by_role("button", name=name, exact=True).first.click()
            if fill is not None or confirm:
                d = g.locator("dialog.dlg")
                d.wait_for()
                for k, v in (fill or {}).items():
                    f = d.locator(f"[name={k}]")
                    f.select_option(index=v) if isinstance(v, int) else f.fill(v)
                d.locator("button[type=submit]").click()
            t = g.locator(".toast").last
            t.wait_for()
            said = t.inner_text().replace("\n", " ")
            if "bad" in (t.get_attribute("class") or ""):
                errors.append(f"{name}: {said}")
            g.wait_for_timeout(3100)
            g.wait_for_load_state("networkidle")
            return said

        def ok(what, cond, said=""):
            done.append(what)
            print(("ok   " if cond else "FAIL ") + what + (f"   [{said}]" if said else ""))
            if not cond:
                errors.append(what)
        go("/")
        s = press("Allow it", confirm=True)
        ok("allow voicing", state()["voice_allowed"] is True and g.get_by_text("may voice videos by itself").count(), s)
        s = press("Stop that", confirm=True)
        ok("stop voicing", state()["voice_allowed"] is False, s)
        s = press("Pause all video making")
        ok("pause everything", state()["making"] is False and g.get_by_text("Video making is paused").count() and g.locator(".ch-card", has_text="Paused").count() == 4, s)
        s = press("Carry on with everything")
        ok("carry on with everything", state()["making"] is True, s)
        g.locator(".scope-tab", has_text="Marlo Does Lore").click()
        s = press("Pause Marlo Does Lore")
        ok("pause one channel, from its own page", state()["paused_channels"] == ["Marlo Does Lore"], s)
        s = press("Carry on with Marlo Does Lore")
        ok("carry on with one channel", state()["paused_channels"] == [], s)
        video(UNFINISHED)
        s = press("Stop it")
        ok("stop one video", any(v.get("stopped") for v in state()["videos"].values()), s)
        s = press("Carry on")
        ok("carry on with one video", not any(v.get("stopped") for v in state()["videos"].values()), s)
        s = press("Put it first")
        ok("put a video first", bool(state()["first"]), s)
        video(FAILED)
        s = press("Try again")
        ok("try again", any(v.get("retry") for v in state()["videos"].values()), s)
        to = (dt.datetime.now() + dt.timedelta(days=16)).strftime("%Y-%m-%dT11:41")
        s = press("Move it", fill={"to": to})
        ok("move a slot", reqs()[-1]["action"] == "move" and reqs()[-1]["target"]["to"].startswith(to), s)
        go("/videos")
        ok("the move shows on the Videos page", g.locator("#videos li", has_text=FAILED).get_by_text("Change asked for").count() == 1)
        video(FAILED)
        s = press("Take back")
        ok("take a request back", reqs()[-1]["status"] == "taken_back", s)
        s = press("Swap it", fill={"other": 1})
        ok("swap two slots", reqs()[-1]["action"] == "swap", s)
        press("Take back")
        video(UNFINISHED)
        s = press("Another topic", fill={"words": "Something about Plankton instead"})
        ok("refuse a topic", reqs()[-1]["action"] == "refuse_topic" and reqs()[-1]["words"] == "Something about Plankton instead", s)
        press("Take back")
        s = press("Skip it", confirm=True)
        ok("skip a slot", reqs()[-1]["action"] == "skip", s)
        press("Take back")
        video(FINISHED)
        ok("the upload pack is there to copy", g.get_by_role("button", name="Copy title").count() == 1 and g.locator("main img").count() == 2)
        s = press("Ask for a change", fill={"words": "The music is too loud under the last case"})
        ok("ask for a change", reqs()[-1]["action"] == "change", s)
        press("Take back")
        s = press("Mark as uploaded")
        ok("mark as uploaded", any(v.get("uploaded") for v in state()["videos"].values()) and g.get_by_text("The text and thumbnails you used").count() == 1, s)
        s = press("It is not uploaded")
        ok("take the upload mark off", not any(v.get("uploaded") for v in state()["videos"].values()), s)
        # a refusal is said in words, and nothing changes
        n = len(reqs())
        video(FAILED)
        g.get_by_role("button", name="Move it", exact=True).click()
        g.locator("dialog.dlg [name=to]").fill("2026-12-01T10:00")
        g.locator("dialog.dlg button[type=submit]").click()
        t = g.locator(".toast.bad")
        t.wait_for()
        ok("a time that has passed is refused", len(reqs()) == n, t.inner_text().replace("\n", " "))
        errors[:] = [e for e in errors if "422" not in e]
        # an idea into a slot
        g.locator(".scope-tab", has_text=IDEA_CH).click()
        g.get_by_role("link", name="Ideas", exact=True).click()
        g.wait_for_load_state("networkidle")
        s = press("Use this one", fill={"slot_id": 0}, scope=g.locator("#ideas li").first)
        ok("ask for an idea", reqs()[-1]["words"].startswith("Use this idea: ") and g.locator("#ideas li", has_text="Asked for").count() == 1, s)
        s = press("Take back", scope=g.locator("#ideas li").first)
        ok("take the idea back", reqs()[-1]["status"] == "taken_back", s)
        # the calendar
        g.locator(".scope-tab", has_text="All channels").click()
        g.get_by_role("link", name="Calendar", exact=True).click()
        g.wait_for_load_state("networkidle")
        first = g.locator(".cal-tools h2").inner_text()
        g.get_by_role("link", name="Later week").click()
        g.wait_for_load_state("networkidle")
        nxt = g.locator(".cal-tools h2").inner_text()
        ok("next week is another week and says so", nxt != first and g.locator(".cal-tools").get_by_text("Next week").count() == 1, nxt)
        g.locator(".scope-tab", has_text="Benny Rewinds").click()
        g.wait_for_load_state("networkidle")
        ok("the same week on another channel", g.locator(".cal-tools h2").inner_text() == nxt and not g.locator(".cal-e", has_text="Marlo Does Lore").count())
        # search by the words he would type
        for w, to in (("stop switch", "/autonomy"), ("rights", "/assets"), ("audit", "/activity"), ("pipeline", "/pipelines")):
            g.keyboard.press("Control+k")
            g.locator(".palette input").fill(w)
            g.wait_for_timeout(400)
            ok(f"search finds {w}", g.locator(f'.palette a[href="{to}"]').count() == 1)
            g.keyboard.press("Escape")
        # every page of the menu, at four sizes
        go("/")
        urls = ["/"]
        for tab in [a.get_attribute("href") for a in g.locator(".scope-tab").all()]:
            go(tab)
            urls += [a.get_attribute("href") for a in g.locator(".nav a").all()]
        for u in list(dict.fromkeys(urls)):
            go(u)
            urls += [a.get_attribute("href") for a in g.locator(".subnav a").all()]
        urls = list(dict.fromkeys(urls))
        over = []
        for w, h in ((1920, 1080), (1440, 900), (1180, 800), (390, 844)):
            g.set_viewport_size({"width": w, "height": h})
            for u in urls:
                go(u)
                if g.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth") > 0:
                    over.append((w, u))
                if w in (1440, 390) and re.fullmatch(r"/|/calendar|/ideas|/videos", u):
                    g.screenshot(path=str(OUT / f"walk{re.sub('/', '-', u)}-{w}.png"))
        ok(f"{len(urls)} pages open and fit at four sizes", not over, str(over[:4]))
        b.close()
    print(f"{len(done)} checks, {len(errors)} problems")
    print("\n".join(errors))
    sys.exit(bool(errors))


main()
