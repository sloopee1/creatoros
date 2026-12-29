/* The chat with Claude: sending, the answer as it comes, stop, cards, and the panel beside a page.
   It asks for news only while an answer is under way, so an open page does not keep a forgotten sign-in alive. */
(function () {
  "use strict";
  const $ = (s, r = document) => r.querySelector(s), $$ = (s, r = document) => Array.from(r.querySelectorAll(s));
  const store = { get(k) { try { return sessionStorage.getItem("cos:" + k); } catch (e) { return null; } }, set(k, v) { try { v === null ? sessionStorage.removeItem("cos:" + k) : sessionStorage.setItem("cos:" + k, v); } catch (e) { /* fine */ } } };
  const here = () => { const m = location.pathname.match(/^\/channels\/([0-9a-f-]{36})/); return { path: location.pathname, channel_id: m ? m[1] : null }; };
  const box = (el) => el.closest(".chat");
  const watching = new Set();

  async function get(url) {
    const r = await fetch(url, { credentials: "same-origin", headers: { "X-Requested-With": "CreatorOS" } });
    if (!r.ok) { let j = {}; try { j = await r.json(); } catch (e) { /* no body */ } const err = new Error(j.detail || r.statusText); err.status = r.status; throw err; }
    return r;
  }
  const say = (err) => { const [t, b] = CreatorOS.explain(err); CreatorOS.toast("bad", t, b); };
  const nearEnd = (log) => log.scrollHeight - log.scrollTop - log.clientHeight < 90;
  const toEnd = (log) => { log.scrollTop = log.scrollHeight; };

  function busy(c, on) { const b = $(".csay button[type=submit]", c), t = $(".csay textarea", c); if (b) b.disabled = on || (t && t.disabled); c.dataset.busy = on ? "1" : ""; }
  /* Stop takes the place of Send while an answer comes: it never moves, however fast the text grows */
  function stopper(c, id) { const s = $(".cstop", c), b = $(".csay button[type=submit]", c); if (!s) return; s.hidden = !id; b.hidden = !!id; s.disabled = false; s.textContent = "Stop"; s.dataset.chatStop = id || ""; }

  async function watch(c, id) {
    if (watching.has(id)) return;
    watching.add(id); busy(c, true); stopper(c, id);
    let miss = 0;
    try {
      while (document.contains(c)) {
        await new Promise((r) => setTimeout(r, document.hidden ? 3000 : 700));
        let j;
        try { j = await (await get("/api/v1/chat/messages/" + id)).json(); miss = 0; }
        catch (err) { if (err.status === 401) { const w = document.getElementById("m-" + id); if (w) $(".working", w).outerHTML = '<div class="note-line bad"><span>You are signed out, so this page cannot show the rest. <a href="/auth/login">Sign in</a>, then open the chat again: the answer is kept.</span></div>'; return; } if (++miss === 6) CreatorOS.toast("bad", "No connection", "CreatorOS does not answer. This page keeps trying."); if (miss > 120) return; continue; }
        const old = document.getElementById("m-" + id); if (!old) return;
        const log = $(".clog", c), stick = nearEnd(log), final = !["waiting", "working"].includes(j.state);
        if (final) old.outerHTML = j.html;
        else {                                         /* only the words change: a selection he made stays */
          const n = document.createElement("template"); n.innerHTML = j.html;
          const text = $(".cb", n.content), was = $(".cb", old), doing = $(".doing", n.content);
          if (text && !was) old.prepend(text); else if (text && was.innerHTML !== text.innerHTML) was.innerHTML = text.innerHTML;
          if (doing) $(".doing", old).textContent = doing.textContent;
        }
        if (stick) toEnd(log);
        if (final) { $(".cstatus", c).innerHTML = j.status; return; }
      }
    } finally { watching.delete(id); busy(c, false); stopper(c, null); }
  }

  async function send(c, text) {
    text = text.trim(); if (!text) return;
    if (c.dataset.busy) { CreatorOS.toast("info", "Claude is still answering", "Your message stays in the box. Wait, or press Stop."); return; }
    const t = $(".csay textarea", c), log = $(".clog", c);
    busy(c, true);
    try {
      const j = await CreatorOS.api("/api/v1/chat", { text, talk: c.dataset.talk || null, ...(c.closest(".chat-drawer") ? here() : { path: "/chat" }) });
      const e = $(".cempty", log); e && e.remove();
      log.insertAdjacentHTML("beforeend", j.html);
      t.value = ""; store.set("chat-draft", null); grow(t); toEnd(log);
      if (!c.dataset.talk) { c.dataset.talk = j.talk; if (!c.closest(".chat-drawer")) history.replaceState(null, "", "/chat/" + j.talk); const f = $(".dh a", c); if (f) f.href = "/chat/" + j.talk; }
      if (c.closest(".chat-drawer")) store.set("chat-talk", j.talk);
      busy(c, false); watch(c, j.message);
    } catch (err) { say(err); busy(c, false); }
    t.focus();
  }
  const grow = (t) => { t.style.height = "auto"; t.style.height = Math.min(t.scrollHeight + 2, innerHeight * .4) + "px"; };

  /* not connected yet: look again now and then, for five minutes, and open the box as soon as it is */
  async function comeBack(c) {
    for (let k = 0; k < 75 && document.contains(c); k++) {
      await new Promise((r) => setTimeout(r, 4000));
      if (document.hidden) continue;
      let j; try { j = await (await get("/api/v1/chat/status")).json(); } catch (e) { if (e.status === 401) return; continue; }
      const t = $(".csay textarea", c); if (!t) return;
      $(".cstatus", c).innerHTML = j.html;
      if (j.ok) { t.disabled = false; busy(c, false); return; }
    }
  }

  function start(c) {
    toEnd($(".clog", c));
    const t = $(".csay textarea", c); if (t) { t.value = store.get("chat-draft") || ""; grow(t); if (t.disabled) comeBack(c); }
    $$(".cm.claude", c).filter((m) => ["waiting", "working"].includes(m.dataset.state)).forEach((m) => watch(c, m.dataset.message));
  }

  document.addEventListener("submit", (e) => { const f = e.target.closest(".csay"); if (!f) return; e.preventDefault(); send(box(f), $("textarea", f).value); });
  document.addEventListener("input", (e) => { if (e.target.matches(".csay textarea")) { grow(e.target); store.set("chat-draft", e.target.value || null); } });
  document.addEventListener("keydown", (e) => {
    if (e.target.matches && e.target.matches(".csay textarea") && e.key === "Enter" && !e.shiftKey && !e.isComposing && matchMedia("(hover: hover)").matches) { e.preventDefault(); send(box(e.target), e.target.value); }
    if (e.key === "Escape" && !$("dialog[open]")) { const d = $(".chat-drawer"); if (d && !d.hidden) close(); }
  });
  document.addEventListener("click", async (e) => {
    const t = e.target.closest("button, a"); if (!t) return;
    const d = t.dataset;
    if ("chatSay" in d) return send(box(t), d.chatSay);
    if ("chatStop" in d) { t.disabled = true; t.textContent = "Stopping"; try { await CreatorOS.api(`/api/v1/chat/messages/${d.chatStop}/stop`); } catch (err) { say(err); t.disabled = false; t.textContent = "Stop"; } return; }
    if ("chatCard" in d) {
      const box_ = t.closest(".cards"); $$("button", box_).forEach((b) => { b.disabled = true; });
      try { const j = await CreatorOS.api("/api/v1/chat/cards/" + d.chatCard, { yes: !!d.yes }); box_.innerHTML = j.html; if (j.state !== "no") CreatorOS.toast(j.state === "pressed" ? "ok" : "bad", j.state === "pressed" ? "Sent" : "Not done", j.say, 9000); }
      catch (err) { say(err); $$("button", box_).forEach((b) => { b.disabled = false; }); }
      return;
    }
    if ("chatOpen" in d && !e.metaKey && !e.ctrlKey && !e.shiftKey) { if (location.pathname.startsWith("/chat")) { e.preventDefault(); const x = $(".csay textarea"); x && x.focus(); return; } e.preventDefault(); const dr = $(".chat-drawer"); return dr.hidden ? open(store.get("chat-talk") || "") : close(); }
    if ("chatClose" in d) return close();
    if ("chatNew" in d) return open("new");
  });

  async function open(talk) {
    const d = $(".chat-drawer"); if (!d) return;
    d.hidden = false; store.set("chat-open", "1");
    if (talk === "new") store.set("chat-talk", null);
    if (!d.innerHTML) d.innerHTML = '<div class="cempty" style="padding:40px"><b>Opening the chat</b></div>';
    try { d.innerHTML = await (await get("/api/v1/chat/panel?talk=" + encodeURIComponent(talk))).text(); }
    catch (err) { if (talk && talk !== "new" && err.status === 422) { store.set("chat-talk", null); return open(""); } say(err); d.hidden = true; store.set("chat-open", null); return; }
    const c = $(".chat", d); if (c.dataset.talk) store.set("chat-talk", c.dataset.talk);
    start(c); const t = $(".csay textarea", c); if (t && !t.disabled && matchMedia("(hover: hover)").matches) t.focus();
  }
  function close() { const d = $(".chat-drawer"); d.hidden = true; d.innerHTML = ""; store.set("chat-open", null); const b = $("[data-chat-open]"); b && b.focus(); }

  document.addEventListener("DOMContentLoaded", () => {
    const c = $(".cmain .chat");
    if (c) { start(c); if (matchMedia("(max-width: 900px)").matches) { const o = $(".ctalks details"); if (o) o.open = false; } return; }
    if (store.get("chat-open") && matchMedia("(min-width: 1100px)").matches) open(store.get("chat-talk") || "");      /* it stays open from page to page on a wide screen */
  });
})();
