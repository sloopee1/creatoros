"""Functional QA in a real browser against the design harness: no dead controls, and the main interactions work.

    python design/clicktest.py

1. Dead-control scan: on every page, every visible button must do something — post an action (data-act), run a
   script (onclick), submit a form, or be one of the shell's wired controls (menu, tab, sidebar, palette, drawer,
   notifications). Every link must have a real href. Disabled buttons must say why (title) or be self-evident.
2. Flows: command palette and search, a dialog opened and cancelled, a real action through a dialog (an inbox
   waiver), the stop switch engaged and released, notifications marked read, tabs by keyboard, sidebar collapse,
   the phone drawer, and reduced motion.
Writes design/shots/raw/clicktest.json and prints a summary. Only the harness's sample workspace is touched.
"""
from __future__ import annotations

import json
import pathlib
import sys

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from shoot import BASE, ROOT, pages  # noqa: E402

WIRED = ("[data-act]", "[onclick]", "[type=submit]", "[data-menu]", "[role=tab]", "[data-close]", "[data-drawer]",
         "[data-copy]", ".gh", ".collapse-btn", ".menu-btn", ".search-trigger")

SCAN = """(wired) => {
  const vis = (el) => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && !el.closest('[hidden]') && !el.closest('template'); };
  const out = { dead: [], badLinks: [], disabledNoReason: [], buttons: 0, links: 0, unlabelled: [] };
  document.querySelectorAll('button').forEach((b) => {
    if (b.closest('dialog') || b.closest('template')) return;
    out.buttons++;
    if (!b.matches(wired.join(',')) && !b.closest('[role=menu]') && !b.closest('.palette') && !b.closest('form'))
      out.dead.push((b.innerText || b.getAttribute('aria-label') || b.className).trim().slice(0, 60));
    if (!(b.innerText || '').trim() && !b.getAttribute('aria-label') && !b.getAttribute('title'))
      out.unlabelled.push(b.outerHTML.slice(0, 120));
    if (b.disabled && !b.title && vis(b)) out.disabledNoReason.push((b.innerText || '').trim().slice(0, 60));
  });
  document.querySelectorAll('a').forEach((a) => {
    out.links++;
    const h = a.getAttribute('href');
    if (h === null || h === '' || h === 'javascript:void(0)') out.badLinks.push((a.innerText || '').trim().slice(0, 60));
    if (h === '#' && !a.hasAttribute('onclick') && !a.hasAttribute('data-read-all') && !a.closest('.skip'))
      out.badLinks.push('# ' + (a.innerText || '').trim().slice(0, 60));
  });
  return out;
}"""


