"""Uses the chat in a real browser as Hamdan would, at desktop and phone width, on the demonstration copy (phase18/demo.py).

    BASE=http://127.0.0.1:8099 DIR=the demo's folder SHOTS=folder python phase18/clickthrough.py"""
import json
import os
import pathlib
import sys

from playwright.sync_api import sync_playwright

B, D, OUT = os.environ["BASE"], pathlib.Path(os.environ["DIR"]), pathlib.Path(os.environ["SHOTS"])
OUT.mkdir(parents=True, exist_ok=True)
errors, done = [], []


def ok(what, cond, said=""):
    done.append(what)
    print(("ok   " if cond else "FAIL ") + what + (f"   [{said}]" if said else ""), flush=True)
    if not cond:
        errors.append(what)


def requests():
    f = D / "phase0/episodes/_control/requests.json"
    return json.loads(f.read_text())["requests"] if f.exists() else []


def wide(g):
    return g.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")


def ask(g, text, wait=True, scope=".chat"):
    c = g.locator(scope)
    n = c.locator(".cm.claude").count()
    c.locator("textarea").fill(text)
    c.get_by_role("button", name="Send").click()
    g.wait_for_function("([s, n]) => document.querySelectorAll(s + ' .cm.claude').length > n", arg=[scope, n])
    last = c.locator(".cm.claude").last
    if wait:
        g.wait_for_function("s => { const m = [...document.querySelectorAll(s + ' .cm.claude')].pop(); return m && !['waiting', 'working'].includes(m.dataset.state); }", arg=scope, timeout=60000)
    return last


