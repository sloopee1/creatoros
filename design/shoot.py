"""Visual QA: open every page in a real browser (Chrome via Playwright) at desktop, laptop, tablet and phone widths,
save screenshots, and report HTTP errors, console errors, failed requests, horizontal overflow and dead links.

    python design/shoot.py [--widths 1440,1024,768,390] [--only home,variants] [--out design/shots/raw]
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys

import psycopg
from playwright.sync_api import sync_playwright

ROOT = pathlib.Path(__file__).resolve().parent.parent
BASE = "http://127.0.0.1:8765"


def pages():
    dsn = (ROOT / "design/.dsn").read_text().strip()
    with psycopg.connect(dsn) as c:
        one = lambda q: (c.execute(q).fetchone() or [None])[0]  # noqa: E731
        prod = one("select id from production where status = 'done' order by created_at limit 1")
        run_ = one("select id from autonomy_run order by created_at limit 1")
        var = one("select id from variant where kind = 'derivative' order by created_at limit 1")
        loc = one("select id from variant where kind = 'localisation' limit 1")
        par = one("select parent_production_id from variant limit 1")
        opp = one("select id from opportunity limit 1")
        tri = one("select id from trial limit 1")
        ch = one("select id from channel order by name limit 1")
        src = one("select id from acquisition_run order by created_at limit 1")
    p = {"morning": "/", "home": "/control-room", "channels": "/channels", "channel": f"/channels/{ch}", "opportunities": "/opportunities",
         "opportunity": f"/opportunities/{opp}", "proposals": "/proposals", "plan": "/plan", "productions": "/productions",
         "review": f"/review/{prod}", "pipelines": "/pipelines", "editor": "/pipelines/narrated_documentary/edit",
         "variants": "/variants", "variant": f"/variants/{var}", "localisation_variant": f"/variants/{loc}", "parent": f"/variants/parent/{par}",
         "localisation": "/localisation", "inbox": "/inbox", "publishing": "/publishing", "measure": "/measure",
         "experiments": "/experiments", "experiment": f"/experiments/{tri}", "lessons": "/lessons", "comparer": "/comparer", "rules": "/rules",
         "autonomy": "/autonomy", "run": f"/autonomy/runs/{run_}", "interventions": "/interventions", "activity": "/activity",
         "sourcing": "/sourcing", "sourcing_run": f"/sourcing/{src}", "assets": "/assets", "settings": "/settings"}
    return p


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--widths", default="1440")
    ap.add_argument("--only", default="")
    ap.add_argument("--out", default=str(ROOT / "design/shots/raw"))
    ap.add_argument("--full", action="store_true")
    a = ap.parse_args()
    out = pathlib.Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    cookie = (ROOT / "design/.session").read_text().strip()
    report = {}
    targets = pages()
    if a.only:
        targets = {k: v for k, v in targets.items() if k in a.only.split(",")}
    with sync_playwright() as pw:
        b = pw.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--no-sandbox"])
        for w in [int(x) for x in a.widths.split(",")]:
            ctx = b.new_context(viewport={"width": w, "height": 900 if w > 800 else 844}, device_scale_factor=1)
            ctx.add_cookies([{"name": "cos_session", "value": cookie, "domain": "127.0.0.1", "path": "/"}])
            for name, path in targets.items():
                pg = ctx.new_page()
                errs, fails = [], []
                pg.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
                pg.on("pageerror", lambda x: errs.append(str(x)))
                # a <video> element cancels its first range request once it has metadata: that abort is not a failure
                pg.on("requestfailed", lambda r: None if (r.resource_type == "media" and "ERR_ABORTED" in (r.failure or "")) else fails.append(r.url))
                r = pg.goto(BASE + path, wait_until="networkidle")
                overflow = pg.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
                links = pg.evaluate("Array.from(document.querySelectorAll('a[href]')).map(a=>a.getAttribute('href'))"
                                    ".filter(h=>h&&h.startsWith('/')&&!h.startsWith('/api/'))")
                pg.screenshot(path=str(out / f"{name}-{w}.png"), full_page=a.full)
                report[f"{name}@{w}"] = {"status": r.status if r else None, "console": errs[:5], "failed": fails[:5],
                                         "overflow_px": overflow, "links": sorted(set(links))}
                pg.close()
            ctx.close()
        # dead links: every internal link found, requested once
        seen, dead = set(), []
        ctx = b.new_context()
        ctx.add_cookies([{"name": "cos_session", "value": cookie, "domain": "127.0.0.1", "path": "/"}])
        for v in report.values():
            for h in v["links"]:
                h = h.split("#")[0]
                if h in seen or not h:
                    continue
                seen.add(h)
                resp = ctx.request.get(BASE + h, max_redirects=0)
                if resp.status >= 400:
                    dead.append((h, resp.status))
        b.close()
    bad = {k: v for k, v in report.items() if (v["status"] or 0) >= 400 or v["console"] or v["failed"] or v["overflow_px"] > 0}
    for k, v in report.items():
        print(f"{k:28} {v['status']} overflow={v['overflow_px']} console={len(v['console'])} failed={len(v['failed'])}")
    print("problems:", json.dumps({k: {x: v[x] for x in ('status', 'console', 'failed', 'overflow_px')} for k, v in bad.items()}, indent=1))
    print(f"links checked: {len(seen)}; dead: {dead}")
    return 1 if bad or dead else 0


if __name__ == "__main__":
    sys.exit(main())
