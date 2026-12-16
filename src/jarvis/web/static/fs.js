/* Jarvis HUD — filesystem view: zoomable sunburst (Filelight/DaisyDisk style)
   and squarified treemap (WinDirStat style). Read-only: names and sizes. */
(() => {
  "use strict";
  const J = window.JARVIS;
  const $ = (id) => document.getElementById(id);
  const esc = (s) => J.esc(s), fmt = (n) => J.fmtBytes(n);

  let chartType = "orbs";
  let graph = null;          // FsOrbGraph instance (3D orbs view)
  const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  let data = null;          // last scan result
  let focus = null;         // d3 node currently zoomed
  let scanning = null;      // {job, path, t0}
  let rootsLoaded = false;
  const tip = $("fs-tip");
  const MAP_DEPTH = 10;      // levels kept in a map: enough for 8 orb levels below a folder you've flown into

  // orb levels slider: how many rings of orbs show around the centre (remembered)
  let levels = 3;
  try { levels = Math.max(1, Math.min(8, parseInt(localStorage.getItem("jarvis.fs.levels"), 10) || 3)); } catch (_) {}
  $("fs-levels").value = levels;
  $("fs-levels-val").textContent = levels;
  $("fs-levels").addEventListener("input", (e) => {
    levels = +e.target.value;
    $("fs-levels-val").textContent = levels;
    try { localStorage.setItem("jarvis.fs.levels", String(levels)); } catch (_) {}
    if (graph) graph.setLevels(levels);
    volMode();
  });

  // ------------------------------------------------------------------ the file the search box mapped (MAP FOLDER)
  // It's drawn in MARK (a colour no folder gets) in every map, with the way to it from the mapped folder.
  const MARK = "#ff2bd6";
  let mark = null;                  // {key, folder, name, path}
  const pkey = (p) => String(p || "").toLowerCase().replace(/[\\/]+$/, "");
  /** 2: the file itself · 1: the "N smaller items" group it's in · 3: a folder on the way to it · 0: none */
  function markOf(d) {
    if (!mark || !d || !d.data) return 0;
    const k = pkey(d.data.path);
    if (d.data.other) {
      if (k !== mark.folder || !/smaller items$/.test(d.data.name)) return 0;
      const sibs = (d.parent && d.parent.children) || [];
      return sibs.some((c) => !c.data.other && pkey(c.data.path) === mark.key) ? 0 : 1;
    }
    if (k === mark.key) return 2;
    return k && (mark.key.startsWith(k + "\\") || mark.key.startsWith(k + "/")) ? 3 : 0;
  }
  function setMark(item) {
    mark = item ? { key: pkey(item.path), folder: pkey(folderOf(item.path)), name: item.name, path: item.path } : null;
    $("fs-mark").hidden = !mark;
    if (mark) { $("fs-mark-name").textContent = `◆ ${mark.name}`; $("fs-mark-name").title = `${mark.path} — click to preview`; }
  }

  // ------------------------------------------------------------------ volumes
  async function loadRoots() {
    try {
      const roots = await J.api("/api/fs/roots");
      rootPaths = roots.filter((r) => !r.shortcut).map((r) => r.path);
      $("roots").innerHTML = `<button class="root${data && data.root.path === "PC" ? " on" : ""}" data-path="PC" title="Every mapped drive and folder">
          <span>THIS PC</span><small>all drives · instant</small></button>` + roots.map((r) => {
        const pct = r.total ? (100 * r.used) / r.total : 0;
        return `<button class="root" data-path="${esc(r.path)}" title="${esc(r.path)}">
          <span>${esc(r.label)}${r.remote ? ' <span class="chip local" title="Network share: large scans are slow">NETWORK</span>' : ""}</span>
          <small>${r.total ? `${fmt(r.free)} free / ${fmt(r.total)}` : esc(r.path)}</small>
          ${r.total ? `<span class="bar"><i class="${pct > 85 ? "hot" : ""}" style="width:${pct}%"></i></span>` : ""}
        </button>`;
      }).join("");
      // collapsed VOLUMES: one small chip per volume (dot = amber when nearly full), still clickable
      $("roots-mini").innerHTML = `<div class="vol-chips"><button class="vchip" data-path="PC" title="Every mapped drive and folder">THIS PC</button>` +
        roots.map((r) => {
          const pct = r.total ? (100 * r.used) / r.total : 0;
          return `<button class="vchip" data-path="${esc(r.path)}" title="${esc(r.path)}${r.total ? ` · ${fmt(r.free)} free of ${fmt(r.total)}` : ""}">` +
            `${r.total ? `<i class="${pct > 85 ? "hot" : ""}"></i>` : ""}${esc(r.label)}${r.total ? `<small>${Math.round(pct)}%</small>` : ""}</button>`;
        }).join("") + `</div><div class="vol-mode" id="vol-mode"></div>`;
      document.querySelectorAll(".root, .vchip").forEach((b) => b.addEventListener("click", () => startScan(b.dataset.path)));
      const cur = data ? data.root.path : null;
      document.querySelectorAll(".vchip").forEach((b) => b.classList.toggle("on", b.dataset.path === cur));
      volMode();
      rootsLoaded = true;
    } catch (e) { $("roots").innerHTML = `<div class="empty">Couldn't list volumes.</div>`; }
  }
  function volMode() {
    const el = $("vol-mode");
    if (el) el.textContent = `${chartType.toUpperCase()} VIEW${chartType === "orbs" ? ` · ${levels} LEVEL${levels === 1 ? "" : "S"}` : ""}`
      + `${data ? " · " + (data.root.path === "PC" ? "THIS PC" : data.root.path) : ""}`;
    $("levels-row").classList.toggle("off", chartType !== "orbs");
    $("fs-levels").disabled = chartType !== "orbs";
  }
  const fsActive = () => $("view-fs").classList.contains("active");
  window.addEventListener("jarvis:view", (e) => { if (e.detail === "fs") { if (!rootsLoaded) loadRoots(); if (data) render(); else startScan("PC"); } });
  $("pathbox").addEventListener("submit", (e) => { e.preventDefault(); const p = $("path-input").value.trim(); if (p) startScan(p); });
  document.querySelectorAll("#fs-mode button").forEach((b) => b.addEventListener("click", () => {
    if (b.dataset.chart === "rescan") { if (data) startScan(data.root.path, data.root.path !== "PC"); return; }
    chartType = b.dataset.chart;
    document.querySelectorAll("#fs-mode button").forEach((x) => x.classList.toggle("on", x === b));
    volMode();
    if (data) render();
  }));

  // ------------------------------------------------------------------ scanning
  function status(html) { $("fs-status").innerHTML = html; $("fs-status").style.display = html ? "grid" : "none"; }
  let req = 0;               // newest request wins
  let pendingRetry = null;
  function show(result) {
    data = result; focus = null; status("");
    volMode();
    if (fsActive()) render();
  }
  async function startScan(path, refresh = false) {
    const my = ++req;
    clearTimeout(pendingRetry);
    $("path-input").value = path === "PC" ? "" : path;
    document.querySelectorAll(".root, .vchip").forEach((b) => b.classList.toggle("on", b.dataset.path === path));
    d3.select("#fs-chart svg").remove();
    if (graph) graph.cv.style.display = "none";
    const deep = $("deep-toggle").checked;
    try {
      const r = await fetch("/api/fs/scan", {
        method: "POST", headers: { "X-Jarvis-Token": J.token, "Content-Type": "application/json" },
        body: JSON.stringify({ path, deep, refresh, depth: MAP_DEPTH }),
      });
      const body = await r.json();
      if (my !== req) return;
      if (body.result) { scanning = null; show(body.result); return; }     // instant, from the file index
      if (body.pending) {
        status(`<div><div class="spinner"></div><div class="big">MEASURING</div>${esc(J.name || "Jarvis")} is adding up the file index — a few seconds after a start…</div>`);
        pendingRetry = setTimeout(() => { if (my === req) startScan(path); }, 1500);
        return;
      }
      if (!r.ok) { status(`<div><div class="big">ACCESS DENIED</div>${esc(body.error || r.status)}</div>`); return; }
      const { job } = body;
      scanning = { job, path, t0: Date.now() };
      pollScan();
    } catch (e) { status(`<div><div class="big">ERROR</div>${esc(e.message)}</div>`); }
  }
  async function pollScan() {
    if (!scanning) return;
    const s = scanning;
    const r = await J.api(`/api/fs/scan/${s.job}`).catch(() => null);
    if (!r || scanning !== s) return;
    if (r.status === "running") {
      const secs = ((Date.now() - s.t0) / 1000).toFixed(0);
      status(`<div><div class="spinner"></div><div class="big">MAPPING</div>${esc(s.path)}<br><span style="font-family:var(--mono)">${secs}s</span></div>`);
      setTimeout(pollScan, 700);
      return;
    }
    scanning = null;
    if (r.status === "error") { status(`<div><div class="big">ERROR</div>${esc(r.error)}</div>`); return; }
    show(r.result);
  }
  window.addEventListener("jarvis:fs_scan", () => { if (scanning) pollScan(); });

  // ------------------------------------------------------------------ going up past the loaded map
  let rootPaths = [];          // the allowed folders/drives (from /api/fs/roots)
  const normP = (p) => (p || "").toLowerCase().replace(/[\\/]+$/, "");
  // the folder above a map's top, or "PC" (the overview) once we're at an allowed root / drive
  function pathAbove(path) {
    if (!path || path === "PC") return null;
    const p = normP(path);
    if (rootPaths.some((r) => normP(r) === p) || /^[a-z]:$/.test(p) || p === "") return "PC";
    const sep = path.includes("\\") ? "\\" : "/";          // Windows or Mac paths
    const i = path.replace(/[\\/]+$/, "").lastIndexOf(sep);
    if (i < 0) return "PC";
    let up = path.slice(0, i);
    if (/^[A-Za-z]:$/.test(up)) up += "\\";
    if (up === "") up = "/";                                 // a Mac's whole disk
    const inside = rootPaths.some((r) => normP(up) === normP(r) || normP(up).startsWith(normP(r) + sep)
      || (normP(r) === "" && up.startsWith("/")));
    return inside ? up : "PC";
  }
  function goUp() {
    const top = data && data.root;
    if (!top) return;
    const target = focus && focus.parent ? null : pathAbove(top.path);
    if (focus && focus.parent) zoomTo(focus.parent); else if (target) startScan(target);
  }

  // ------------------------------------------------------------------ file preview
  const isFile = (x) => x && x.file && !x.other;
  // double-click / OPEN: the file in its usual program on this PC (a linked PC's file is copied over first;
  // programs and scripts are only shown in File Explorer, never run)
  async function openFile(x) {
    if (!x || !x.path || x.dir || x.other) return;
    const L = J.linkState, linked = !!(L && L.linked && L.fs === "link");
    const btn = () => document.getElementById("pv-open");
    const label = linked ? "OPEN HERE" : "OPEN";
    const set = (t, title, busy) => { const b = btn(); if (b) { b.textContent = t; b.disabled = !!busy; if (title) b.title = title; } };
    set(linked ? "COPYING…" : "OPENING…", "", true);
    let r;
    try { r = await J.api(linked ? "/api/link/open" : "/api/fs/open", { path: x.path }); }
    catch (e) { r = { ok: false, message: e.message }; }
    set(r.ok ? (r.shown ? "SHOWN IN EXPLORER" : linked ? "OPENED HERE" : "OPENED") : "COULDN'T", r.message);
    if (!r.ok && J.toast) J.toast("FILESYSTEM", r.message || "Couldn't open it.");
    setTimeout(() => set(label, "", false), 4000);
  }
  J.fsOpen = openFile;
  let pvReq = 0;
  function closePreview() {
    pvReq++;
    const pv = $("fs-preview");
    pv.hidden = true;
    pvPath = null;
    $("pv-body").innerHTML = "";               // stops a playing clip
  }
  let pvPath = null;
  async function preview(x) {
    if (x.path === pvPath && !$("fs-preview").hidden) return;     // already showing it (e.g. a double-click's 2nd click)
    pvPath = x.path;
    const my = ++pvReq, pv = $("fs-preview"), body = $("pv-body");
    pv.hidden = false;
    $("pv-name").textContent = x.name;
    $("pv-meta").textContent = fmt(x.size || 0);
    body.innerHTML = `<div class="pv-wait"><div class="spinner"></div>LOADING PREVIEW</div>`;
    const q = `path=${encodeURIComponent(x.path)}&token=${encodeURIComponent(J.token)}`;
    let info;
    try {
      const r = await fetch(`/api/fs/preview?${q}`, { headers: { "X-Jarvis-Token": J.token } });
      if (!r.ok) throw new Error(await r.text());
      info = await r.json();
    } catch (e) { if (my === pvReq) body.innerHTML = `<div class="pv-wait">${esc(e.message)}</div>`; return; }
    if (my !== pvReq) return;
    const when = new Date(info.mtime * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
    $("pv-meta").textContent = `${fmt(info.size)} · modified ${when}`;
    const L = J.linkState;
    if (info.kind !== "dir") {             // open it in its usual program (a linked PC's file: copied to this one)
      const linked = !!(L && L.linked && L.fs === "link");
      const b = document.createElement("button");
      Object.assign(b, { className: "btn pv-open", id: "pv-open", type: "button", textContent: linked ? "OPEN HERE" : "OPEN",
        title: linked ? `Copy it from ${L.name} and open it on this PC` : "Open it in its usual program (or double-click the file)" });
      b.onclick = () => openFile({ ...x, file: true });
      $("pv-meta").appendChild(b);
    }
    const fail = (what) => { if (my === pvReq) body.innerHTML = `<div class="pv-wait">Couldn't load the ${what}.</div>`; };
    if (info.kind === "image") {
      const img = new Image();
      img.alt = info.name; img.className = "pv-img";
      img.onload = () => { if (my === pvReq) { body.innerHTML = ""; body.appendChild(img); } };
      img.onerror = () => { if (my === pvReq) body.innerHTML = `<div class="pv-wait">Couldn't display this image — the file may be damaged or not really a ${esc((info.name.split(".").pop() || "").toUpperCase())}.</div>`; };
      img.src = `/api/fs/image?${q}`;
    } else if (info.kind === "video") {
      body.innerHTML = `<div class="pv-wait"><div class="spinner"></div>CUTTING A ${5}-SECOND CLIP</div>`;
      const v = document.createElement("video");
      Object.assign(v, { muted: true, autoplay: true, loop: true, controls: true, playsInline: true });
      v.className = "pv-video";
      v.oncanplay = () => { if (my === pvReq && !v.isConnected) { body.innerHTML = ""; body.appendChild(v); v.play().catch(() => {}); } };
      v.onerror = () => fail("video clip");
      v.src = `/api/fs/clip?${q}`;
    } else if (info.kind === "pdf") {
      const f = document.createElement("iframe");
      f.className = "pv-doc"; f.title = info.name;
      f.src = `/api/fs/pdf?${q}#view=FitH`;            // the browser's own PDF viewer
      body.innerHTML = ""; body.appendChild(f);
    } else if (info.kind === "docx" || info.kind === "sheet") {
      body.innerHTML = `<div class="pv-wait"><div class="spinner"></div>READING THE ${info.kind === "docx" ? "DOCUMENT" : "SPREADSHEET"}</div>`;
      let d;
      try {
        const r = await fetch(`/api/fs/${info.kind === "docx" ? "doc" : "sheet"}?${q}`, { headers: { "X-Jarvis-Token": J.token } });
        if (!r.ok) throw new Error(await r.text());
        d = await r.json();
      } catch (e) { if (my === pvReq) body.innerHTML = `<div class="pv-wait">${esc(e.message)}</div>`; return; }
      if (my !== pvReq) return;
      body.innerHTML = "";
      body.appendChild(info.kind === "docx" ? docFrame(d.html, info.name) : sheetView(d));
    } else if (info.kind === "text") {
      const pre = document.createElement("pre");
      pre.className = "pv-text";
      pre.textContent = info.text + (info.truncated ? "\n\n… (preview shows the start of the file)" : "");
      body.innerHTML = ""; body.appendChild(pre);
    } else {
      body.innerHTML = `<div class="pv-wait">${esc(info.reason || "No preview for this file.")}</div>`;
    }
  }
  $("pv-close").addEventListener("click", closePreview);
  $("pv-name").addEventListener("dblclick", () => { const b = document.getElementById("pv-open"); if (b && !b.disabled) b.click(); });

  // a Word document, converted to HTML on the PC, shown as a page in a sandboxed frame (no scripts, no network)
  function docFrame(html, name) {
    const f = document.createElement("iframe");
    f.className = "pv-doc"; f.title = name;
    f.setAttribute("sandbox", "");
    f.setAttribute("translate", "no");
    f.srcdoc = `<!doctype html><html><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline'">
<style>
html { background: #3a3f44; }
body { box-sizing: border-box; max-width: 860px; min-height: calc(100vh - 40px); margin: 20px auto; padding: 48px 60px;
  background: #fff; color: #1b1b1b; font: 15px/1.55 Calibri, "Segoe UI", Arial, sans-serif; box-shadow: 0 2px 14px rgba(0,0,0,.5); }
h1, h2, h3, h4 { font-family: "Segoe UI", Calibri, Arial, sans-serif; color: #1f3864; line-height: 1.25; }
table { border-collapse: collapse; margin: 10px 0; max-width: 100%; }
td, th { border: 1px solid #bbb; padding: 4px 8px; vertical-align: top; }
td p, th p { margin: 0; }
img { max-width: 100%; height: auto; }
a { color: #1155cc; pointer-events: none; }
</style></head><body>${html || "<p><i>(This document is empty.)</i></p>"}</body></html>`;
    return f;
  }

  // a workbook's sheets as tabs, each the first rows and columns of saved values
  function sheetView(d) {
    const wrap = document.createElement("div");
    wrap.className = "pv-sheet";
    const sheets = d.sheets || [];
    if (!sheets.length) { wrap.innerHTML = `<div class="pv-wait">This workbook has no sheets.</div>`; return wrap; }
    const tabs = document.createElement("div"), grid = document.createElement("div"), note = document.createElement("div");
    tabs.className = "pv-tabs"; grid.className = "pv-grid"; note.className = "pv-note";
    grid.setAttribute("translate", "no");
    const colName = (n) => { let s = ""; for (n += 1; n > 0; n = Math.floor((n - 1) / 26)) s = String.fromCharCode(65 + ((n - 1) % 26)) + s; return s; };
    const numeric = /^-?[\d.,]+(e[+-]?\d+)?%?$/i;
    function show(i) {
      tabs.querySelectorAll("button").forEach((b, j) => b.classList.toggle("on", j === i));
      const sh = sheets[i], rows = sh.rows || [];
      if (!rows.length) { grid.innerHTML = `<div class="fl-empty">EMPTY SHEET</div>`; note.textContent = ""; return; }
      const width = rows[0].length;
      let h = "<table><thead><tr><th class=\"rn\"></th>";
      for (let c = 0; c < width; c++) h += `<th>${colName(c)}</th>`;
      h += "</tr></thead><tbody>";
      rows.forEach((r, n) => {
        h += `<tr><th class="rn">${n + 1}</th>` + r.map((v) => `<td${numeric.test(v) ? ' class="n"' : ""} title="${esc(v)}">${esc(v)}</td>`).join("") + "</tr>";
      });
      grid.innerHTML = h + "</tbody></table>";
      grid.scrollTop = 0; grid.scrollLeft = 0;
      const more = [];
      if (sh.more_rows) more.push(`the first ${rows.length} of ${sh.total_rows} rows`);
      if (sh.more_cols) more.push(`the first ${width} columns`);
      note.textContent = more.length ? `Showing ${more.join(" and ")}. Double-click the file to open all of it.` : "";
    }
    sheets.forEach((sh, i) => {
      const b = document.createElement("button");
      b.type = "button"; b.className = "btn"; b.textContent = sh.name; b.setAttribute("translate", "no");
      b.onclick = () => show(i);
      tabs.appendChild(b);
    });
    if (sheets.length < 2) tabs.hidden = true;
    wrap.append(tabs, grid, note);
    show(0);
    if (d.more_sheets) note.textContent = (note.textContent + ` Only the first ${sheets.length} sheets are shown.`).trim();
    return wrap;
  }

  // ------------------------------------------------------------------ folder list ("N smaller items")
  // The map draws a folder's biggest items and groups the rest; this lists them by name, size and date.
  let fl = { items: [], shown: new Set(), all: false, sort: "size", desc: true, req: 0 };
  function closeList() { fl.req++; $("fs-list").hidden = true; }
  async function openList(d) {
    const x = d.data || d, my = ++fl.req;
    // the items the map already draws beside the group: listed only with SHOW ALL
    fl.shown = new Set(((d.parent && d.parent.children) || []).filter((c) => !c.data.other).map((c) => c.data.name));
    fl.all = false;
    $("fs-list").hidden = false;
    $("fl-name").textContent = x.name;
    $("fl-meta").textContent = x.path;
    $("fl-filter").value = "";
    $("fl-body").innerHTML = `<div class="fl-empty"><div class="spinner"></div>READING THE FOLDER</div>`;
    try {
      const r = await fetch(`/api/fs/list?path=${encodeURIComponent(x.path)}`, { headers: { "X-Jarvis-Token": J.token } });
      if (!r.ok) throw new Error(await r.text());
      const out = await r.json();
      if (my !== fl.req) return;
      fl.items = out.items || [];
      fl.more = out.more || 0;
      fl.folder = out;
    } catch (e) { if (my === fl.req) $("fl-body").innerHTML = `<div class="fl-empty">${esc(e.message)}</div>`; return; }
    renderList();
  }
  function renderList() {
    const q = $("fl-filter").value.trim().toLowerCase();
    const hidden = fl.items.filter((i) => !fl.shown.has(i.name));
    let rows = (fl.all ? fl.items : hidden).filter((i) => !q || i.name.toLowerCase().includes(q));
    const key = { name: (i) => i.name.toLowerCase(), size: (i) => (i.size == null ? -1 : i.size), mtime: (i) => i.mtime }[fl.sort];
    rows = rows.slice().sort((a, b) => { const p = key(a), r = key(b); return (p < r ? -1 : p > r ? 1 : 0) * (fl.desc ? -1 : 1); });
    const total = rows.reduce((s, i) => s + (i.size || 0), 0);
    const files = rows.filter((i) => !i.dir).length, dirs = rows.length - files;
    $("fl-name").textContent = fl.all ? `Everything in ${fl.folder.name}` : `${hidden.length.toLocaleString()} smaller items in ${fl.folder.name}`;
    $("fl-meta").textContent = `${fmt(total)} · ${files.toLocaleString()} files${dirs ? ` · ${dirs.toLocaleString()} folders` : ""}`
      + (q ? ` matching "${q}"` : "") + (fl.more ? ` · ${fl.more.toLocaleString()} more not listed` : "") + ` · ${fl.folder.path}`;
    $("fl-all").textContent = fl.all ? "ONLY THE SMALLER ITEMS" : `SHOW ALL ${fl.items.length.toLocaleString()}`;
    $("fl-all").hidden = !fl.shown.size;
    if (!rows.length) { $("fl-body").innerHTML = `<div class="fl-empty">${q ? "NOTHING MATCHES" : "NOTHING HERE"}</div>`; return; }
    const max = Math.max(1, ...rows.map((i) => i.size || 0));
    const head = (k, label, num) => `<th data-k="${k}" class="${num ? "num " : ""}${fl.sort === k ? "on" : ""}">${label}${fl.sort === k ? (fl.desc ? " ▾" : " ▴") : ""}</th>`;
    const when = (t) => new Date(t * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
    $("fl-body").innerHTML = `<table class="fl-table"><thead><tr>${head("name", "NAME")}${head("size", "SIZE", true)}${head("mtime", "MODIFIED", true)}</tr></thead><tbody>` +
      rows.slice(0, 1500).map((i, n) => `<tr data-n="${n}" class="${fl.shown.has(i.name) ? "shown" : ""}${mark && pkey(i.path) === mark.key ? " marked" : ""}" title="${esc(i.path)}">
        <td class="nm">${i.dir ? "▸" : "▫"} ${esc(i.name)}<span class="fl-bar" style="width:${(100 * (i.size || 0) / max).toFixed(1)}%"></span></td>
        <td class="num">${i.size == null ? "folder" : fmt(i.size)}</td><td class="num">${when(i.mtime)}</td></tr>`).join("") +
      `</tbody></table>` + (rows.length > 1500 ? `<div class="fl-empty">THE FIRST 1,500 OF ${rows.length.toLocaleString()} — FILTER TO FIND THE REST</div>` : "");
    const marked = $("fl-body").querySelector("tr.marked");
    if (marked) marked.scrollIntoView({ block: "center" });
    $("fl-body").querySelectorAll("th").forEach((th) => th.addEventListener("click", () => {
      const k = th.dataset.k;
      if (fl.sort === k) fl.desc = !fl.desc; else { fl.sort = k; fl.desc = k !== "name"; }
      renderList();
    }));
    $("fl-body").querySelectorAll("tbody tr").forEach((tr) => {
      tr.addEventListener("click", () => {
        const i = rows[+tr.dataset.n];
        if (i.dir) { closeList(); startScan(i.path); }              // a folder: map it
        else preview({ name: i.name, path: i.path, size: i.size, file: true });
      });
      tr.addEventListener("dblclick", () => { const i = rows[+tr.dataset.n]; if (!i.dir) openFile({ ...i, file: true }); });
    });
  }
  $("fl-filter").addEventListener("input", renderList);
  $("fl-all").addEventListener("click", () => { fl.all = !fl.all; renderList(); });
  $("fl-close").addEventListener("click", closeList);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && $("fs-preview").hidden && !$("fs-list").hidden) { e.stopImmediatePropagation(); closeList(); }
  }, true);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !$("fs-preview").hidden) { e.stopImmediatePropagation(); closePreview(); }
  }, true);
  J.fsPreview = preview;

  // ------------------------------------------------------------------ find a file by name (the whole file index)
  const fd = { req: 0, timer: 0, items: [] };
  function closeFind() { fd.req++; clearTimeout(fd.timer); $("fs-find").hidden = true; }
  function folderOf(p) {
    const i = Math.max(p.lastIndexOf("\\"), p.lastIndexOf("/"));
    let f = i > 0 ? p.slice(0, i) : p.slice(0, 1);
    if (/^[A-Za-z]:$/.test(f)) f += "\\";
    return f;
  }
  async function runFind() {
    clearTimeout(fd.timer);
    const q = $("fs-find-q").value.trim();
    if (q.length < 2) { closeFind(); return; }
    const my = ++fd.req, body = $("ff-body");
    $("fs-find").hidden = false;
    $("ff-name").textContent = `Finding "${q}"`;
    if (!fd.items.length) body.innerHTML = `<div class="fl-empty"><div class="spinner"></div>SEARCHING THE FILE INDEX</div>`;
    let out;
    try {
      const r = await fetch(`/api/fs/find?q=${encodeURIComponent(q)}`, { headers: { "X-Jarvis-Token": J.token } });
      if (!r.ok) throw new Error(await r.text());
      out = await r.json();
    } catch (e) { if (my === fd.req) { fd.items = []; body.innerHTML = `<div class="fl-empty">${esc(e.message)}</div>`; } return; }
    if (my !== fd.req) return;
    fd.items = out.items || [];
    const close = fd.items.filter((i) => i.close).length, exact = fd.items.length - close;
    $("ff-name").textContent = fd.items.length ? `Files and folders named like "${q}"` : `Nothing named like "${q}"`;
    $("ff-meta").textContent = out.building ? "The file index is still being built; try again shortly."
      : (out.found ? `${out.capped ? "Over " : ""}${out.found.toLocaleString()} found` : "No exact name matches")
        + (exact < (out.found || 0) ? ` · the best ${exact} shown` : "")
        + (close ? ` · ${close} close spelling${close === 1 ? "" : "s"}` : "") + " · names only, from the file index";
    if (!fd.items.length) {
      body.innerHTML = `<div class="fl-empty">${out.building ? "THE FILE INDEX IS STILL BEING BUILT" : "NOTHING MATCHES — TRY FEWER OR SHORTER WORDS"}</div>`;
      return;
    }
    const when = (t) => (t ? new Date(t * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : "");
    let sep = false;
    body.innerHTML = `<table class="fl-table ff-table"><thead><tr><th>NAME</th><th class="num">SIZE</th><th class="num">MODIFIED</th><th></th></tr></thead><tbody>` +
      fd.items.map((i, n) => {
        const head = i.close && !sep ? ((sep = true), `<tr class="ff-sep"><td colspan="4">CLOSE SPELLINGS</td></tr>`) : "";
        return head + `<tr data-n="${n}" title="${esc(i.path)}">
          <td class="nm">${i.dir ? "▸" : "▫"} ${esc(i.name)}<span class="ff-dir">${esc(folderOf(i.path))}</span></td>
          <td class="num">${i.dir ? "folder" : fmt(i.size || 0)}</td><td class="num">${when(i.mtime)}</td>
          <td class="num"><button type="button" class="btn ff-map" data-map="${n}" title="Map the folder it's in">MAP FOLDER</button></td></tr>`;
      }).join("") + `</tbody></table>`;
    body.querySelectorAll("tbody tr[data-n]").forEach((tr) => tr.addEventListener("click", (e) => {
      const i = fd.items[+tr.dataset.n];
      if (e.target.closest("[data-map]")) { closeFind(); setMark(i); startScan(folderOf(i.path)); return; }
      if (i.dir) { closeFind(); startScan(i.path); }                 // a folder: map it
      else preview({ name: i.name, path: i.path, size: i.size, file: true });
    }));
    body.querySelectorAll("tbody tr[data-n]").forEach((tr) => tr.addEventListener("dblclick", (e) => {
      const i = fd.items[+tr.dataset.n];
      if (!i.dir && !e.target.closest("[data-map]")) openFile({ ...i, file: true });
    }));
  }
  $("fs-find-q").addEventListener("input", () => {
    clearTimeout(fd.timer);
    if ($("fs-find-q").value.trim().length < 2) { closeFind(); return; }
    fd.timer = setTimeout(runFind, 250);
  });
  $("fs-find-form").addEventListener("submit", (e) => { e.preventDefault(); runFind(); });
  $("ff-close").addEventListener("click", closeFind);
  $("fs-mark-name").addEventListener("click", () => { if (mark) preview({ name: mark.name, path: mark.path, file: true }); });
  $("fs-mark-x").addEventListener("click", () => { setMark(null); if (data) render(); });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && $("fs-preview").hidden && $("fs-list").hidden && !$("fs-find").hidden) {
      e.stopImmediatePropagation(); closeFind();
    } else if (e.key === "/" && !e.ctrlKey && !e.metaKey && !e.altKey && $("view-fs").classList.contains("active")
               && !/^(INPUT|TEXTAREA|SELECT)$/.test((document.activeElement || {}).tagName || "")
               && !(document.activeElement && document.activeElement.isContentEditable)) {
      e.preventDefault(); $("fs-find-q").focus(); $("fs-find-q").select();
    }
  }, true);

  // ------------------------------------------------------------------ shared
  function hierarchy() {
    return d3.hierarchy(data.root, (d) => d.children && d.children.length ? d.children : null)
      .sum((d) => (d.children && d.children.length ? 0 : Math.max(0, d.size || 0)))
      .sort((a, b) => b.value - a.value);
  }
  // colour by top-level branch; files muted, "smaller items" dim
  let palette;
  function colorFor(d) {
    if (d.depth === 0) return "rgba(53,227,255,0.15)";
    const m = markOf(d);
    if (m === 1 || m === 2) return MARK;
    let top = d; while (top.depth > 1) top = top.parent;
    const base = d3.color(palette(top.data.name));
    if (d.data.other) return "rgba(110,140,160,0.35)";
    const k = Math.min(0.85, (d.depth - 1) * 0.22);
    const c = d3.interpolateRgb(base, "#02060c")(k);
    return d.data.file ? d3.interpolateRgb(c, "#6f8ea5")(0.45) : c;
  }
  function makePalette(root) {
    const names = (root.children || []).map((c) => c.data.name);
    const hues = d3.quantize((t) => d3.interpolateRgbBasis(["#35e3ff", "#3dffb0", "#ffb547", "#ff7a8a", "#9d8bff", "#4aa8ff"])(t), Math.max(names.length, 2));
    palette = d3.scaleOrdinal(names, hues);
  }
  function showTip(e, d) {
    const total = (focus || d).ancestors().pop().value || 1;
    const parent = d.parent ? d.parent.value : d.value;
    tip.innerHTML = `<b>${esc(d.data.name)}</b><span>${fmt(d.value)} · ${(100 * d.value / parent).toFixed(1)}% of parent · ${(100 * d.value / total).toFixed(1)}% of scan</span>`;
    tip.style.display = "block";
    tip.style.left = `${Math.min(window.innerWidth - 380, e.clientX + 14)}px`;
    tip.style.top = `${e.clientY + 14}px`;
    inspect(d);
  }
  function hideTip() { tip.style.display = "none"; }
  function inspect(d) {
    const x = d.data;
    $("fs-detail").innerHTML = `<div class="nm">${esc(x.name)}</div>
      <div class="kv" style="margin-top:8px">
        <dt>SIZE</dt><dd>${fmt(d.value)}</dd>
        ${x.files != null ? `<dt>FILES</dt><dd>${x.files.toLocaleString()}</dd>` : ""}
        ${x.dirs != null ? `<dt>FOLDERS</dt><dd>${x.dirs.toLocaleString()}</dd>` : ""}
        <dt>TYPE</dt><dd>${x.other ? "grouped small items (click to list them)" : x.file ? "file" : x.collapsed ? "folder (click to map deeper)" : "folder"}</dd>
      </div><div class="pth">${esc(x.path)}</div>`;
    // collapsed INSPECTOR: name, size and counts on one line
    const counts = [x.files != null ? `${x.files.toLocaleString()} files` : "", x.dirs != null ? `${x.dirs.toLocaleString()} folders` : ""].filter(Boolean);
    $("insp-mini").innerHTML = `<div class="nm" title="${esc(x.path)}">${x.file ? "▫" : "▸"} ${esc(x.name)}</div>` +
      `<small>${fmt(d.value)}${counts.length ? " · " + counts.join(" · ") : ""}</small>`;
  }
  function list(node) {
    const kids = (node.children || []).slice(0, 14);
    const max = kids.length ? kids[0].value : 1;
    $("toplist").innerHTML = `<div class="legend" style="letter-spacing:.2em;margin-bottom:4px">LARGEST IN ${esc(node.data.name.toUpperCase())}</div>` +
      kids.map((k, i) => `<div class="row${[1, 2].includes(markOf(k)) ? " marked" : ""}" data-i="${i}"><span class="n">${k.data.file ? "▫" : "▸"} ${esc(k.data.name)}</span><span class="s">${fmt(k.value)}</span><span class="b" style="width:${(100 * k.value / max).toFixed(1)}%;background:${colorFor(k)}"></span></div>`).join("");
    $("toplist").querySelectorAll(".row").forEach((r) => r.addEventListener("click", () => {
      const k = kids[+r.dataset.i];
      if (k.children) zoomTo(k); else if (k.data.collapsed) startScan(k.data.path);
      else if (k.data.other) openList(k);
      else { inspect(k); if (isFile(k.data)) preview(k.data); }
    }));
    $("toplist").querySelectorAll(".row").forEach((r) => r.addEventListener("dblclick", () => {
      const k = kids[+r.dataset.i];
      if (!k.children && isFile(k.data)) openFile(k.data);
    }));
  }
  function crumbs(node) {
    const chain = node.ancestors().reverse();
    const canUp = !!node.parent || !!pathAbove(chain[0].data.path);
    $("crumbs").innerHTML = (canUp ? `<button class="up" title="Up one level">▲ UP</button>` : "") +
      chain.map((n, i) => `${i ? "<span>›</span>" : ""}<button data-i="${i}">${esc(n.data.name)}</button>`).join("");
    $("crumbs").querySelectorAll("button[data-i]").forEach((b) => b.addEventListener("click", () => zoomTo(chain[+b.dataset.i])));
    const up = $("crumbs").querySelector("button.up");
    if (up) up.addEventListener("click", goUp);
    const meta = [];
    meta.push(`${fmt(node.value)}`);
    if (data.partial) meta.push(`<span class="badge">PARTIAL · TIME LIMIT</span>`);
    if (data.indexed) {
      const mins = Math.max(0, Math.round((Date.now() / 1000 - data.scanned_at) / 60));
      const age = mins < 60 ? `${mins} min` : mins < 2880 ? `${Math.round(mins / 60)} h` : `${Math.round(mins / 1440)} d`;
      meta.push(`${data.entries.toLocaleString()} entries · from index, ${age} old`);
    } else meta.push(`${data.entries.toLocaleString()} entries · ${data.seconds}s${data.cached ? " · cached" : ""}`);
    $("fs-meta").innerHTML = meta.join(" &nbsp; ");
  }
  let zoomTo = () => {};

  // ------------------------------------------------------------------ render
  function render() {
    if (!data) return;
    d3.select("#fs-chart svg").remove();
    const root = hierarchy();
    makePalette(root);
    if (chartType === "orbs" && window.FsOrbGraph) {
      if (!graph) {
        graph = new window.FsOrbGraph($("fs-chart"), {
          colorFor, markOf, mark: MARK, reduced, levels,
          onHover: (n, e) => showTip(e, n),
          onLeave: hideTip,
          onFocus: (n) => { focus = n; crumbs(n); list(n); inspect(n); },
          onOpenCollapsed: (n) => startScan(n.data.path),
          onFile: (n) => preview(n.data),
          onOpenFile: (n) => openFile(n.data),
          onOther: (n) => openList(n),
          canUp: (n) => !!pathAbove(n.data.path),
          onUp: () => goUp(),
        });
      }
      graph.cv.style.display = "block";
      zoomTo = (n) => graph.setFocus(n);
      graph.setFocus(root);
      return;
    }
    if (graph) graph.cv.style.display = "none";
    if (chartType === "sunburst") sunburst(root); else treemap(root);
  }

  function sunburst(root) {
    const box = $("fs-chart").getBoundingClientRect();
    const size = Math.max(200, Math.min(box.width, box.height));
    const radius = size / 8.6;   // 4 visible rings (+ tick decoration) fit inside the panel
    d3.partition().size([2 * Math.PI, root.height + 1])(root);
    root.each((d) => (d.current = d));
    const arc = d3.arc()
      .startAngle((d) => d.x0).endAngle((d) => d.x1)
      .padAngle((d) => Math.min((d.x1 - d.x0) / 2, 0.004)).padRadius(radius * 1.5)
      .innerRadius((d) => d.y0 * radius).outerRadius((d) => Math.max(d.y0 * radius, d.y1 * radius - 1.5));
    const svg = d3.select("#fs-chart").append("svg")
      .attr("viewBox", [-box.width / 2, -box.height / 2, box.width, box.height]);
    // decorative HUD rings
    const deco = svg.append("g").attr("pointer-events", "none");
    [1, 2, 3, 4].forEach((k) => deco.append("circle").attr("r", radius * k).attr("fill", "none")
      .attr("stroke", "rgba(53,227,255,.07)").attr("stroke-dasharray", k % 2 ? "2 6" : null));
    const g = svg.append("g");
    const visible = (d) => d.y1 <= 4 && d.y0 >= 1 && d.x1 > d.x0;
    const labelVisible = (d) => d.y1 <= 4 && d.y0 >= 1 && (d.y1 - d.y0) * (d.x1 - d.x0) > 0.05;
    const labelTransform = (d) => {
      const x = (((d.x0 + d.x1) / 2) * 180) / Math.PI, y = ((d.y0 + d.y1) / 2) * radius;
      return `rotate(${x - 90}) translate(${y},0) rotate(${x < 180 ? 0 : 180})`;
    };
    const path = g.append("g").selectAll("path").data(root.descendants().slice(1)).join("path")
      .attr("fill", (d) => colorFor(d))
      .attr("fill-opacity", (d) => (visible(d.current) ? (d.children ? 0.9 : 0.72) : 0))
      .attr("stroke", (d) => (markOf(d) ? MARK : "#02060c"))
      .attr("stroke-width", (d) => { const m = markOf(d); return m === 1 || m === 2 ? 2.5 : m ? 1.4 : 0.6; })
      .attr("pointer-events", (d) => (visible(d.current) ? "auto" : "none"))
      .attr("d", (d) => arc(d.current))
      .style("cursor", (d) => (d.children || d.data.collapsed || d.data.other ? "pointer" : "default"))
      .on("mousemove", showTip).on("mouseleave", hideTip)
      .on("click", (e, d) => { if (d.children) clicked(e, d); else if (d.data.collapsed) startScan(d.data.path); else if (d.data.other) openList(d); else if (isFile(d.data)) preview(d.data); })
      .on("dblclick", (e, d) => { if (!d.children && isFile(d.data)) openFile(d.data); });
    const label = g.append("g").attr("pointer-events", "none").attr("text-anchor", "middle")
      .style("user-select", "none").style("font-size", "10.5px").style("fill", "#e9fbff")
      .selectAll("text").data(root.descendants().slice(1)).join("text")
      .attr("dy", "0.35em").attr("fill-opacity", (d) => +labelVisible(d.current))
      .attr("transform", (d) => labelTransform(d.current))
      .text((d) => { const n = d.data.name; return n.length > 16 ? n.slice(0, 15) + "…" : n; });
    // center: zoom out + readout
    const center = svg.append("g").style("cursor", "pointer").on("click", (e) => {
      if (focus && focus.parent) clicked(e, focus.parent); else goUp();      // top of this map: load the folder above
    });
    center.append("circle").attr("r", radius * 0.97).attr("fill", "rgba(6,18,30,.85)").attr("stroke", "rgba(53,227,255,.55)").attr("stroke-width", 1.5);
    const cName = center.append("text").attr("text-anchor", "middle").attr("dy", "-0.4em").style("fill", "#fff").style("font-size", "13px");
    const cSize = center.append("text").attr("text-anchor", "middle").attr("dy", "1.1em").style("fill", "var(--cyan)").style("font-family", "var(--mono)").style("font-size", "15px");
    const cHint = center.append("text").attr("text-anchor", "middle").attr("dy", "2.9em").style("fill", "var(--dim)").style("font-size", "9px").style("letter-spacing", ".2em");
    function setCenter(p) {
      const n = p.data.name; cName.text(n.length > 22 ? n.slice(0, 21) + "…" : n);
      cSize.text(fmt(p.value)); cHint.text(p.parent || pathAbove(p.data.path) ? "▲ ZOOM OUT" : "THIS PC");
    }
    function clicked(event, p) {
      focus = p;
      setCenter(p); crumbs(p); list(p); inspect(p);
      root.each((d) => (d.target = {
        x0: Math.max(0, Math.min(1, (d.x0 - p.x0) / (p.x1 - p.x0))) * 2 * Math.PI,
        x1: Math.max(0, Math.min(1, (d.x1 - p.x0) / (p.x1 - p.x0))) * 2 * Math.PI,
        y0: Math.max(0, d.y0 - p.depth), y1: Math.max(0, d.y1 - p.depth),
      }));
      const t = svg.transition().duration(event && event.altKey ? 2500 : 650);
      path.transition(t).tween("data", (d) => { const i = d3.interpolate(d.current, d.target); return (tt) => (d.current = i(tt)); })
        .filter(function (d) { return +this.getAttribute("fill-opacity") || visible(d.target); })
        .attr("fill-opacity", (d) => (visible(d.target) ? (d.children ? 0.9 : 0.72) : 0))
        .attr("pointer-events", (d) => (visible(d.target) ? "auto" : "none"))
        .attrTween("d", (d) => () => arc(d.current));
      label.filter(function (d) { return +this.getAttribute("fill-opacity") || labelVisible(d.target); }).transition(t)
        .attr("fill-opacity", (d) => +labelVisible(d.target))
        .attrTween("transform", (d) => () => labelTransform(d.current));
    }
    zoomTo = (n) => clicked(null, n);
    focus = root; setCenter(root); crumbs(root); list(root); inspect(root);
  }

  function treemap(fullRoot) {
    const box = $("fs-chart").getBoundingClientRect();
    const svg = d3.select("#fs-chart").append("svg").attr("viewBox", [0, 0, box.width, box.height]);
    function draw(node) {
      svg.selectAll("*").remove();
      focus = node; crumbs(node); list(node); inspect(node);
      const sub = d3.hierarchy(node.data, (d) => d.children && d.children.length ? d.children : null)
        .sum((d) => (d.children && d.children.length ? 0 : Math.max(0, d.size || 0)))
        .sort((a, b) => b.value - a.value);
      d3.treemap().tile(d3.treemapSquarify.ratio(1.2)).size([box.width, box.height])
        .paddingOuter(3).paddingTop((d) => (d.depth < 2 && d.children ? 16 : 1)).paddingInner(1).round(true)(sub);
      // map sub-nodes back to the full tree so colours/zoom stay consistent
      const byPath = new Map(); fullRoot.each((d) => byPath.set(d.data.path + "|" + d.data.name, d));
      const real = (d) => byPath.get(d.data.path + "|" + d.data.name) || d;
      const cell = svg.selectAll("g").data(sub.descendants().filter((d) => d.depth <= 3)).join("g")
        .attr("transform", (d) => `translate(${d.x0},${d.y0})`);
      cell.append("rect")
        .attr("width", (d) => Math.max(0, d.x1 - d.x0)).attr("height", (d) => Math.max(0, d.y1 - d.y0))
        .attr("fill", (d) => (d.depth === 0 ? "rgba(6,18,30,.6)" : colorFor(real(d))))
        .attr("fill-opacity", (d) => (d.children ? 0.25 : 0.8))
        .attr("stroke", (d) => (d.depth > 0 && markOf(real(d)) ? MARK : d.depth === 1 ? "rgba(53,227,255,.5)" : "rgba(2,6,12,.9)"))
        .attr("stroke-width", (d) => { const m = d.depth > 0 ? markOf(real(d)) : 0; return m === 1 || m === 2 ? 3 : m ? 1.5 : 1; })
        .style("cursor", (d) => (d.depth > 0 && (d.children || d.data.collapsed || d.data.other) ? "pointer" : "default"))
        .on("mousemove", (e, d) => showTip(e, real(d))).on("mouseleave", hideTip)
        .on("click", (e, d) => {
          e.stopPropagation();
          if (isFile(d.data) && !d.children) { if (e.detail === 2) openFile(d.data); else preview(d.data); return; }   // a file: preview it (double-click: open it)
          if (d.data.other && !d.children) { openList(real(d)); return; }    // "N smaller items": list them
          let t = d; while (t.depth > 1) t = t.parent;      // zoom one level at a time
          const r = real(t);
          if (t.depth === 1 && r.children) draw(r);
          else if (t.data.collapsed) startScan(t.data.path);
        });
      cell.filter((d) => d.depth > 0 && d.x1 - d.x0 > 46 && (d.children ? d.depth < 2 : d.y1 - d.y0 > 16))
        .append("text").attr("x", 4).attr("y", 12).style("font-size", "10.5px").style("fill", "#eafcff").style("pointer-events", "none")
        .text((d) => { const w = Math.floor((d.x1 - d.x0 - 8) / 6.2); const n = `${d.data.name} · ${fmt(d.value)}`; return n.length > w ? n.slice(0, Math.max(0, w - 1)) + "…" : n; });
    }
    zoomTo = (n) => draw(n);
    draw(focus && focus.ancestors().pop() === fullRoot ? focus : fullRoot);
  }

  // Jarvis is working with files (search, file details, "show me my files"): switch here and map that folder
  J.fsShow = (path) => {
    if (!fsActive()) document.querySelector('.tab[data-view="fs"]').click();
    if (path && (!data || data.root.path !== path)) startScan(path);
  };

  // deep link: #fs=<path> opens the filesystem view and maps that folder
  function fromHash() {
    const m = decodeURIComponent(location.hash || "").match(/^#fs(?:=([^|]+))?(?:\|(orbs|sunburst|treemap))?$/);
    if (!m) return;
    document.querySelector('.tab[data-view="fs"]').click();
    if (m[2]) document.querySelector(`#fs-mode button[data-chart="${m[2]}"]`).click();
    if (m[1]) startScan(m[1]);
  }
  window.addEventListener("hashchange", fromHash);
  // fetch the whole-PC map at page load so it's on screen the moment the tab opens
  setTimeout(() => { loadRoots(); if (!/^#fs=/.test(decodeURIComponent(location.hash || ""))) startScan("PC"); fromHash(); }, 0);

  // flat charts are redrawn on resize; the orb view resizes itself (and keeps its focus)
  new ResizeObserver(() => {
    if (data && chartType !== "orbs" && document.getElementById("view-fs").classList.contains("active")) render();
  }).observe($("fs-chart"));
})();
