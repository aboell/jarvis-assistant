// SETTINGS > PAGES: build custom tabs without code. Connections (an MCP server or a web API that answers JSON),
// then pages made of panels: pick a read tool or an address, TRY IT, click the fields to show, preview, SAVE.
// Saved in data/pages/ (secrets in their own file, never sent back here: only "saved" / "not set").
(() => {
  const J = window.JARVIS;
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const clone = (x) => JSON.parse(JSON.stringify(x));
  const FORMATS = ["text", "number", "money", "percent", "date", "datetime", "time", "ago", "chip", "flag", "bytes"];
  const TYPES = { table: "TABLE (rows)", tile: "TILE (one number)", kv: "KEY / VALUE", bars: "BAR LIST" };
  const AUTH = { mcp: { none: "None", bearer: "Bearer token", oauth: "OAuth sign-in (browser)" },
    web: { none: "None", bearer: "Bearer token", header: "API key header", basic: "Username + password" } };
  const SAVED_KEYS = ["secrets_set", "signed_in", "signin"];
  // POST that keeps the server's reason when it says no (J.api only says the status)
  async function post(path, body) {
    const r = await fetch(path, { method: "POST", headers: { "X-Jarvis-Token": J.token, "Content-Type": "application/json" }, body: JSON.stringify(body) });
    let out = {};
    try { out = await r.json(); } catch (_) { out = {}; }
    if (!r.ok && !out.error) out.error = `${path}: ${r.status}`;
    return out;
  }

  let host = null, saved = null, work = null, newSecrets = {}, status = "", perDay = {};
  let open = null;                                   // "pi.xi": the panel being edited
  const catalogs = {}, tries = {}, busy = {};

  const slug = (s, taken) => {
    let b = String(s || "item").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 30) || "item";
    let id = b, n = 2;
    while (taken.has(id)) id = `${b}-${n++}`;
    return id;
  };
  const strip = (c) => { const x = clone(c); SAVED_KEYS.forEach((k) => delete x[k]); return x; };
  const connSaved = (cid) => saved && saved.connections[cid]
    && JSON.stringify(strip(saved.connections[cid])) === JSON.stringify(strip(work.connections[cid] || {})) && !newSecrets[cid];
  const dirty = () => JSON.stringify(strip2(work)) !== JSON.stringify(strip2(saved)) || Object.keys(newSecrets).length > 0;
  function strip2(d) {
    if (!d) return null;
    const x = clone(d);
    for (const c of Object.values(x.connections || {})) SAVED_KEYS.forEach((k) => delete c[k]);
    delete x.calls_per_day;
    return x;
  }

  async function load() {
    const r = await J.api("/api/pages/config");
    perDay = r.calls_per_day || {};
    delete r.calls_per_day;
    saved = r; work = clone(r); newSecrets = {};
  }

  // ---------------------------------------------------------------- bindings: data-b="pages.0.panels.1.title"
  function setAt(path, value) {
    const parts = path.split(".");
    let d = work;
    for (let i = 0; i < parts.length - 1; i++) {
      const k = /^\d+$/.test(parts[i]) && Array.isArray(d) ? Number(parts[i]) : parts[i];
      if (d[k] == null) d[k] = /^\d+$/.test(parts[i + 1]) ? [] : {};
      d = d[k];
    }
    const last = parts[parts.length - 1];
    if (value === undefined) delete d[last]; else d[/^\d+$/.test(last) && Array.isArray(d) ? Number(last) : last] = value;
  }
  function getAt(path) {
    let d = work;
    for (const p of path.split(".")) { if (d == null) return undefined; d = d[/^\d+$/.test(p) && Array.isArray(d) ? Number(p) : p]; }
    return d;
  }
  const inp = (b, v, attrs = "") => `<input class="cfg-in" data-b="${b}" value="${esc(v ?? "")}" spellcheck="false" ${attrs}>`;
  const sel = (b, v, opts, rr = true) => `<select class="cfg-in" data-b="${b}" ${rr ? "data-rr" : ""}>${Object.entries(opts).map(([k, l]) =>
    `<option value="${esc(k)}" ${String(v ?? "") === k ? "selected" : ""}>${esc(l)}</option>`).join("")}</select>`;
  const row = (label, input, help = "") => `<div class="cfg-field"><div class="cfg-key">${esc(label)}</div><div class="cfg-val">${input}</div>${help ? `<div class="cfg-help">${help}</div>` : ""}</div>`;

  // ---------------------------------------------------------------- connections
  function connHtml(cid, c) {
    const b = `connections.${cid}`, s = c.secrets_set || {}, ns = newSecrets[cid] || {};
    const secret = (k, label) => row(label, `<input class="cfg-in" type="password" autocomplete="new-password" data-secret="${cid}.${k}"
        value="${esc(ns[k] || "")}" placeholder="${s[k] ? "saved — type a new one to replace it" : "not set"}">`);
    let auth = "";
    if (c.auth === "bearer" || c.auth === "header") auth += secret("token", c.auth === "header" ? "API KEY" : "TOKEN");
    if (c.auth === "header") auth += row("HEADER NAME", inp(`${b}.header`, c.header || "X-API-Key"));
    if (c.auth === "basic") auth += row("USERNAME", inp(`${b}.username`, c.username)) + secret("password", "PASSWORD");
    if (c.auth === "oauth") {
      const st = c.signin || {};
      const sign = !connSaved(cid) ? `<em>Save first, then sign in.</em>`
        : `<button class="btn" data-signin="${cid}" ${st.state === "running" ? "disabled" : ""}>${c.signed_in ? "SIGN IN AGAIN" : "SIGN IN"}</button>
           <span class="pgb-state ${c.signed_in ? "ok" : "bad"}">${c.signed_in ? "SIGNED IN" : "NOT SIGNED IN"}</span>
           ${st.message ? `<em>${esc(st.message)}</em>` : ""}`;
      auth += row("SCOPE", inp(`${b}.scope`, c.scope, 'placeholder="optional, e.g. admin:read"'), "Ask for read access only when the server offers a choice.")
        + row("SIGN-IN", `<div class="pgb-line">${sign}</div>`, "Opens the server's sign-in page in this PC's browser. The tokens stay on this PC and refresh on their own.");
    }
    return `<div class="pgb-card"><div class="pgb-head"><b>${esc(c.name || cid)}</b><span class="pgb-dim">${esc(cid)} · ${c.type === "mcp" ? "MCP SERVER" : "WEB API"}${perDay[cid] ? ` · about ${perDay[cid]} reads a day` : ""}</span>
        <button class="cfg-link danger" data-rmconn="${cid}">remove</button></div>
      ${row("NAME", inp(`${b}.name`, c.name))}
      ${row("TYPE", sel(`${b}.type`, c.type, { mcp: "MCP server", web: "Web API (JSON, GET only)" }))}
      ${row("ADDRESS", inp(`${b}.url`, c.url, `placeholder="${c.type === "mcp" ? "https://example.com/mcp" : "https://api.example.com/v1"}"`),
        c.type === "mcp" ? "The server's streamable HTTP address. Only tools it marks read-only are offered." : "The start of every address this connection reads; each panel adds its own path.")}
      ${row("SIGN-IN TYPE", sel(`${b}.auth`, c.auth || "none", AUTH[c.type] || AUTH.web))}${auth}</div>`;
  }

  // ---------------------------------------------------------------- panels
  function argsHtml(b, x) {
    const cat = catalogs[x.connection];
    const tool = cat && (cat.tools || []).find((t) => t.name === (x.call || {}).tool);
    const props = (tool && tool.input && tool.input.properties) || {};
    const req = new Set((tool && tool.input && tool.input.required) || []);
    const args = (x.call || {}).args || {};
    const names = [...new Set([...Object.keys(props), ...Object.keys(args)])];
    if (!names.length) return tool ? row("ARGUMENTS", `<em class="pgb-dim">This tool takes none.</em>`) : "";
    return names.map((n) => {
      const p = props[n] || {}, v = args[n];
      let input;
      if (p.enum) input = sel(`${b}.call.args.${n}`, v ?? "", { "": "(not set)", ...Object.fromEntries(p.enum.map((e) => [e, e])) }, false);
      else if (p.type === "boolean") input = sel(`${b}.call.args.${n}`, v == null ? "" : String(v), { "": "(not set)", true: "true", false: "false" }, false).replace("data-b=", 'data-t="bool" data-b=');
      else if (p.type === "integer" || p.type === "number") input = inp(`${b}.call.args.${n}`, v, 'type="number" data-t="num"');
      else if (p.type === "object" || p.type === "array" || (v != null && typeof v === "object")) input = inp(`${b}.call.args.${n}`, v == null ? "" : JSON.stringify(v), 'data-t="json" placeholder="JSON"');
      else input = inp(`${b}.call.args.${n}`, v);
      return row(`${n}${req.has(n) ? " *" : ""}`, input, esc((p.description || "").slice(0, 220)));
    }).join("") + `<div class="cfg-help pgb-tokens">Dates that move with the day: <code>{today}</code> <code>{midnight_yesterday}</code> <code>{now}</code> <code>{date}</code> <code>{days_ago:7}</code> <code>{hours_ago:12}</code></div>`;
  }

  function callHtml(b, x) {
    const c = work.connections[x.connection];
    if (!c) return "";
    if (c.type === "web") {
      const q = Object.entries((x.call || {}).query || {}).map(([k, v]) => `${k}=${v}`).join("\n");
      return row("PATH", inp(`${b}.call.path`, (x.call || {}).path || "", 'placeholder="/items"'), `Added to ${esc(c.url || "the address")}. Date tokens work here too.`)
        + row("QUERY", `<textarea class="cfg-in" rows="2" data-query="${b}" spellcheck="false" placeholder="one per line: state=open">${esc(q)}</textarea>`);
    }
    const cat = catalogs[x.connection];
    if (!cat) {
      return row("TOOL", `<button class="btn" data-catalog="${x.connection}" ${connSaved(x.connection) ? "" : "disabled"}>LOAD TOOLS</button>
        ${connSaved(x.connection) ? "" : `<em class="pgb-dim">Save the connection first.</em>`}${(x.call || {}).tool ? ` <span class="pgb-dim">now: ${esc(x.call.tool)}</span>` : ""}`);
    }
    if (cat.error) return row("TOOL", `<span class="pg-err">${esc(cat.error)}</span> <button class="cfg-link" data-catalog="${x.connection}">try again</button>`);
    const opts = { "": "(pick one)", ...Object.fromEntries(cat.tools.map((t) => [t.name, t.name])) };
    const tool = cat.tools.find((t) => t.name === (x.call || {}).tool);
    return row("TOOL", sel(`${b}.call.tool`, (x.call || {}).tool || "", opts),
      (tool ? esc(tool.description.split("\n")[0].slice(0, 300)) : "")
      + (cat.skipped.length ? `<details class="pgb-skip"><summary>${cat.skipped.length} tools left out (pages only read)</summary>${cat.skipped.map((s) => `<div>${esc(s.name)}: ${esc(s.why)}</div>`).join("")}</details>` : ""))
      + argsHtml(b, x);
  }

  const MAX_COLS = 12;                                     // as the server keeps (pages.validate)
  const guessFormat = (path) => /(_at|At|date|time|Time|Date)$/.test(path) ? "datetime"
    : /(count|total|amount|n)$/i.test(path) ? "number" : /status|state/i.test(path) ? "chip" : "text";
  const listFields = (x, key) => {                        // the fields of the list TRY IT found and the panel shows
    const lists = (tries[key] && tries[key].lists) || [];
    const cur = lists.find((l) => l.path === (x.rows || "")) || lists[0];
    return cur ? cur.fields : [];
  };

  function shapeHtml(b, x, key) {
    const t = tries[key];
    if (!t) return "";
    if (t.error) return `<div class="pg-err">${esc(t.error)}</div>`;
    const lists = t.lists || [];
    const listBtns = lists.map((l) => `<button class="pgb-chip${(x.rows || "") === l.path ? " on" : ""}" data-rows="${b}" data-path="${esc(l.path)}">
        ${l.object ? "the answer itself" : esc(l.path || "(the whole answer)")}${l.count != null ? ` · ${l.count}` : ""}</button>`).join("");
    const cur = lists.find((l) => l.path === (x.rows || "")) || lists[0];
    const fields = (cur ? cur.fields : []).map((f) => `<button class="pgb-chip${(x.columns || []).some((c) => c.path === f) ? " on" : ""}" data-field="${b}" data-path="${esc(f)}">${esc(f)}</button>`).join("");
    return `<div class="pgb-try">
      ${lists.length ? `<div class="pgb-sub">WHICH LIST (or object) TO SHOW</div><div class="pgb-chips">${listBtns}</div>` : `<div class="pgb-dim">No lists or fields in this answer.</div>`}
      ${fields ? `<div class="pgb-sub">FIELDS: click to add or remove a column
        <button class="cfg-link" data-allfields="${key}" title="Every field becomes a column, named as the field; then rename, move or remove them">add all as columns</button></div>
        <div class="pgb-chips">${fields}</div>` : ""}
      <details><summary>The answer${t.cut ? " (cut short)" : ""}</summary><pre class="pgb-pre">${esc(t.sample)}</pre></details></div>`;
  }

  function columnsHtml(b, x) {
    const cols = x.columns || [];
    const fmts = Object.fromEntries(FORMATS.map((f) => [f, f]));
    return row(x.type === "kv" ? "FIELDS" : "COLUMNS", `<div class="pgb-cols">${cols.map((c, i) => `<div class="pgb-col">
        ${inp(`${b}.columns.${i}.label`, c.label, 'placeholder="LABEL"')}${inp(`${b}.columns.${i}.path`, c.path, 'placeholder="field.path"')}
        ${sel(`${b}.columns.${i}.format`, c.format || "text", fmts, false)}
        <button class="cfg-link" data-colmv="${b}.${i}.-1" title="Move up">↑</button><button class="cfg-link" data-colmv="${b}.${i}.1" title="Move down">↓</button>
        <button class="cfg-link danger" data-colrm="${b}.${i}">×</button></div>`).join("")}
      <button class="cfg-link" data-coladd="${b}">+ column</button></div>`, "TRY IT and click fields to add them; dotted paths reach inside records (owner.name).");
  }

  function panelEditor(pi, xi) {
    const x = work.pages[pi].panels[xi], b = `pages.${pi}.panels.${xi}`, key = `${pi}.${xi}`;
    const conns = Object.fromEntries([["", "(pick one)"], ...Object.entries(work.connections).map(([id, c]) => [id, c.name || id])]);
    const fieldOpts = (blank) => {
      const t = tries[key], cur = t && (t.lists || []).find((l) => l.path === (x.rows || ""));
      const fs = cur ? cur.fields : [];
      return Object.fromEntries([["", blank], ...fs.map((f) => [f, f])]);
    };
    const pathSel = (bb, v, blank) => { const o = fieldOpts(blank); if (v && !(v in o)) o[v] = v; return sel(bb, v || "", o, false); };
    let kind = "";
    if (x.type === "table" || x.type === "kv") kind += columnsHtml(b, x);
    if (x.type === "table") {
      kind += row("GROUP BY DAY", pathSel(`${b}.group_by_day`, x.group_by_day, "(no grouping)"), "A date or time field: rows go under TODAY, YESTERDAY, then each day.")
        + row("SORT BY", `${pathSel(`${b}.sort.path`, (x.sort || {}).path, "(as the server sends them)")}
            <label class="cfg-switch"><input type="checkbox" data-b="${b}.sort.desc" data-t="check" ${(x.sort || {}).desc ? "checked" : ""}><span>NEWEST / BIGGEST FIRST</span></label>`)
        + row("AT MOST", inp(`${b}.limit`, x.limit || 50, 'type="number" data-t="num" min="1" max="500"'), "rows");
    }
    if (x.type === "tile") kind += row("NUMBER", `${pathSel(`${b}.value.path`, (x.value || {}).path, "(how many rows the list has)")}
        ${sel(`${b}.value.format`, (x.value || {}).format || "number", Object.fromEntries(FORMATS.map((f) => [f, f])), false)}`);
    if (x.type === "bars") kind += row("LABEL", pathSel(`${b}.label_path`, x.label_path, "(pick a field)")) + row("VALUE", pathSel(`${b}.value_path`, x.value_path, "(pick a field)"))
      + row("AT MOST", inp(`${b}.limit`, x.limit || 20, 'type="number" data-t="num" min="1" max="500"'));
    const t = tries[key];
    const preview = t && t.panel ? `<div class="pgb-sub">PREVIEW</div><div class="pgb-preview">${J.pagePanel ? J.pagePanel(x, t.panel, null) : ""}</div>`
      : t && t.panel_error ? `<div class="pg-err">${esc(t.panel_error)}</div>` : "";
    return `<div class="pgb-editor">
      ${row("TITLE", inp(`${b}.title`, x.title))}
      ${row("CONNECTION", sel(`${b}.connection`, x.connection || "", conns))}
      ${callHtml(b, x)}
      <div class="pgb-line"><button class="btn primary" data-try="${key}" ${busy[key] ? "disabled" : ""}>${busy[key] ? "READING…" : "TRY IT"}</button>
        <span class="pgb-dim">Reads it once now and shows what comes back${x.connection && !connSaved(x.connection) ? " (save the connection first)" : ""}.</span></div>
      ${shapeHtml(b, x, key)}
      ${row("SHOW AS", sel(`${b}.type`, x.type || "table", TYPES))}
      ${row("PLACE", sel(`${b}.place`, x.place || "main", { main: "Main area", tiles: "Top row (tiles)" }))}
      ${isTile(x) ? "" : (() => {
        const p = work.pages[pi], rows = placedRows(p.panels).rows, top = Math.max(0, ...rows.filter((r) => r)) + 1;
        const opts = {}; for (let r = 1; r <= Math.min(50, top); r++) opts[r] = `Row ${r}`;
        return row("WIDTH · ROW", sel(`${b}.width`, x.width || "full", WIDTHS)
          + " " + `<select class="cfg-in" data-b="${b}.row" data-t="int" data-rr>${Object.entries(opts).map(([k, l]) =>
            `<option value="${k}" ${+k === rows[xi] ? "selected" : ""}>${l}</option>`).join("")}</select>`,
          "A row is four quarters wide: ¼ + ½ + ¼ fills one. Panels on the same row sit left to right in the order of this list.");
      })()}
      ${kind}
      ${row("NOTE", inp(`${b}.note`, x.note, 'placeholder="optional line under the title"'))}
      ${preview}</div>`;
  }

  // rows: the same placing as the server's (pages.place_rows), so a panel without a row shows where it will go
  const SPAN = { full: 4, half: 2, quarter: 1 }, WIDTHS = { full: "Full width", half: "½ width", quarter: "¼ width" };
  const isTile = (x) => x.place === "tiles" || x.type === "tile";
  function placedRows(panels) {
    let prev = 0; const fill = {}, out = [];
    for (const x of panels) {
      if (isTile(x)) { out.push(null); continue; }
      const span = SPAN[x.width] || 4;
      let r = Number.isInteger(x.row) && x.row >= 1 && x.row <= 50 ? x.row : null;
      if (r === null) { r = Math.max(prev, 1); while ((fill[r] || 0) + span > 4) r++; }
      fill[r] = (fill[r] || 0) + span; prev = r; out.push(r);
    }
    return { rows: out, fill };
  }
  function rowsNote(p) {
    const { fill } = placedRows(p.panels);
    const over = Object.entries(fill).filter(([, n]) => n > 4).map(([r]) => r);
    return over.length ? `<div class="pg-err">Row${over.length > 1 ? "s" : ""} ${over.join(", ")} hold${over.length > 1 ? "" : "s"} more than a full width: the last panel there drops to a line of its own.</div>` : "";
  }

  const moveBtns = (pi) => `<button class="cfg-link" data-pgmv="${pi}.-1" title="Move the tab left">↑</button><button class="cfg-link" data-pgmv="${pi}.1" title="Move the tab right">↓</button>`;

  function builtinHtml(p, pi) {
    const secs = (J.homeSections ? J.homeSections() : []);
    const links = secs.map((s) => `<button class="pgb-chip${s.present ? "" : " absent"}" data-opensec="${esc(s.key)}" title="${s.present ? "Open these settings" : "Not set up yet: open it to add it"}">${esc(s.label)}${s.present ? "" : " +"}</button>`).join("");
    return `<div class="pgb-card pgb-builtin"><div class="pgb-head"><b>${esc(p.title)}</b><span class="pgb-dim">built in · its devices, controls, cameras and history</span>${moveBtns(pi)}</div>
      ${row("TAB NAME", inp(`pages.${pi}.title`, p.title))}
      ${row("SHOWN", `<label class="cfg-switch"><input type="checkbox" data-b="pages.${pi}.enabled" data-t="check" ${p.enabled !== false ? "checked" : ""}><span>${p.enabled !== false ? "ON" : "OFF"}</span></label>`,
        "Hidden, it still reads the devices in the background (the car app and \"show home status\" use it).")}
      ${row("ITS SETTINGS", `<div class="pgb-chips">${links || `<em class="pgb-dim">Loading…</em>`}</div>`, "The [home] sections of config.toml; they're also listed under PAGES on the left.")}</div>`;
  }

  function pageHtml(p, pi) {
    if (p.builtin) return builtinHtml(p, pi);
    const placed = placedRows(p.panels).rows;
    const panels = p.panels.map((x, xi) => {
      const key = `${pi}.${xi}`, c = work.connections[x.connection];
      const what = c ? `${c.name || x.connection} · ${(x.call || {}).tool || (x.call || {}).path || "nothing picked"}` : "no connection";
      return `<div class="pgb-panel${open === key ? " open" : ""}"><div class="pgb-head">
          <b>${esc(x.title || "(untitled panel)")}</b><span class="pgb-dim">${esc(TYPES[x.type] || x.type)} · ${esc(what)}${isTile(x) ? " · top row"
            : ` · row ${placed[xi]} · ${{ full: "full", half: "½", quarter: "¼" }[x.width] || "full"}`}</span>
          <button class="cfg-link" data-edit="${key}">${open === key ? "close" : "edit"}</button>
          <button class="cfg-link" data-pmv="${pi}.${xi}.-1" title="Move up">↑</button><button class="cfg-link" data-pmv="${pi}.${xi}.1" title="Move down">↓</button>
          <button class="cfg-link danger" data-prm="${key}">remove</button></div>
        ${open === key ? panelEditor(pi, xi) : ""}</div>`;
    }).join("");
    return `<div class="pgb-card"><div class="pgb-head"><b>${esc(p.title || p.id)}</b><span class="pgb-dim">tab ${esc(p.id)} · ${p.panels.length} panel${p.panels.length === 1 ? "" : "s"}</span>
        ${moveBtns(pi)}<button class="cfg-link danger" data-rmpage="${pi}">remove page</button></div>
      ${row("TAB NAME", inp(`pages.${pi}.title`, p.title))}
      ${row("RE-READ EVERY", inp(`pages.${pi}.refresh_min`, p.refresh_min || 15, 'type="number" data-t="num" min="5"'), "minutes (at least 5). Some servers record every read in their logs; keep it as long as you can live with.")}
      ${row("SHOWN", `<label class="cfg-switch"><input type="checkbox" data-b="pages.${pi}.enabled" data-t="check" ${p.enabled !== false ? "checked" : ""}><span>${p.enabled !== false ? "ON" : "OFF"}</span></label>`)}
      ${panels}${rowsNote(p)}<button class="btn" data-addpanel="${pi}">+ PANEL</button></div>`;
  }

  // ---------------------------------------------------------------- the whole screen
  function render() {
    if (!host) return;
    if (!work) { host.innerHTML = `<div class="cfg-empty">Loading pages…</div>`; return; }
    const conns = Object.entries(work.connections);
    host.innerHTML = `<div class="pgb">
      <div class="pgb-bar"><div><b>PAGES</b> <span class="pgb-dim">Your own tabs, filled from a server you connect. Read only: nothing on the server can be changed from here.</span></div>
        <span class="pgb-status">${esc(status)}</span>
        <button class="btn" data-discard ${dirty() ? "" : "disabled"}>DISCARD</button>
        <button class="btn primary" data-save ${dirty() ? "" : "disabled"}>SAVE PAGES</button></div>
      <h3 class="pgb-h">CONNECTIONS</h3>
      ${conns.length ? conns.map(([id, c]) => connHtml(id, c)).join("") : `<div class="cfg-empty">No connections yet. Add the server a page will read from.</div>`}
      <button class="btn" data-addconn>+ CONNECTION</button>
      <h3 class="pgb-h">PAGES <span class="pgb-dim">in the order of their tabs</span></h3>
      ${work.pages.length ? work.pages.map(pageHtml).join("") : `<div class="cfg-empty">No pages yet.</div>`}
      <button class="btn" data-addpage ${conns.length ? "" : "disabled"}>+ PAGE</button></div>`;
    wire();
  }

  function after(change = true) { if (change) status = dirty() ? "Not saved yet." : ""; render(); }

  function wire() {
    const root = host.querySelector(".pgb");
    root.addEventListener("input", (e) => {
      const el = e.target;
      if (el.dataset.secret) {
        const [cid, k] = el.dataset.secret.split(".");
        newSecrets[cid] = newSecrets[cid] || {};
        if (el.value) newSecrets[cid][k] = el.value; else { delete newSecrets[cid][k]; if (!Object.keys(newSecrets[cid]).length) delete newSecrets[cid]; }
        return refreshBar();
      }
      if (el.dataset.query) {
        const q = {};
        for (const line of el.value.split("\n")) { const i = line.indexOf("="); if (i > 0) q[line.slice(0, i).trim()] = line.slice(i + 1).trim(); }
        setAt(`${el.dataset.query}.call.query`, q);
        return refreshBar();
      }
      if (!el.dataset.b || el.tagName === "SELECT" || el.type === "checkbox") return;
      let v = el.value;
      if (el.dataset.t === "num") v = v === "" ? undefined : Number(v);
      else if (el.dataset.t === "json") { try { v = v.trim() ? JSON.parse(v) : undefined; el.classList.remove("bad"); } catch (_) { el.classList.add("bad"); return; } }
      else if (v === "" && /\.call\.args\./.test(el.dataset.b)) v = undefined;
      setAt(el.dataset.b, v);
      refreshBar();
    });
    root.addEventListener("change", (e) => {
      const el = e.target;
      if (!el.dataset.b || !(el.tagName === "SELECT" || el.type === "checkbox")) return;
      let v = el.type === "checkbox" ? el.checked : el.value;
      if (el.dataset.t === "bool") v = v === "" ? undefined : v === "true";
      else if (el.dataset.t === "int") {                     // a row: every panel of the page keeps the row it shows now
        const pi = +el.dataset.b.split(".")[1], p = work.pages[pi], rows = placedRows(p.panels).rows;
        p.panels.forEach((x, i) => { if (rows[i]) x.row = rows[i]; });
        v = Number(v);
      }
      else if (v === "" && /\.(call\.args\.|group_by_day|sort\.path|value\.path|label_path|value_path)/.test(el.dataset.b)) v = undefined;
      setAt(el.dataset.b, v);
      if (/\.connection$/.test(el.dataset.b)) setAt(el.dataset.b.replace(/connection$/, "call"), {});
      if (/\.call\.tool$/.test(el.dataset.b)) setAt(el.dataset.b.replace(/tool$/, "args"), {});
      if (/^connections\.[^.]+\.type$/.test(el.dataset.b)) setAt(el.dataset.b.replace(/type$/, "auth"), "none");
      after();
    });
    root.addEventListener("click", async (e) => {
      const d = (e.target.closest("[data-save],[data-discard],[data-addconn],[data-rmconn],[data-addpage],[data-rmpage],[data-addpanel],[data-prm],[data-pmv],[data-edit],[data-catalog],[data-try],[data-rows],[data-field],[data-allfields],[data-coladd],[data-colrm],[data-colmv],[data-signin],[data-pgmv],[data-opensec]") || {}).dataset;
      if (!d) return;
      if ("save" in d) return save();
      if ("discard" in d) { work = clone(saved); newSecrets = {}; status = ""; return render(); }
      if ("addconn" in d) {
        const id = slug(prompt("A name for the connection (e.g. the service it reads):", "") || "", new Set(Object.keys(work.connections)));
        if (!id) return;
        work.connections[id] = { type: "mcp", name: id, url: "", auth: "none" };
        return after();
      }
      if (d.rmconn) {
        const used = work.pages.some((p) => p.panels.some((x) => x.connection === d.rmconn));
        if (used) return alert("A panel still reads from this connection: remove or change it first.");
        if (!confirm(`Remove the connection ${d.rmconn}?`)) return;
        delete work.connections[d.rmconn]; delete newSecrets[d.rmconn];
        return after();
      }
      if ("addpage" in d) {
        const name = prompt("The tab's name:", "");
        if (!name) return;
        work.pages.push({ id: slug(name, new Set(work.pages.map((p) => p.id))), title: name.toUpperCase().slice(0, 30), refresh_min: 15, enabled: true, panels: [] });
        return after();
      }
      if (d.rmpage) { if (confirm("Remove this page and its panels?")) { work.pages.splice(Number(d.rmpage), 1); open = null; } return after(); }
      if (d.addpanel) {
        const p = work.pages[Number(d.addpanel)];
        const first = Object.keys(work.connections)[0] || "";
        const nextRow = Math.max(0, ...placedRows(p.panels).rows.filter((r) => r)) + 1;   // a new panel: a row of its own
        p.panels.push({ id: slug("panel", new Set(p.panels.map((x) => x.id))), title: "", connection: first, call: {}, type: "table", columns: [], width: "full", row: Math.min(50, nextRow), place: "main", limit: 50 });
        open = `${d.addpanel}.${p.panels.length - 1}`;
        return after();
      }
      if (d.prm) { const [pi, xi] = d.prm.split(".").map(Number); if (confirm("Remove this panel?")) { work.pages[pi].panels.splice(xi, 1); open = null; } return after(); }
      if (d.pmv) {
        const [pi, xi, dir] = d.pmv.split(".").map(Number), list = work.pages[pi].panels, j = xi + dir;
        if (j < 0 || j >= list.length) return;
        [list[xi], list[j]] = [list[j], list[xi]]; open = null;
        return after();
      }
      if (d.pgmv) {
        const [pi, dir] = d.pgmv.split(".").map(Number), j = pi + dir;
        if (j < 0 || j >= work.pages.length) return;
        [work.pages[pi], work.pages[j]] = [work.pages[j], work.pages[pi]]; open = null;
        return after();
      }
      if (d.opensec) {
        if (dirty() && !confirm("Your PAGES changes aren't saved. Leave them unsaved and open these settings?")) return;
        if (dirty()) { work = clone(saved); newSecrets = {}; status = ""; }
        return J.openSettingsSection && J.openSettingsSection(d.opensec);
      }
      if (d.edit) { open = open === d.edit ? null : d.edit; return after(false); }
      if (d.catalog) {
        try { catalogs[d.catalog] = await post("/api/pages/catalog", { connection: d.catalog }); }
        catch (err) { catalogs[d.catalog] = { error: String(err.message || err) }; }
        if (catalogs[d.catalog].error) catalogs[d.catalog] = { error: catalogs[d.catalog].error };
        return after(false);
      }
      if (d.try) {
        const [pi, xi] = d.try.split(".").map(Number), x = work.pages[pi].panels[xi];
        if (!x.connection) return;
        busy[d.try] = true; render();
        try {
          const r = await post("/api/pages/try", { connection: x.connection, call: x.call || {}, panel: x });
          tries[d.try] = r.error ? { error: r.error } : r;
          if (!r.error && x.rows == null && (r.lists || []).length) x.rows = r.lists[0].path;
        } catch (err) { tries[d.try] = { error: String(err.message || err) }; }
        busy[d.try] = false;
        return after(false);
      }
      if (d.rows !== undefined) { setAt(`${d.rows}.rows`, d.path); return after(); }
      if (d.allfields) {                                  // every field a column: its name as both label and path
        const [pi, xi] = d.allfields.split(".").map(Number), x = work.pages[pi].panels[xi];
        const cols = x.columns || [], have = new Set(cols.map((c) => c.path));
        const add = listFields(x, d.allfields).filter((f) => !have.has(f));
        const room = Math.max(0, MAX_COLS - cols.length);
        cols.push(...add.slice(0, room).map((f) => ({ path: f, label: f, format: guessFormat(f) })));
        x.columns = cols;
        status = add.length > room ? `Added ${room} of ${add.length} fields: a panel holds at most ${MAX_COLS} columns.`
          : add.length ? `Added ${add.length} column${add.length === 1 ? "" : "s"}.` : "Every field is already a column.";
        if (dirty()) status += " Not saved yet.";
        return after(false);
      }
      if (d.field) {
        const cols = getAt(`${d.field}.columns`) || [];
        const i = cols.findIndex((c) => c.path === d.path);
        if (i >= 0) cols.splice(i, 1);
        else {
          const guess = guessFormat(d.path);
          cols.push({ path: d.path, label: d.path.split(".").pop().replace(/([a-z])([A-Z])/g, "$1 $2").replace(/_/g, " ").toUpperCase(), format: guess });
        }
        setAt(`${d.field}.columns`, cols);
        return after();
      }
      if (d.coladd) { const cols = getAt(`${d.coladd}.columns`) || []; cols.push({ path: "", label: "", format: "text" }); setAt(`${d.coladd}.columns`, cols); return after(); }
      if (d.colrm) { const parts = d.colrm.split("."), i = Number(parts.pop()), cols = getAt(`${parts.join(".")}.columns`); cols.splice(i, 1); return after(); }
      if (d.colmv) {
        const parts = d.colmv.split("."), dir = Number(parts.pop()), i = Number(parts.pop()), cols = getAt(`${parts.join(".")}.columns`), j = i + dir;
        if (j < 0 || j >= cols.length) return;
        [cols[i], cols[j]] = [cols[j], cols[i]];
        return after();
      }
      if (d.signin) {
        try {
          const r = await post("/api/pages/signin", { connection: d.signin });
          work.connections[d.signin].signin = r; saved.connections[d.signin].signin = r;
        } catch (err) { status = String(err.message || err); }
        render();
        pollSignIn(d.signin);
      }
    });
  }

  function refreshBar() {
    const bar = host && host.querySelector(".pgb-bar");
    if (!bar) return;
    const dd = dirty();
    bar.querySelector("[data-save]").disabled = !dd;
    bar.querySelector("[data-discard]").disabled = !dd;
    bar.querySelector(".pgb-status").textContent = status = dd ? "Not saved yet." : "";
  }

  async function pollSignIn(cid) {
    for (let i = 0; i < 200; i++) {
      await new Promise((r) => setTimeout(r, 3000));
      let r;
      try { r = await J.api("/api/pages/config"); } catch (_) { continue; }
      const c = r.connections[cid];
      if (!c) return;
      for (const k of SAVED_KEYS) { if (saved.connections[cid]) saved.connections[cid][k] = c[k]; if (work.connections[cid]) work.connections[cid][k] = c[k]; }
      render();
      if (!c.signin || c.signin.state !== "running") { delete catalogs[cid]; return; }
    }
  }

  async function save() {
    status = "Saving…"; refreshBar();
    try {
      const data = strip2(work);
      const r = await post("/api/pages/config", { data, secrets: newSecrets });
      if (r.ok === false || r.error) { status = r.error || "Not saved."; return render(); }
      await load();
      status = "Saved. The tabs update now.";
      window.dispatchEvent(new CustomEvent("jarvis:pages"));
    } catch (err) { status = `Not saved: ${err.message || err}`; }
    render();
  }

  J.pagesBuilder = {
    async render(el) {
      host = el;
      if (!work) { render(); try { await load(); } catch (err) { el.innerHTML = `<div class="cfg-empty">Couldn't load pages: ${esc(err.message || err)}</div>`; return; } }
      render();
    },
    dirty: () => !!work && dirty(),
  };
})();