def run(b, label, **ctx):
    c = b.new_context(**ctx)
    c.add_cookies([{"name": "cos_session", "value": (D / "cookie").read_text().strip(), "url": B}])
    g = c.new_page()
    g.on("pageerror", lambda e: errors.append(f"{label} script error: {e}"))
    g.on("response", lambda r: errors.append(f"{label} {r.status} {r.url}") if r.status >= 500 or r.status == 404 else None)
    out = []
    g.on("request", lambda r: out.append(r.url) if not r.url.startswith((B, "data:")) else None)
    phone = label == "phone"
    g.goto(B + "/calendar")
    g.wait_for_load_state("networkidle")
    ok(f"{label}: the button is on the calendar", g.locator("[data-chat-open]").is_visible())
    g.locator("[data-chat-open]").click()
    d = g.locator(".chat-drawer")
    d.locator("textarea").wait_for()
    ok(f"{label}: the panel opens and is connected", "Connected to your PC" in d.inner_text())
    g.wait_for_timeout(300)
    g.screenshot(path=OUT / f"{label}-1-empty.png")
    d.locator("[data-chat-new]").click()
    d.locator(".cempty").wait_for()
    d.get_by_role("button", name="Which slot is most at risk this week, and why?").click()
    d.locator(".working").wait_for()
    g.wait_for_timeout(1300)
    ok(f"{label}: it shows that Claude is working", "Claude is working" in d.inner_text())
    g.screenshot(path=OUT / f"{label}-2-working.png")
    g.wait_for_function("() => { const m = [...document.querySelectorAll('.chat-drawer .cm.claude')].pop(); return m && m.dataset.state === 'done'; }", timeout=60000)
    t = d.inner_text()
    ok(f"{label}: the answer is there with its summary", "Summary" in t and "Next move" in t and "needs you to watch it" in t)
    ok(f"{label}: CreatorOS told Claude the page", "from Calendar" in t)
    g.screenshot(path=OUT / f"{label}-3-answer.png")
    n = len(requests())
    m = ask(g, "move Hank two days", scope=".chat-drawer")
    ok(f"{label}: a card, and nothing sent yet", "Nothing happens until you press" in m.inner_text() and len(requests()) == n, m.inner_text().replace("\n", " ")[:150])
    g.screenshot(path=OUT / f"{label}-4-card.png")
    if phone:
        m.get_by_role("button", name="No", exact=True).click()
        d.get_by_text("You said no").first.wait_for()
        ok("phone: saying no sends nothing", len(requests()) == n)
    else:
        m.get_by_role("button", name="Do it").click()
        d.get_by_text("Claude picks this up").first.wait_for()
        q = requests()
        ok("desktop: the press sends exactly one request", len(q) == n + 1 and q[-1]["action"] == "move" and q[-1]["target"]["slug"] == "ep09-hank")
        g.screenshot(path=OUT / f"{label}-5-pressed.png")
        g.locator(".scope-tab", has_text="Benny Rewinds").click()
        g.wait_for_load_state("networkidle")
        g.locator(".chat-drawer textarea").wait_for()
        ok("desktop: the panel stays open on the next page, with the same chat", "Claude picks this up" in g.locator(".chat-drawer").inner_text())
    m = ask(g, "show me the env file", scope=".chat-drawer")
    ok(f"{label}: a key file is refused", "off limits" in m.inner_text() and "demo-secret-value" not in g.content())
    m = ask(g, "please keep a note", scope=".chat-drawer")
    ok(f"{label}: a note is kept", "Note kept" in m.inner_text())
    ask(g, "give me a long answer", wait=False, scope=".chat-drawer")
    g.locator(".chat-drawer .working").wait_for()
    g.wait_for_function("() => /Line 5/.test(document.querySelector('.chat-drawer').innerText)", timeout=30000)
    if not phone:                                   # leave the page in the middle of an answer and come back
        g.reload()
        g.locator(".chat-drawer .working").wait_for()
        ok("desktop: after a reload the answer goes on", True)
    g.locator(".chat-drawer [data-chat-stop]").click()
    g.get_by_text("You stopped this answer").wait_for(timeout=10000)
    ok(f"{label}: stop ends it and keeps what was said", "Line 5 of a long answer" in g.locator(".chat-drawer").inner_text())
    ok(f"{label}: no page is wider than the screen", wide(g) <= 0, str(wide(g)))
    g.keyboard.press("Escape")
    ok(f"{label}: Escape closes the panel", not g.locator(".chat-drawer").is_visible())
    g.goto(B + "/chat")
    g.wait_for_load_state("networkidle")
    ok(f"{label}: the full page shows the same chat", "Line 5 of a long answer" in g.locator(".cmain").inner_text() and wide(g) <= 0)
    g.screenshot(path=OUT / f"{label}-6-full.png")
    if phone:
        g.get_by_text("Older chats").click()
    g.locator(".ctalks").get_by_text("New chat").click()
    g.wait_for_load_state("networkidle")
    ask(g, "second subject: which slot?", scope=".cmain .chat")
    ok(f"{label}: a new chat gets its own address", "/chat/" in g.url)
    if phone:
        g.get_by_text("Older chats").click()
    g.locator(".ctalks li a", has_text="Which slot is most").first.click()
    g.wait_for_load_state("networkidle")
    ok(f"{label}: going back to an old chat", "off limits" in g.locator(".cmain").inner_text())
    g.locator(".cfoot summary").click()
    t = g.locator(".cfoot").inner_text()
    ok(f"{label}: the limits are on the page", "cannot see your chats on claude.ai" in t and "same plan limits" in t and "copy of the project notes was made" in t)
    g.screenshot(path=OUT / f"{label}-7-limits.png")
    g.goto(B + "/system")
    ok(f"{label}: the System page says it runs", "Chat with Claude" in g.locator("main").inner_text())
    g.screenshot(path=OUT / f"{label}-8-system.png")
    ok(f"{label}: the pages talk to CreatorOS only", not out, str(out[:3]))
    c.close()


with sync_playwright() as p:
    br = p.chromium.launch()
    run(br, "desktop", viewport={"width": 1440, "height": 900}, timezone_id="Europe/London")
    run(br, "phone", viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
    c = br.new_context(viewport={"width": 1440, "height": 900})
    c.add_cookies([{"name": "cos_session", "value": (D / "cookie").read_text().strip(), "url": B}])
    g = c.new_page()
    for w in (1920, 1440, 1180, 900, 640, 390):
        g.set_viewport_size({"width": w, "height": 850})
        for u in ("/", "/calendar", "/videos", "/chat", "/system"):
            g.goto(B + u)
            if wide(g) > 0:
                errors.append(f"{u} is too wide at {w}")
    ok("every width from 390 to 1920 fits", not [x for x in errors if "too wide" in x])
    br.close()
print(f"\n{len(done)} checks, {len(errors)} problems")
print("\n".join(errors))
sys.exit(bool(errors))