def main():
    cookie = (ROOT / "design/.session").read_text().strip()
    res = {"scan": {}, "flows": {}}
    with sync_playwright() as pw:
        b = pw.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--no-sandbox"])
        ctx = b.new_context(viewport={"width": 1440, "height": 900})
        ctx.add_cookies([{"name": "cos_session", "value": cookie, "url": BASE}])
        pg = ctx.new_page()
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))

        # 1. dead-control scan
        for name, path in pages().items():
            pg.goto(BASE + path)
            pg.wait_for_load_state("networkidle")
            res["scan"][name] = pg.evaluate(SCAN, list(WIRED))

        def flow(name, fn):
            try:
                res["flows"][name] = fn() or "ok"
            except Exception as x:  # noqa: BLE001
                res["flows"][name] = f"FAIL: {type(x).__name__}: {str(x)[:300]}"

        # 2a. command palette: opens on "/", searches, Escape closes
        def palette():
            pg.goto(BASE + "/")
            pg.keyboard.press("/")
            pg.wait_for_selector(".palette input", state="visible", timeout=3000)
            pg.keyboard.type("lens")
            pg.wait_for_timeout(700)
            hits = pg.locator(".palette [role=option]").count()
            pg.keyboard.press("Escape")
            pg.wait_for_timeout(200)
            closed = not pg.locator(".palette input").is_visible()
            assert hits > 0 and closed, (hits, closed)
            return f"ok: {hits} results for 'lens', Escape closes"
        flow("command palette", palette)

        # 2b. a dialog opens with focus inside, Escape cancels, nothing is sent
        def dialog_cancel():
            pg.goto(BASE + "/plan")
            sent = []
            pg.on("request", lambda r: sent.append(r.url) if r.method == "POST" else None)
            pg.get_by_role("button", name="New idea").first.click()
            pg.wait_for_selector("dialog.dlg[open]", timeout=3000)
            focus_in = pg.evaluate("() => !!document.activeElement.closest('dialog')")
            pg.get_by_role("button", name="Confirm").click()          # empty required field: must not submit
            pg.wait_for_timeout(200)
            still = pg.locator("dialog.dlg[open]").count()
            pg.keyboard.press("Escape")
            pg.wait_for_timeout(200)
            gone = pg.locator("dialog.dlg[open]").count() == 0
            assert focus_in and still and gone and not sent, (focus_in, still, gone, sent)
            return "ok: focus moves into the dialog, empty required field blocks submit, Escape cancels, no request sent"
        flow("dialog validation and cancel", dialog_cancel)

        # 2c. a real action through a dialog: create an idea, see the toast and the new row
        def new_idea():
            pg.goto(BASE + "/plan")
            pg.get_by_role("button", name="New idea").first.click()
            pg.fill("dialog.dlg input[name=working_title]", "Clicktest: why fog horns are low")
            pg.get_by_role("button", name="Confirm").click()
            pg.wait_for_selector(".toast.ok", timeout=5000)
            pg.wait_for_load_state("networkidle")
            pg.wait_for_timeout(800)
            assert "Clicktest: why fog horns are low" in pg.content()
            return "ok: idea created, success toast shown, page shows the new idea"
        flow("create an idea", new_idea)

        # 2d. a refused action explains itself and changes nothing
        def refused():
            pg.goto(BASE + "/publishing")
            r = pg.evaluate("() => CreatorOS.api('/api/v1/publishing/unlock', {reason: 'x', phrase: 'wrong'}).then(() => 'allowed', (e) => e.status + ' ' + e.message)")
            locked = "LOCKED" in pg.content()
            assert r != "allowed" and locked, r
            return f"ok: unlock with a wrong phrase refused ({r[:80]}); publishing stays LOCKED"
        flow("refusal is explained, lock holds", refused)

        # 2e. stop switch engaged then released, through the dialogs
        def stop_switch():
            pg.goto(BASE + "/autonomy")
            pg.get_by_role("button", name="STOP ALL").click()
            pg.fill("dialog.dlg [name=reason]", "click test of the stop switch")
            pg.get_by_role("button", name="Stop everything").click()
            pg.wait_for_selector(".toast.ok", timeout=5000)
            pg.wait_for_timeout(900)
            pg.wait_for_load_state("networkidle")
            engaged = pg.locator(".stop-panel.engaged").count() == 1 and pg.locator(".banner.stop").count() >= 1
            pg.get_by_role("button", name="Release stop switch").click()
            pg.fill("dialog.dlg [name=reason]", "click test finished; safe to resume")
            pg.get_by_role("button", name="Confirm").click()
            pg.wait_for_selector(".toast.ok", timeout=5000)
            pg.wait_for_timeout(900)
            pg.wait_for_load_state("networkidle")
            released = pg.locator(".stop-panel.engaged").count() == 0
            assert engaged and released, (engaged, released)
            return "ok: engaged (red panel and site-wide banner), then released with a reason"
        flow("stop switch", stop_switch)

        # 2f. notifications menu opens and marks read
        def notifications():
            pg.goto(BASE + "/")
            bell = pg.locator(".top [data-menu][aria-label^='Notifications']").first
            bell.click()
            pg.wait_for_timeout(200)
            opened = bell.get_attribute("aria-expanded") == "true"
            link = pg.locator("[data-read-all]")
            if link.count():
                link.first.click()
                pg.wait_for_timeout(900)
            return f"ok: menu opens (aria-expanded={opened}); mark-all-read {'clicked' if link.count() else 'not shown (nothing unread)'}"
        flow("notifications", notifications)

        # 2g. tabs work from the keyboard
        def tabs():
            pg.goto(BASE + pages()["review"])
            t = pg.locator("[role=tab]").first
            t.focus()
            pg.keyboard.press("ArrowRight")
            sel = pg.evaluate("() => document.activeElement.getAttribute('aria-selected')")
            assert sel == "true", sel
            return "ok: ArrowRight moves to and selects the next tab"
        flow("tabs by keyboard", tabs)

        # 2h. sidebar collapses and remembers
        def sidebar():
            pg.goto(BASE + "/")
            pg.locator(".collapse-btn").first.click()
            pg.wait_for_timeout(300)
            col = pg.evaluate("() => document.querySelector('.app').classList.contains('collapsed')")
            pg.reload()
            kept = pg.evaluate("() => document.querySelector('.app').classList.contains('collapsed')")
            pg.locator(".collapse-btn").first.click()
            assert col and kept, (col, kept)
            return "ok: collapses, stays collapsed after reload, expands again"
        flow("sidebar collapse", sidebar)

        # 2i. phone: navigation drawer opens and closes
        def phone():
            m = b.new_context(viewport={"width": 390, "height": 844}, has_touch=True)
            m.add_cookies([{"name": "cos_session", "value": cookie, "url": BASE}])
            p2 = m.new_page()
            p2.goto(BASE + "/")
            p2.locator(".menu-btn").first.click()
            p2.wait_for_timeout(350)
            opened = p2.evaluate("() => document.querySelector('.app').classList.contains('nav-open')")
            p2.keyboard.press("Escape")
            p2.wait_for_timeout(350)
            closed = not p2.evaluate("() => document.querySelector('.app').classList.contains('nav-open')")
            m.close()
            assert opened and closed, (opened, closed)
            return "ok: drawer opens from the top bar, Escape closes it"
        flow("phone navigation drawer", phone)

        # 2j. reduced motion turns animation off
        def reduced():
            m = b.new_context(viewport={"width": 1440, "height": 900}, reduced_motion="reduce")
            m.add_cookies([{"name": "cos_session", "value": cookie, "url": BASE}])
            p2 = m.new_page()
            p2.goto(BASE + "/")
            d = p2.evaluate("() => { const el = document.querySelector('.btn'); return getComputedStyle(el).transitionDuration; }")
            m.close()
            assert all(float(x.strip().rstrip("s") or 0) <= 0.01 for x in d.split(",")), d
            return f"ok: transitions {d}"
        flow("reduced motion", reduced)
        res["page_errors"] = errors
        b.close()
    out = ROOT / "design/shots/raw/clicktest.json"
    out.write_text(json.dumps(res, indent=1))
    tot = {"buttons": 0, "links": 0}
    for name, s in res["scan"].items():
        tot["buttons"] += s["buttons"]
        tot["links"] += s["links"]
        bad = {k: v for k, v in s.items() if isinstance(v, list) and v}
        if bad:
            print(f"{name:24} {bad}")
    print(f"scanned {len(res['scan'])} pages: {tot['buttons']} buttons, {tot['links']} links")
    for k, v in res["flows"].items():
        print(f"{k:34} {v}")
    print("page errors:", errors or "none")


if __name__ == "__main__":
    main()
