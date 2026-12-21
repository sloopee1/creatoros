"""Accessibility QA: run axe-core (WCAG 2.1 A and AA rules) on every page of the design harness, plus a keyboard
check that the skip link and focus rings work. axe-core is a QA tool only; it is not part of CreatorOS.

    AXE=/path/to/axe.min.js python design/a11y.py
"""
from __future__ import annotations

import json
import os
import pathlib
import sys

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from shoot import BASE, ROOT, pages  # noqa: E402

AXE = pathlib.Path(os.environ.get("AXE", "/tmp/axe/node_modules/axe-core/axe.min.js")).read_text()


def main():
    cookie = (ROOT / "design/.session").read_text().strip()
    out = {}
    with sync_playwright() as pw:
        b = pw.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--no-sandbox"])
        ctx = b.new_context(viewport={"width": 1440, "height": 900})
        ctx.add_cookies([{"name": "cos_session", "value": cookie, "url": BASE}])
        pg = ctx.new_page()
        for name, path in pages().items():
            pg.goto(BASE + path)
            pg.wait_for_load_state("networkidle")
            pg.add_script_tag(content=AXE)
            r = pg.evaluate("""async () => { const r = await axe.run(document, { runOnly: { type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'] } });
                return r.violations.map(v => ({ id: v.id, impact: v.impact, help: v.help, n: v.nodes.length,
                                                 where: v.nodes.slice(0, 8).map(x => x.target.join(' ') + ' :: ' + (x.failureSummary || '').split('\\n')[1]) })); }""")
            out[name] = r
        # keyboard: first Tab reaches the skip link, Enter moves focus to main, focus is visible
        pg.goto(BASE + "/")
        pg.keyboard.press("Tab")
        first = pg.evaluate("() => document.activeElement.textContent.trim()")
        ring = pg.evaluate("() => getComputedStyle(document.activeElement).outlineStyle + ' ' + getComputedStyle(document.activeElement).boxShadow")
        pg.keyboard.press("Enter")
        main = pg.evaluate("() => document.activeElement.id")
        out["_keyboard"] = {"first_tab": first, "focus_style": ring, "after_skip": main}
        b.close()
    (ROOT / "design/shots/raw/a11y.json").write_text(json.dumps(out, indent=1))
    total = 0
    for name, vs in out.items():
        if name.startswith("_"):
            continue
        for v in vs:
            total += v["n"]
            print(f"{name:22} {v['impact']:9} {v['id']:28} x{v['n']}  {v['where'][0][:150]}")
    print("violations:", total)
    print("keyboard:", out["_keyboard"])


if __name__ == "__main__":
    main()
