"""Presses every owner control in a real browser, as Hamdan would, and checks what each one did. Used on a demonstration copy, never on his PC.

    BASE=http://127.0.0.1:8099 COOKIE=file CONTROL=folder SHOTS=folder python phase14/clickthrough.py"""
import json
import os
import pathlib
import sys

from playwright.sync_api import sync_playwright

B, CTL, OUT = os.environ["BASE"], pathlib.Path(os.environ["CONTROL"]), pathlib.Path(os.environ["SHOTS"])
errors, done = [], []


def main():
    with sync_playwright() as p:
        b = p.chromium.launch()
        c = b.new_context(viewport={"width": 1440, "height": 900})
        c.add_cookies([{"name": "cos_session", "value": pathlib.Path(os.environ["COOKIE"]).read_text().strip(), "url": B}])
        g = c.new_page()
        g.on("pageerror", lambda e: errors.append(str(e)))
        g.on("response", lambda r: errors.append(f"{r.status} {r.url}") if r.status >= 500 else None)
        state = lambda: json.loads((CTL / "state.json").read_text())  # noqa: E731
        reqs = lambda: json.loads((CTL / "requests.json").read_text())["requests"]  # noqa: E731

        def home():
            g.goto(B + "/")
            g.wait_for_load_state("networkidle")

        def video(title):
            home()
            g.locator("#videos tr", has_text=title).get_by_role("link", name="Change").click()
            g.wait_for_load_state("networkidle")

        def press(name, fill=None, confirm=None, shot=None, scope=None):
            (scope or g).get_by_role("button", name=name, exact=True).first.click()
            if fill is not None or confirm:
                d = g.locator("dialog.dlg")
                d.wait_for()
                for k, v in (fill or {}).items():
                    f = d.locator(f"[name={k}]")
                    f.select_option(index=v) if isinstance(v, int) else f.fill(v)
                if shot:
                    g.screenshot(path=str(OUT / shot))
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
        home()
        s = press("Allow it", confirm=True, shot="1-allow.png")
        ok("allow voicing", state()["voice_allowed"] is True and g.get_by_text("may voice videos by itself").count(), s)
        s = press("Stop that", confirm=True)
        ok("stop voicing", state()["voice_allowed"] is False, s)
        s = press("Pause all video making")
        ok("pause everything", state()["making"] is False and g.get_by_text("Video making is paused").count(), s)
        g.screenshot(path=str(OUT / "2-paused.png"))
        s = press("Carry on with everything")
        ok("carry on with everything", state()["making"] is True, s)
        s = press("Pause Marlo Does Lore")
        ok("pause one channel", state()["paused_channels"] == ["Marlo Does Lore"], s)
        s = press("Carry on with Marlo Does Lore")
        ok("carry on with one channel", state()["paused_channels"] == [], s)
        video("Zuko")
        s = press("Stop it")
        ok("stop one video", state()["videos"]["benny-ep02-zuko"]["stopped"] is True, s)
        s = press("Carry on")
        ok("carry on with one video", state()["videos"]["benny-ep02-zuko"]["stopped"] is False, s)
        s = press("Put it first")
        ok("put a video first", state()["first"][0] == "benny-ep02-zuko", s)
        video("How Long Would It Take Hank")
        g.screenshot(path=str(OUT / "3-failed.png"), full_page=True)
        s = press("Try again")
        ok("try again", bool(state()["videos"]["ep09-hank"].get("retry")), s)
        s = press("Move it", fill={"to": "2027-01-10T11:40"}, shot="4-move.png")
        ok("move a slot", reqs()[-1]["action"] == "move" and reqs()[-1]["target"]["to"].startswith("2027-01-10T11:40"), s)
        g.screenshot(path=str(OUT / "5-moved.png"), full_page=True)
        s = press("Take back")
        ok("take a request back", reqs()[-1]["status"] == "taken_back", s)
        s = press("Swap it", fill={"other": 1}, shot="6-swap.png")
        ok("swap two slots", reqs()[-1]["action"] == "swap", s)
        video("Classic Patrick")
        s = press("Another topic", fill={"words": "Something about Plankton instead"}, shot="7-topic.png")
        ok("refuse a topic", reqs()[-1]["action"] == "refuse_topic" and reqs()[-1]["words"] == "Something about Plankton instead", s)
        video("Kid Toph")
        s = press("Skip it", confirm=True, shot="8-skip.png")
        ok("skip a slot", reqs()[-1]["action"] == "skip", s)
        video("Modern SpongeBob")
        s = press("Ask for a change", fill={"words": "The music is too loud under the last case"}, shot="9-change.png")
        ok("ask for a change", reqs()[-1]["action"] == "change" and reqs()[-1]["words"].startswith("The music"), s)
        video("Quinn Knew")
        s = press("Mark as uploaded")
        ok("mark as uploaded", state()["videos"]["ep06-quinn"]["uploaded"] is True, s)
        s = press("It is not uploaded")
        ok("take the upload mark off", state()["videos"]["ep06-quinn"]["uploaded"] is False, s)
        # a refusal is said in words, and nothing changes
        n = len(reqs())
        video("Finale verdict")
        g.get_by_role("button", name="Move it", exact=True).click()
        g.locator("dialog.dlg [name=to]").fill("2026-12-01T10:00")
        g.locator("dialog.dlg button[type=submit]").click()
        t = g.locator(".toast.bad")
        t.wait_for()
        ok("a time that has passed is refused", len(reqs()) == n, t.inner_text().replace("\n", " "))
        # an answer from one of Claude's runs
        r = next(x for x in reqs() if x["action"] == "skip" and x["status"] == "open")
        (CTL / "answers" / f"{r['id']}.json").write_text(json.dumps({"id": r["id"], "status": "done", "result": "Skipped. Kid Toph moves to Sun 24 Jan, 05:10.", "at": "2026-12-28T02:14:00+11:00"}))
        home()
        ok("Claude's answer is shown", g.get_by_text("Kid Toph moves to Sun 24 Jan").count() > 0)
        g.screenshot(path=str(OUT / "10-morning.png"), full_page=True)
        g.set_viewport_size({"width": 390, "height": 844})
        home()
        wide = g.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
        ok("the page fits a phone", wide <= 0, f"{wide} px over")
        video("Zuko")
        g.screenshot(path=str(OUT / "11-phone.png"), full_page=True)
        ok("the video page fits a phone", g.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth") <= 0)
        b.close()
    print(f"{len(done)} checks, {len(errors)} problems")
    print("\n".join(errors))
    sys.exit(bool(errors))


main()
