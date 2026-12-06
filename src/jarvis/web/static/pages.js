// Custom pages (built in SETTINGS > PAGES): one tab per page, its panels filled by the server, which re-reads each
// page in the background at the page's own interval. Nothing here is page-specific: the layout comes with the data.
(() => {
  const J = window.JARVIS;
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const snaps = {}, loading = {};
  let list = [];

  // ---------------------------------------------------------------- formats
  // times: ISO, "2026-11-05 06:01:19" (UTC), a bare date, or epoch seconds / milliseconds
  function when(v) {
    if (v == null || v === "") return null;
    if (typeof v === "number") return v > 1e12 ? v / 1000 : v;
    const x = String(v);
    if (/^\d{10,13}$/.test(x)) return Number(x) > 1e12 ? Number(x) / 1000 : Number(x);
    const iso = x.includes("T") ? x : /^\d{4}-\d\d-\d\d$/.test(x) ? `${x}T12:00:00` : `${x.replace(" ", "T")}Z`;
    const ms = new Date(iso).getTime();
    return Number.isNaN(ms) ? null : ms / 1000;
  }
  function ago(at) {
    const s = Math.max(0, Date.now() / 1000 - at);
    return s < 90 ? "just now" : s < 3600 ? `${Math.round(s / 60)} min ago` : s < 172800 ? `${Math.round(s / 3600)} h ago` : `${Math.round(s / 86400)} days ago`;
  }
  const num = (v) => (typeof v === "number" ? v : Number(v));
  function fmt(v, f) {
    if (v == null || v === "") return `<span class="pg-none">—</span>`;
    const t = when(v);
    switch (f) {
      case "number": return Number.isFinite(num(v)) ? esc(num(v).toLocaleString()) : esc(v);
      case "money": return Number.isFinite(num(v)) ? esc(num(v).toLocaleString([], { style: "currency", currency: "USD" })) : esc(v);
      case "percent": return Number.isFinite(num(v)) ? `${esc(Math.round(num(v) * (num(v) <= 1 ? 1000 : 10) / 10))}%` : esc(v);
      case "bytes": {
        let n = num(v), i = 0;
        if (!Number.isFinite(n)) return esc(v);
        while (n >= 1024 && i < 5) { n /= 1024; i++; }
        return `${n.toFixed(i ? 1 : 0)} ${["B", "KB", "MB", "GB", "TB", "PB"][i]}`;
      }
      case "date": return t ? esc(new Date(t * 1000).toLocaleDateString([], { month: "short", day: "numeric", year: "numeric" })) : esc(v);
      case "datetime": return t ? esc(new Date(t * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" })) : esc(v);
      case "time": return t ? esc(new Date(t * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })) : esc(v);
      case "ago": return t ? `<span title="${esc(new Date(t * 1000).toLocaleString())}">${esc(ago(t))}</span>` : esc(v);
      case "flag": return v === true || v === "true" ? "YES" : v === false || v === "false" ? `<span class="pg-none">no</span>` : esc(v);
      case "chip": {
        const x = String(v).toLowerCase();
        const cls = /(^|[^n])(ok|up|active|done|complete|success|pass|verified|online|open|healthy|green)/.test(x) && !/unverified|inactive/.test(x) ? "ok"
          : /fail|error|down|bad|hold|cancel|offline|red|critical|expired|denied/.test(x) ? "bad" : "run";
        return `<span class="pg-chip ${cls}">${esc(x.replace(/_/g, " ").toUpperCase())}</span>`;
      }
      default: return typeof v === "object" ? esc(JSON.stringify(v)) : esc(v);
    }
  }
  J.pageFormat = fmt;                                   // the builder's preview draws with the same code

  // ---------------------------------------------------------------- panels
  function table(p) {
    const head = `<tr>${p.columns.map((c) => `<th>${esc(c.label)}</th>`).join("")}</tr>`;
    const rows = (list) => list.map((r) => `<tr>${r.c.map((v, i) => `<td>${fmt(v, p.columns[i].format)}</td>`).join("")}</tr>`).join("");
    if (!p.rows.length) return `<div class="pg-empty">Nothing here.</div>`;
    if (!p.group_by_day) return `<table class="pg-table">${head}${rows(p.rows)}</table>`;
    const midnight = new Date(); midnight.setHours(0, 0, 0, 0);
    const today = midnight.getTime() / 1000, groups = new Map();
    for (const r of p.rows) {
      const t = when(r.g);
      const d = t == null ? "UNDATED" : t >= today ? "TODAY" : t >= today - 86400 ? "YESTERDAY"
        : new Date(t * 1000).toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" }).toUpperCase();
      if (!groups.has(d)) groups.set(d, []);
      groups.get(d).push(r);
    }
    return [...groups].map(([d, list]) => `<div class="pg-group">${esc(d)}<span>${list.length}</span></div><table class="pg-table pg-fixed">${head}${rows(list)}</table>`).join("");
  }
  function bars(p) {
    const top = Math.max(1, ...p.items.map((x) => num(x.value) || 0));
    return p.items.length ? p.items.map((x) => `<div class="pg-bar"><span>${esc(x.label ?? "—")}</span>
      <span class="pg-track"><i style="width:${Math.max(2, (100 * (num(x.value) || 0)) / top)}%"></i></span><b>${fmt(x.value, "number")}</b></div>`).join("")
      : `<div class="pg-empty">Nothing here.</div>`;
  }
  function kv(p) {
    return `<table class="pg-table pg-kv">${p.items.map((x) => `<tr><td>${esc(x.label)}</td><td>${fmt(x.value, x.format)}</td></tr>`).join("")}</table>`;
  }
  function body(p) {
    if (!p) return "";
    if (p.type === "table") return table(p) + (p.total > p.rows.length ? `<div class="pg-more">${p.rows.length} of ${p.total}</div>` : "");
    if (p.type === "bars") return bars(p);
    if (p.type === "kv") return kv(p);
    return "";
  }
  function panelHtml(x, p, err) {
    const tag = p && p.type === "table" ? (p.total ?? "") : p && p.type === "bars" ? (p.total ?? "") : "";
    return `<div class="panel pg-panel pg-${x.width === "half" || x.width === "quarter" ? x.width : "full"}"><h2>${esc((x.title || "").toUpperCase())}${tag !== "" ? `<span class="tag">${esc(tag)}</span>` : ""}</h2>
      ${err ? `<div class="pg-err">Couldn't read this: ${esc(err)}</div>` : ""}${x.note ? `<div class="pg-note">${esc(x.note)}</div>` : ""}${body(p)}</div>`;
  }
  function tileHtml(x, p, err) {
    return `<div class="pg-tile${err ? " bad" : ""}" title="${esc(err || "")}"><span>${esc((x.title || "").toUpperCase())}</span>
      <b>${err ? "—" : fmt(p ? p.value : null, (p && p.format) || "number")}</b>${x.note ? `<em>${esc(x.note)}</em>` : ""}</div>`;
  }
  J.pagePanel = (x, p, err) => (x.place === "tiles" || x.type === "tile" ? tileHtml(x, p, err) : panelHtml(x, p, err));

  function render(id) {
    const s = snaps[id], view = document.getElementById(`view-pg-${id}`);
    if (!s || !view) return;
    const tiles = s.layout.filter((x) => x.place === "tiles" || x.type === "tile");
    const main = s.layout.filter((x) => !(x.place === "tiles" || x.type === "tile"));
    view.querySelector(".pg-tiles").innerHTML = tiles.map((x) => tileHtml(x, s.panels[x.id], s.errors[x.id])).join("");
    const rows = new Map();                                // each row its own line of four quarters, in row order
    for (const x of main) { const r = x.row || 1; if (!rows.has(r)) rows.set(r, []); rows.get(r).push(x); }
    view.querySelector(".pg-grid").innerHTML = [...rows.keys()].sort((a, b) => a - b)
      .map((r) => `<div class="pg-row">${rows.get(r).map((x) => panelHtml(x, s.panels[x.id], s.errors[x.id])).join("")}</div>`).join("")
      || (tiles.length ? "" : `<div class="home-wait">This page has no panels yet: SETTINGS › PAGES.</div>`);
    const st = view.querySelector(".home-stamp");
    st.textContent = `READ ${new Date(s.at * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}`;
    st.title = `Read ${ago(s.at)}; it re-reads every ${s.refresh_min} minutes`;
  }

  async function load(id, fresh, recheck) {
    if (loading[id]) return;
    loading[id] = true;
    const view = document.getElementById(`view-pg-${id}`);
    if (view && (fresh || !snaps[id])) view.querySelector(".home-stamp").textContent = "READING…";
    try {
      snaps[id] = await J.api(`/api/pages/data?id=${encodeURIComponent(id)}${fresh ? "&fresh=1" : ""}${recheck ? "&recheck=1" : ""}`);
      render(id);
    } catch (e) {
      if (view && !snaps[id]) view.querySelector(".home-stamp").textContent = "COULDN'T READ IT";
    } finally { loading[id] = false; }
  }

  // ---------------------------------------------------------------- tabs
  async function sync() {
    try { list = (await J.api("/api/pages")).pages || []; } catch (_) { return; }
    const want = new Set(list.filter((p) => !p.builtin).map((p) => `pg-${p.id}`));
    document.querySelectorAll(".tab.pg-tab").forEach((t) => {
      if (!want.has(t.dataset.view)) { document.getElementById(`view-${t.dataset.view}`)?.remove(); t.remove(); }
    });
    const before = document.querySelector('.tab[data-view="settings"]');
    for (const p of list) {
      if (p.builtin) {                                   // HOME: its own screen; PAGES sets its name, place, shown
        const tab = document.querySelector(`.tab[data-view="${p.id}"]`);
        if (!tab) continue;
        before.before(tab);
        tab.textContent = p.title;
        tab.hidden = !p.enabled;
        if (tab.hidden && tab.classList.contains("active")) document.querySelector('.tab[data-view="core"]')?.click();
        continue;
      }
      let tab = document.querySelector(`.tab[data-view="pg-${p.id}"]`);
      if (!tab) {
        tab = document.createElement("button");
        tab.className = "tab pg-tab";
        tab.dataset.view = `pg-${p.id}`;
        tab.setAttribute("role", "tab");
        before.before(tab);
        J.bindTab(tab);
        document.querySelector("main").insertAdjacentHTML("beforeend", `<section class="view pg-view" id="view-pg-${esc(p.id)}">
          <div class="home-top"><div class="pg-tiles"></div><div class="home-top-right"><span class="home-stamp"></span>
          <button class="btn" data-pg-refresh title="Read it again now">REFRESH</button></div></div>
          <div class="pg-grid"><div class="home-wait">Reading…</div></div></section>`);
        document.getElementById(`view-pg-${p.id}`).querySelector("[data-pg-refresh]").onclick = () => load(p.id, true, true);   // also looks for new tools
      }
      tab.textContent = p.title;
      tab.title = `${p.title}: a page from SETTINGS › PAGES (re-read every ${p.refresh_min} min)`;
      delete snaps[p.id];
      load(p.id, false);
    }
    J.restoreView();
  }

  window.addEventListener("jarvis:pages", sync);
  window.addEventListener("jarvis:view", (e) => {
    const id = String(e.detail || "").startsWith("pg-") ? e.detail.slice(3) : null;
    if (id) { render(id); load(id, false); }
  });
  setInterval(() => {                                    // the server keeps each page warm; pick up its new copy
    for (const p of list.filter((x) => !x.builtin)) {
      const s = snaps[p.id];
      if (!s || Date.now() / 1000 - s.at > p.refresh_min * 60) load(p.id, false);
    }
  }, 60 * 1000);
  setTimeout(sync, 1500);
})();
