"""Walks the changed pages in a real browser on the demonstration copy (phase17/demo.py) and presses every new button, as the owner would.

    FOLDER=copy SHOTS=folder python phase17/clickthrough.py"""
import os
import pathlib
import sys

import psycopg
from playwright.sync_api import sync_playwright

B, F, OUT = os.environ.get("BASE", "http://127.0.0.1:8098"), pathlib.Path(os.environ["FOLDER"]), pathlib.Path(os.environ["SHOTS"])
errors, done = [], []


def main():
    OUT.mkdir(exist_ok=True, parents=True)
    with sync_playwright() as p:
        b = p.chromium.launch()
        c = b.new_context(viewport={"width": 1440, "height": 900})
        c.add_cookies([{"name": "cos_session", "value": (F / "cookie").read_text().strip(), "url": B}])
        g = c.new_page()
        g.on("pageerror", lambda e: errors.append(str(e)))
        g.on("response", lambda r: errors.append(f"{r.status} {r.url}") if r.status >= 400 else None)

        def go(u):
            g.goto(B + u)
            g.wait_for_load_state("networkidle")

        def ok(what, cond, said=""):
            done.append(what)
            print(("ok   " if cond else "FAIL ") + what + (f"   [{said}]" if said else ""))
            if not cond:
                errors.append(what)

        def press(name, fill=None, confirm=False):
            g.get_by_role("button", name=name, exact=True).first.click()
            if fill or confirm:
                d = g.locator("dialog.dlg")
                d.wait_for()
                for k, v in (fill or {}).items():
                    d.locator(f"[name={k}]").fill(v)
                d.locator("button[type=submit]").click()
            t = g.locator(".toast").last
            t.wait_for()
            said, bad = t.inner_text().replace("\n", " "), "bad" in (t.get_attribute("class") or "")
            g.wait_for_timeout(3100)
            g.wait_for_load_state("networkidle")
            return said, bad

        def unfold():
            g.evaluate("document.querySelectorAll('details').forEach(d => d.open = true)")

        def shot(n):
            unfold()
            g.screenshot(path=str(OUT / f"{n}.png"), full_page=True)
        go("/")
        tabs = {a.inner_text().strip().splitlines()[-1]: a.get_attribute("href") for a in g.locator(".scope-tab").all()}
        br, ct = tabs["Benny Rewinds"], tabs["Character Trial"]
        go(ct + "/analytics")
        ok("Character Trial's real figures: each video, where viewers came from", g.get_by_text("Home and subscriptions feed").count() >= 2 and g.get_by_text("Not enough to tell").count() >= 1)
        ok("a day-old video is not called a failure", g.locator("summary", has_text="Part Of Debra").get_by_text("Too early to say").count() == 1)
        ok("no figure of ours is made up: nothing from the sample is on this channel", not g.get_by_text("SAMPLE").count())
        shot("analytics-character-trial")
        go(ct + "/lessons")
        ok("the written predictions of 29 Dec are locked and listed", g.get_by_text("Quinn Saw Dexter Kill A Man").count() >= 1 and g.get_by_text("300 (60 to 1,200)").count() == 1)
        shot("lessons-character-trial")
        go(br + "/analytics")
        ok("the sample that was passed over is named so", g.locator("summary", has_text="SAMPLE: shown widely").get_by_text("People saw it and passed").count() == 1)
        ok("senders are an ID and a link only", g.locator('a[href="https://www.youtube.com/watch?v=SAMPLEaaaaa"]').count() == 1)
        shot("analytics-benny")
        go(br + "/lessons")
        ok("said against happened, with the comparison judged", g.get_by_text("Came out wrong").count() == 1 and g.get_by_text("Not shown to beat guessing").count() == 1)
        ok("a suggestion waits", g.get_by_text("Suggested by Claude").count() == 1 and g.get_by_role("button", name="Start this test").count() == 1)
        shot("lessons-benny-1")
        s, bad = press("Take it in for review")
        ok("a lesson without its test is refused, in words", bad and "never started here" in s, s)
        errors[:] = [e for e in errors if "422" not in e]
        go(br + "/lessons")
        s, bad = press("Start this test", confirm=True)
        ok("the test starts", not bad, s)
        g.get_by_role("link", name="SAMPLE: the promised scene first").first.click()
        g.wait_for_load_state("networkidle")
        ok("its videos stand side by side, and say they are not out", g.get_by_text("Waiting: CreatorOS has not seen it on YouTube").count() == 4)
        shot("test-running")
        with psycopg.connect((F / "dsn").read_text(), autocommit=True) as d:        # five weeks pass: the four sample videos of the test are out and have figures
            d.execute("""update publication set production = jsonb_build_object('slug', replace(production->>'slug', 'sample-', 'sample-new-')) where production->>'slug' ~ '^sample-[ab][12]$'""")
        s, bad = press("Work out the result")
        ok("the result is worked out by the code", not bad and g.get_by_text("was ahead in 3 of 4 pairs").count() >= 1, s)
        ok("each with its own figure", g.get_by_text("4.1 minutes from 200 views").count() == 1 and g.get_by_text("2.2 minutes from 200 views").count() == 1)
        shot("test-finished")
        go(br + "/lessons")
        s, bad = press("Take it in for review")
        ok("the lesson is taken in", not bad and g.get_by_text("It could also be").count() >= 1, s)
        s, bad = press("I checked the evidence", fill={"note": "Looked at the four sample videos"})
        ok("he says what he checked", not bad, s)
        s, bad = press("Approve it")
        ok("approved", not bad, s)
        s, bad = press("Put it to use")
        ok("in use, and marked for one channel", not bad and g.get_by_text("In use").count() >= 1, s)
        shot("lessons-benny-2")
        go(ct + "/lessons")
        ok("the lesson is not on another channel", not g.get_by_text("held Home viewers longer").count())
        go("/videos")
        g.locator("#videos li", has_text="Quinn Saw Dexter").locator("a.vt").first.click()
        g.wait_for_load_state("networkidle")
        ok("the video's page shows its locked prediction", g.get_by_text("Said before, happened after").count() == 1 and g.get_by_text("Proof on tape that Quinn knew").count() == 1)
        shot("video-quinn")
        over = []
        urls = [ct + "/analytics", ct + "/lessons", br + "/analytics", br + "/lessons", "/experiments", "/lessons", "/measure", "/", "/videos", g.url.removeprefix(B)]
        for w, h in ((1920, 1080), (1440, 900), (1180, 800), (390, 844)):
            g.set_viewport_size({"width": w, "height": h})
            for u in urls:
                go(u)
                unfold()
                if g.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth") > 0:
                    over.append((w, u))
                if w == 390 and u in urls[2:4]:
                    g.screenshot(path=str(OUT / f"phone{u.replace('/', '-')[-10:]}.png"), full_page=True)
        ok(f"{len(urls)} pages fit at four sizes", not over, str(over[:6]))
        b.close()
    print(f"{len(done)} checks, {len(errors)} problems")
    print("\n".join(errors))
    sys.exit(bool(errors))


main()
