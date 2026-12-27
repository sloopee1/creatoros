/* CreatorOS interface behaviour: one small script for every page. No framework, no build step.
   Every action posts to the existing API with the same-site header; the server (policy engine) decides. */
(function () {
  "use strict";
  const $ = (s, r = document) => r.querySelector(s), $$ = (s, r = document) => Array.from(r.querySelectorAll(s));
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const store = { get(k, d) { try { const v = localStorage.getItem("cos:" + k); return v === null ? d : JSON.parse(v); } catch (e) { return d; } },
                  set(k, v) { try { localStorage.setItem("cos:" + k, JSON.stringify(v)); } catch (e) { /* storage unavailable: fine */ } } };
  const ICON = (n) => { const t = document.getElementById("i-" + n); return t ? t.innerHTML : ""; };

  /* ---------- toasts */
  function toast(kind, title, body, ms) {
    let box = $(".toasts");
    if (!box) { box = document.createElement("div"); box.className = "toasts"; box.setAttribute("role", "status"); box.setAttribute("aria-live", "polite"); document.body.append(box); }
    const t = document.createElement("div");
    t.className = "toast " + (kind || "info");
    t.innerHTML = ICON(kind === "ok" ? "circle-check" : kind === "bad" ? "octagon-alert" : "info") + `<div><b>${esc(title)}</b>${body ? `<span>${esc(body)}</span>` : ""}</div>`;
    box.append(t);
    setTimeout(() => { t.classList.add("out"); setTimeout(() => t.remove(), 250); }, ms || (kind === "bad" ? 9000 : 4000));
  }

  /* ---------- dialogs (confirm and small forms), accessible: native <dialog>, focus trapped, Esc cancels */
  function dialog({ title, body, fields, confirmLabel, danger, tone }) {
    return new Promise((resolve) => {
      const d = document.createElement("dialog");
      d.className = "dlg";
      const fid = "f" + Math.random().toString(36).slice(2, 8);
      const fhtml = (fields || []).map((f, i) => {
        const id = fid + i, req = f.required !== false;
        const ctl = f.type === "textarea" ? `<textarea class="input" id="${id}" name="${esc(f.name)}" ${req ? "required" : ""} minlength="${f.min || 0}" placeholder="${esc(f.placeholder || "")}">${esc(f.value || "")}</textarea>`
          : f.type === "select" ? `<select class="input" id="${id}" name="${esc(f.name)}">${(f.options || []).map((o) => `<option value="${esc(o[0])}">${esc(o[1])}</option>`).join("")}</select>`
          : `<input class="input" id="${id}" name="${esc(f.name)}" type="${f.type || "text"}" ${req ? "required" : ""} minlength="${f.min || 0}" value="${esc(f.value || "")}" placeholder="${esc(f.placeholder || "")}">`;
        return `<div class="field"><label for="${id}">${esc(f.label)}</label>${ctl}${f.help ? `<div class="help">${esc(f.help)}</div>` : ""}<div class="err">${esc(f.error || "Required")}</div></div>`;
      }).join("");
      const ic = danger ? "triangle-alert" : tone === "warn" ? "triangle-alert" : "info";
      d.innerHTML = `<form method="dialog" novalidate><div class="dh"><div class="di ${danger ? "bad" : tone || ""}">${ICON(ic)}</div><div><h2 id="${fid}t">${esc(title)}</h2>${body ? `<p class="muted small">${esc(body)}</p>` : ""}</div></div>
        <div class="db">${fhtml}</div><div class="df"><button type="button" class="btn" value="cancel">Cancel</button>
        <button type="submit" class="btn ${danger ? "danger" : "primary"}" value="ok">${esc(confirmLabel || "Confirm")}</button></div></form>`;
      d.setAttribute("aria-labelledby", fid + "t");
      document.body.append(d);
      const form = $("form", d);
      if (!fields || !fields.length) $(".db", d).remove();
      const done = (v) => { d.close(); d.remove(); resolve(v); };
      $("button[value=cancel]", d).onclick = () => done(null);
      d.addEventListener("cancel", (e) => { e.preventDefault(); done(null); });
      form.addEventListener("submit", (e) => {
        e.preventDefault();
        let ok = true; const out = {};
        $$(".field", form).forEach((fl) => { const c = $(".input", fl); const bad = !c.checkValidity() || (c.required && !c.value.trim());
          fl.classList.toggle("invalid", bad); if (bad) ok = false; out[c.name] = c.value; });
        if (ok) done(out); else { const first = $(".field.invalid .input", form); first && first.focus(); }
      });
      d.showModal();
      const first = $(".input", d) || $("button[type=submit]", d); first && first.focus();
    });
  }
  const confirmDlg = (o) => dialog(o).then((v) => v !== null);

  /* ---------- API calls with feedback */
  async function api(url, body, method) {
    const r = await fetch(url, { method: method || "POST", headers: { "X-Requested-With": "CreatorOS", "Content-Type": "application/json" },
                                 body: body === undefined ? "{}" : JSON.stringify(body), credentials: "same-origin" });
    let j = {}; try { j = await r.json(); } catch (e) { /* no body */ }
    if (!r.ok) { const err = new Error(j.detail || `${r.status} ${r.statusText}`); err.status = r.status; err.body = j; throw err; }
    return j;
  }
  function explain(err) {
    if (err.status === 403) return ["Not allowed", (err.message || "") + " Nothing was changed."];
    if (err.status === 401) return ["Signed out", "Your session ended. Sign in again; nothing was changed."];
    if (err.status === 409) return ["Changed meanwhile", (err.message || "") + " Reload and try again."];
    if (err.status === 422 || err.status === 400) return ["Could not do that", (err.message || "") + " Nothing was changed."];
    if (!err.status) return ["No connection", "CreatorOS could not be reached. Nothing was sent; it is safe to retry."];
    return ["Something went wrong", (err.message || "") + " Retrying is safe: the server refuses anything already done."];
  }
  /* run an action from a button: optional confirmation or form, busy state, toast, then reload or callback */
  async function run(btn, url, body, opts) {
    opts = opts || {};
    if (opts.confirm) { const ok = await confirmDlg(opts.confirm); if (!ok) return null; }
    let payload = body || {};
    if (opts.form) { const v = await dialog(opts.form); if (v === null) return null; payload = Object.assign({}, payload, v); }
    if (btn) { btn.classList.add("busy"); btn.setAttribute("aria-busy", "true"); }
    try {
      const j = await api(url, payload, opts.method);
      if (opts.go && j[opts.go]) { location = j[opts.go]; return j; }
      if (opts.go && opts.go.includes("/")) {   /* a page to open next; {key} is filled from the reply, then the form */
        toast("ok", opts.done || "Done", "");
        location = opts.go.replace(/\{(\w+)\}/g, (m, k) => encodeURIComponent(j[k] ?? payload[k] ?? "")); return j; }
      toast("ok", opts.done || (j.status === "open" ? "Asked" : "Done"), opts.doneBody || j.say || "", j.say ? 9000 : undefined);
      if (opts.then) opts.then(j); else if (opts.reload !== false) setTimeout(() => location.reload(), j.say ? 2600 : 450);   /* time to read what it says */
      return j;
    } catch (err) { const [t, b] = explain(err); toast("bad", t, b); return null; }
    finally { if (btn) { btn.classList.remove("busy"); btn.removeAttribute("aria-busy"); } }
  }

  /* declarative buttons: <button data-act="/api/..." data-body='{}' data-confirm="..." data-form='[...]'> */
  document.addEventListener("click", (e) => {
    const b = e.target.closest("[data-act]");
    if (!b) return;
    e.preventDefault();
    const o = {};
    if (b.dataset.confirm) o.confirm = JSON.parse(b.dataset.confirm);
    if (b.dataset.form) o.form = JSON.parse(b.dataset.form);
    if (b.dataset.done) o.done = b.dataset.done;
    if (b.dataset.go) o.go = b.dataset.go;
    if (b.dataset.reload === "false") o.reload = false;
    run(b, b.dataset.act, b.dataset.body ? JSON.parse(b.dataset.body) : {}, o);
  });

  /* ---------- menus */
  document.addEventListener("click", (e) => {
    const t = e.target.closest("[data-menu]");
    $$(".menu.open").forEach((m) => { if (!t || m !== t.closest(".menu")) { m.classList.remove("open"); const b = $("[data-menu]", m); b && b.setAttribute("aria-expanded", "false"); } });
    if (t) { const m = t.closest(".menu"); const open = !m.classList.contains("open"); m.classList.toggle("open", open); t.setAttribute("aria-expanded", String(open));
      if (open) { const f = $("[role=menuitem]", m); f && setTimeout(() => f.focus(), 30); } }
  });
  document.addEventListener("keydown", (e) => {
    const m = e.target.closest && e.target.closest(".menu.open");
    if (!m) return;
    const items = $$("[role=menuitem]", m), i = items.indexOf(document.activeElement);
    if (e.key === "ArrowDown") { e.preventDefault(); items[(i + 1) % items.length].focus(); }
    if (e.key === "ArrowUp") { e.preventDefault(); items[(i - 1 + items.length) % items.length].focus(); }
    if (e.key === "Escape") { m.classList.remove("open"); $("[data-menu]", m).focus(); }
  });

  /* ---------- tabs (roving tabindex, arrows) */
  function initTabs(root) {
    $$("[role=tablist]", root).forEach((tl) => {
      const tabs = $$("[role=tab]", tl);
      const key = "tab:" + location.pathname + ":" + (tl.id || "");
      const sel = (t, focus) => { tabs.forEach((x) => { const on = x === t; x.setAttribute("aria-selected", String(on)); x.tabIndex = on ? 0 : -1;
        const p = document.getElementById(x.getAttribute("aria-controls")); if (p) p.hidden = !on; }); if (focus) t.focus(); store.set(key, t.id); };
      tabs.forEach((t) => { t.addEventListener("click", () => sel(t)); t.addEventListener("keydown", (e) => {
        const i = tabs.indexOf(t); if (e.key === "ArrowRight") sel(tabs[(i + 1) % tabs.length], true); if (e.key === "ArrowLeft") sel(tabs[(i - 1 + tabs.length) % tabs.length], true); }); });
      const want = (location.hash && $(`[role=tab][aria-controls="${location.hash.slice(1)}"]`, tl)) || document.getElementById(store.get(key, "")) ;
      sel(want && tabs.includes(want) ? want : tabs[0]);
    });
  }

  /* ---------- sidebar: collapse, groups, mobile */
  function initShell() {
    const app = $(".app"); if (!app) return;
    if (store.get("collapsed", false)) app.classList.add("collapsed");
    $$(".collapse-btn").forEach((b) => b.addEventListener("click", () => { app.classList.toggle("collapsed"); const c = app.classList.contains("collapsed");
      store.set("collapsed", c); b.setAttribute("aria-label", c ? "Expand the sidebar" : "Collapse the sidebar"); b.setAttribute("aria-expanded", String(!c)); }));
    $$(".menu-btn").forEach((b) => b.addEventListener("click", () => { const o = app.classList.toggle("nav-open"); b.setAttribute("aria-expanded", String(o)); }));
    document.addEventListener("click", (e) => { if (app.classList.contains("nav-open") && !e.target.closest(".side") && !e.target.closest(".menu-btn")) app.classList.remove("nav-open"); });
    document.addEventListener("keydown", (e) => { if (e.key === "Escape" && app.classList.contains("nav-open")) { app.classList.remove("nav-open");
      $$(".menu-btn").forEach((b) => { b.setAttribute("aria-expanded", "false"); b.focus(); }); } });
    const closed = store.get("groups-closed", []);
    $$(".nav-group[data-group]").forEach((g) => { const id = g.dataset.group; const h = $(".gh", g);
      if (closed.includes(id) && !$("[aria-current=page]", g)) { g.classList.add("closed"); h.setAttribute("aria-expanded", "false"); }
      h.addEventListener("click", () => { const c = g.classList.toggle("closed"); h.setAttribute("aria-expanded", String(!c));
        const s = new Set(store.get("groups-closed", [])); c ? s.add(id) : s.delete(id); store.set("groups-closed", [...s]); }); });
  }

  /* ---------- command palette: pages + live search over CreatorOS records */
  function initPalette() {
    const pal = $(".palette"); if (!pal) return;
    const input = $("input", pal), list = $("ul", pal);
    const pages = JSON.parse(($("#pages") || { textContent: "[]" }).textContent);
    let items = [], sel = 0, timer = null, seq = 0;
    const draw = (groups) => {
      items = []; let h = "";
      groups.forEach(([name, rows]) => { if (!rows.length) return; h += `<li class="ph-row" role="presentation">${esc(name)}</li>`;
        rows.forEach((r) => { items.push(r); h += `<li role="presentation"><a role="option" aria-selected="false" href="${esc(r.u)}" data-i="${items.length - 1}">${ICON(r.icon || "arrow-right")}<span>${esc(r.t)}</span><span class="k">${esc(r.k || "")}</span></a></li>`; }); });
      if (!items.length) h = `<li class="ph-row" role="presentation">Nothing matches</li>`;
      list.innerHTML = h; sel = 0; mark();
    };
    const mark = () => $$("a", list).forEach((a, i) => { a.classList.toggle("sel", i === sel); a.setAttribute("aria-selected", String(i === sel)); if (i === sel) a.scrollIntoView({ block: "nearest" }); });
    const search = () => {
      const q = input.value.trim().toLowerCase();
      const hit = (x) => q.split(/\s+/).every((w) => (x.t + " " + x.w).toLowerCase().includes(w));
      const p = pages.filter((x) => !q ? x.k !== "Channel" : hit(x)).sort((a, b) => (q ? b.t.toLowerCase().includes(q) - a.t.toLowerCase().includes(q) : 0)).slice(0, 8).map((x) => ({ ...x, icon: "arrow-right" }));
      draw([["Go to", p]]);
      if (q.length < 2) return;
      clearTimeout(timer); const my = ++seq;
      timer = setTimeout(async () => {
        try { const r = await fetch("/api/v1/search?q=" + encodeURIComponent(q), { credentials: "same-origin" }); if (!r.ok || my !== seq) return;
          const j = await r.json(); draw([["Go to", p], ...j.groups.map((g) => [g.name, g.items.map((x) => ({ t: x.title, u: x.url, k: x.meta, icon: g.icon }))])]); }
        catch (e) { /* search is a convenience; pages still work */ }
      }, 160);
    };
    const open = () => { pal.classList.add("on"); input.value = ""; search(); setTimeout(() => input.focus(), 10); };
    const close = () => pal.classList.remove("on");
    $$(".search-trigger").forEach((b) => b.addEventListener("click", open));
    pal.addEventListener("click", (e) => { if (e.target === pal) close(); });
    input.addEventListener("input", search);
    input.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown") { e.preventDefault(); sel = Math.min(sel + 1, items.length - 1); mark(); }
      else if (e.key === "ArrowUp") { e.preventDefault(); sel = Math.max(sel - 1, 0); mark(); }
      else if (e.key === "Enter" && items[sel]) { location = items[sel].u; }
      else if (e.key === "Escape") close();
    });
    document.addEventListener("keydown", (e) => {
      const typing = /INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName) || document.activeElement.isContentEditable;
      if ((e.key === "k" && (e.metaKey || e.ctrlKey)) || (e.key === "/" && !typing)) { e.preventDefault(); pal.classList.contains("on") ? close() : open(); }
    });
  }

  /* ---------- table filter: <input data-filter="#tbl"> */
  function initFilters() {
    $$("[data-filter]").forEach((inp) => {
      const t = $(inp.dataset.filter); if (!t) return;
      const rows = $$("tbody tr", t), empty = document.createElement("tr");
      empty.innerHTML = `<td colspan="99" class="muted">No rows match "<span></span>".</td>`; empty.hidden = true; $("tbody", t).append(empty);
      inp.addEventListener("input", () => { const q = inp.value.trim().toLowerCase(); let n = 0;
        rows.forEach((r) => { const show = !q || r.textContent.toLowerCase().includes(q); r.hidden = !show; n += show; });
        empty.hidden = n > 0 || !q; $("span", empty).textContent = inp.value; });
    });
  }

  /* ---------- list filter: <input data-filter-list="#box li">; a folded part opens while it holds a match */
  function initListFilters() {
    $$("[data-filter-list]").forEach((inp) => {
      const none = document.createElement("p"); none.className = "muted"; none.hidden = true; inp.closest(".toolbar").after(none);
      inp.addEventListener("input", () => { const q = inp.value.trim().toLowerCase(); let n = 0;
        $$(inp.dataset.filterList).forEach((r) => { const show = !q || r.textContent.toLowerCase().includes(q); r.hidden = !show; r.style.display = show ? "" : "none"; n += show;
          const f = r.closest("details.fold"); if (f && q && show) f.open = true; });
        $$("#videos .section, #ideas .section").forEach((s) => { s.style.display = !q || $$("li", s).some((r) => !r.hidden) ? "" : "none"; });
        none.hidden = n > 0 || !q; none.textContent = `Nothing here matches "${inp.value}".`; });
    });
  }

  /* ---------- the channel bar scrolls to the chosen channel on a phone; its clock keeps going */
  function initScope() {
    const cur = $(".scope-tab[aria-current]"), box = $(".scope-tabs");
    if (/\/calendar$/.test(location.pathname)) $$(".scope-tab").forEach((a) => { if (/\/calendar$/.test(a.pathname)) a.search = location.search; });   /* the same week on the next channel */
    if (cur && box) box.scrollLeft = Math.max(0, cur.offsetLeft - box.offsetLeft - 60);
    /* a page left open over midnight says so, instead of quietly showing yesterday as today */
    const day = document.body.dataset.day, zone = document.body.dataset.zone;
    if (day && zone) setInterval(() => { const now = new Date().toLocaleDateString("en-CA", { timeZone: zone });
      if (now !== day && !$(".banner.newday")) { const b = document.createElement("div"); b.className = "banner sample newday"; b.setAttribute("role", "status");
        b.innerHTML = "<span>This page was opened on another day. <a href=''>Load it again</a> to see today.</span>"; $(".main").prepend(b); } }, 60000);
  }

  /* ---------- chart tooltips: any element with data-tip-h (svg marks, timeline segments) */
  function initCharts() {
    let tip = $(".chart-tip");
    if (!tip) { tip = document.createElement("div"); tip.className = "chart-tip"; tip.setAttribute("aria-hidden", "true"); document.body.append(tip); }
    document.addEventListener("mouseover", (e) => { const m = e.target.closest("[data-tip-h]"); if (!m) return; tip.innerHTML = m.dataset.tipH; tip.classList.add("on"); });
    document.addEventListener("mousemove", (e) => { if (!tip.classList.contains("on")) return; const x = Math.min(e.clientX + 14, innerWidth - tip.offsetWidth - 8);
      tip.style.left = x + "px"; tip.style.top = (e.clientY - tip.offsetHeight - 12 < 0 ? e.clientY + 16 : e.clientY - tip.offsetHeight - 12) + "px"; });
    document.addEventListener("mouseout", (e) => { if (e.target.closest("[data-tip-h]")) tip.classList.remove("on"); });
    document.addEventListener("focusin", (e) => { const m = e.target.closest("[data-tip-h]"); if (!m) return; const r = m.getBoundingClientRect(); tip.innerHTML = m.dataset.tipH;
      tip.classList.add("on"); tip.style.left = r.left + "px"; tip.style.top = (r.top - tip.offsetHeight - 8) + "px"; });
    document.addEventListener("focusout", () => tip.classList.remove("on"));
  }

  /* ---------- relative times: <time data-rel datetime="..."> */
  function initTimes() {
    const rtf = new Intl.RelativeTimeFormat(undefined, { numeric: "auto" });
    const upd = () => $$("time[data-rel]").forEach((t) => { const d = new Date(t.getAttribute("datetime")); if (isNaN(d)) return;
      const s = (d - Date.now()) / 1000, a = Math.abs(s);
      const [v, u] = a < 60 ? [s, "second"] : a < 3600 ? [s / 60, "minute"] : a < 86400 ? [s / 3600, "hour"] : a < 2592000 ? [s / 86400, "day"] : [s / 2592000, "month"];
      t.textContent = rtf.format(Math.round(v), u);  });
    upd(); setInterval(upd, 60000);
  }

  /* ---------- drawers: <button data-drawer="#id">, <aside class="drawer" id> */
  document.addEventListener("click", (e) => {
    const o = e.target.closest("[data-drawer]"); const c = e.target.closest("[data-close]");
    if (o) { const d = $(o.dataset.drawer); if (d) { d.classList.add("on"); d.setAttribute("aria-hidden", "false"); const f = $("button, a, input", d); f && f.focus(); } }
    if (c) { const d = c.closest(".drawer"); if (d) { d.classList.remove("on"); d.setAttribute("aria-hidden", "true"); } }
  });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") $$(".drawer.on").forEach((d) => d.classList.remove("on")); });

  /* ---------- notifications: mark read */
  document.addEventListener("click", async (e) => {
    const b = e.target.closest("[data-read-all]"); if (!b) return;
    e.preventDefault();
    try { await api("/api/v1/notifications/read", {}); $$(".notif-count").forEach((n) => n.remove()); toast("ok", "Marked as read"); } catch (err) { const [t, m] = explain(err); toast("bad", t, m); }
  });

  /* copy buttons: <button data-copy="text"> */
  document.addEventListener("click", async (e) => { const b = e.target.closest("[data-copy]"); if (!b) return;
    try { await navigator.clipboard.writeText(b.dataset.copy); toast("ok", "Copied"); } catch (err) { toast("bad", "Could not copy", "Select the text and copy it yourself."); } });

  window.CreatorOS = { api, run, dialog, confirm: confirmDlg, toast, esc, explain, initTabs };
  /* older inline page scripts still call alert(); show it as a toast instead of a blocking box */
  window.alert = (m) => toast(/refused|error|fail|not/i.test(String(m)) ? "bad" : "ok", String(m));

  /* scrollable code blocks must be reachable by keyboard */
  const focusPre = () => $$("pre").forEach((p) => { if (p.scrollWidth > p.clientWidth + 1 || p.scrollHeight > p.clientHeight + 1) { p.tabIndex = 0; p.setAttribute("role", "region"); p.setAttribute("aria-label", "Code"); } });
  document.addEventListener("DOMContentLoaded", () => { setTimeout(focusPre, 0); initShell(); initPalette(); initTabs(document); initFilters(); initListFilters(); initScope(); initCharts(); initTimes(); });
})();
