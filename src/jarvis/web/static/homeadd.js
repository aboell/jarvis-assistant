// HOME > + ADD DEVICES: find devices on the network (or at an address / in a range), pick the ones to add,
// name them, and save them into [[home.devices]]; plus the cloud accounts and what each needs.
(() => {
  const J = window.JARVIS;
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const NAME = J.name || "Jarvis";
  const link = (s) => (J.linkify || esc)(s);          // web addresses open in the browser
  const veil = $("homeadd"), body = $("ha-body"), msg = $("ha-msg"), addBtn = $("ha-add"), restartBtn = $("ha-restart");
  const KIND = { roku: "ROKU", androidtv: "GOOGLE TV", cast: "SPEAKER", bose: "BOSE", printer: "PRINTER", lutron: "LUTRON" };
  let found = [], accounts = [], busy = false, added = false;
  let networks = [], hint = "", rangeVal = "", hostVal = "";     // this PC's network(s); why a scan heard nothing
  let status = null;                      // {text, bad}: "Scanning…", then what that scan found (above the results)
  const pick = new Map();                 // index -> {on, name}

  async function post(path, data, seconds = 60) {
    const ctl = new AbortController(), timer = setTimeout(() => ctl.abort(), seconds * 1000);
    try {
      const r = await fetch(path, { method: "POST", signal: ctl.signal, body: JSON.stringify(data || {}),
        headers: { "X-Jarvis-Token": J.token, "Content-Type": "application/json" } });
      const text = await r.text();
      try { return JSON.parse(text); } catch { return { error: `${NAME} answered ${r.status}.` }; }
    } catch (e) {
      return { error: e.name === "AbortError" ? `No answer after ${seconds} s.` : `Couldn't reach ${NAME} (${e.message}).` };
    } finally { clearTimeout(timer); }
  }

  function render() {
    const addable = found.filter((f) => f.supported && !f.configured);
    const rows = found.map((f, i) => {
      const p = pick.get(i) || { on: false, name: f.name || "" };
      pick.set(i, p);
      const can = f.supported && !f.configured;
      const state = f.configured ? `<span class="ha-tag ok">ADDED</span>` : f.supported ? "" : `<span class="ha-tag">NOT SUPPORTED YET</span>`;
      return `<div class="ha-row ${can ? "" : "off"}">
        <input type="checkbox" data-on="${i}" ${p.on && can ? "checked" : ""} ${can ? "" : "disabled"} aria-label="Add">
        <div class="ha-what"><b>${esc(f.kind ? KIND[f.kind] : f.label)}</b><small>${esc(f.host)}${f.model ? " · " + esc(f.model) : ""}</small></div>
        ${can ? `<input class="cfg-in ha-name" data-name="${i}" value="${esc(p.name)}" placeholder="Name, e.g. Living Room TV" spellcheck="false">`
              : `<span class="ha-name-ro">${esc(f.name || "")}</span>`}
        ${state}</div>`;
    }).join("");
    body.innerHTML = `
      <p class="su-lead">Find what's on your network and choose what ${esc(NAME)} should control.</p>
      <div class="su-row"><button class="btn" id="ha-scan" ${busy ? "disabled" : ""}>SCAN THIS NETWORK</button>
        <span class="su-note">Listens a few seconds for devices announcing themselves (TVs, speakers, printers, Lutron).</span></div>
      <div class="su-row ha-more">
        <input class="cfg-in" id="ha-range" value="${esc(rangeVal)}" placeholder="Address range, e.g. 192.168.20.0/24" spellcheck="false"
          title="${networks.length ? esc("This PC's network: " + networks.join(", ")) : "A private range of up to 256 addresses"}">
        <button class="btn" id="ha-range-go" ${busy ? "disabled" : ""}>SCAN RANGE</button>
        <input class="cfg-in" id="ha-host" value="${esc(hostVal)}" placeholder="One address, e.g. 192.168.20.40" spellcheck="false">
        <button class="btn" id="ha-host-go" ${busy ? "disabled" : ""}>CHECK</button></div>
      <p class="su-note">Devices on a separate network (an IoT network behind your router) don't show up in a
        network scan: scan their address range or check an address instead.</p>
      ${status ? `<div class="ha-status${status.bad ? " bad" : ""}" role="status">${esc(status.text)}</div>` : ""}
      ${hint && !busy ? `<p class="su-note ha-hint">${esc(hint)}</p>` : ""}
      ${found.length ? `<div class="ha-list">${rows}</div>` : ""}
      ${found.length && !addable.length ? `<p class="su-note">Nothing new to add here.</p>` : ""}
      ${addable.some((f) => f.kind === "androidtv") ? `<p class="su-note">Google TVs need a one-time pairing after the restart: say "pair the &lt;name&gt;" and read out the code on the TV.</p>` : ""}
      ${addable.some((f) => f.kind === "lutron") ? `<p class="su-note">Lutron: after the restart say "pair the Lutron bridge", then press the button on the bridge; its lights, shades and fans appear by themselves.</p>` : ""}
      ${addable.some((f) => f.kind === "roku") ? `<p class="su-note">Rokus: on the TV set Settings &gt; System &gt; Advanced system settings &gt; Control by mobile apps &gt; Network access to Default, or ${esc(NAME)} can only read their status.</p>` : ""}
      ${accounts.length ? `<h4 class="ha-h">ACCOUNTS (CLOUD)</h4>
        <p class="su-note">Click what an account needs to go straight to its place in SETTINGS; CHECK there, then come back here.</p>
        <div class="ha-acc">${accounts.map((a, i) => `
        <div class="ha-acc-row"><div><b>${esc(a.title)}</b><small>${esc(a.what)}</small></div>
          ${a.configured
            ? `<span class="ha-acc-end">${a.checkable ? `<button class="cfg-link" data-check="${i}" title="Try it now with the saved settings">check</button>` : ""}
                 <button class="cfg-link" data-go="${i}" title="Open its settings">settings</button>
                 <span class="ha-tag ok">SUCCESSFULLY SET UP</span></span>`
            : `<div class="ha-go${a.state === "missing" ? "" : " warn"}" role="button" tabindex="0" data-go="${i}" title="Open SETTINGS at [${esc(a.section)}]">${
                a.state === "signin" ? `Set up, but not signed in yet${a.command ? `: run ${esc(a.command)}` : ""} <b>→ SIGN IN</b>`
                : a.state === "noaccess" ? `Can't reach it: ${link(a.problem)} <b>→ FIX</b>`
                : `Needs ${link(a.how)} <b>→ SET UP</b>`}</div>`}</div>`).join("")}</div>` : ""}`;
    body.querySelectorAll("[data-on]").forEach((c) => c.onchange = () => { pick.get(+c.dataset.on).on = c.checked; count(); });
    body.querySelectorAll("[data-name]").forEach((n) => n.oninput = () => {
      const p = pick.get(+n.dataset.name); p.name = n.value; if (n.value.trim()) { p.on = true; const c = body.querySelector(`[data-on="${n.dataset.name}"]`); if (c) c.checked = true; } count();
    });
    body.querySelectorAll("[data-go]").forEach((b) => b.onclick = b.onkeydown = (e) => {
      if (e.type === "keydown" && e.key !== "Enter" && e.key !== " ") return;
      if (e.target.closest("a[data-ext]")) return;          // a web address in the text: it opens in the browser
      e.preventDefault();
      const a = accounts[+b.dataset.go];
      if (!J.openSettings) return;
      veil.hidden = true;
      J.openSettings({ key: a.key, section: a.section, field: a.field, title: a.title, how: a.how, command: a.command });
    });
    body.querySelectorAll("[data-check]").forEach((b) => b.onclick = async () => {
      const a = accounts[+b.dataset.check];
      status = { text: `Checking ${a.title}…` }; render();
      const r = await post("/api/home/check", { key: a.key }, 70);
      if (r.accounts) accounts = r.accounts;
      status = { text: `${a.title}: ${r.message || r.error}`, bad: !r.ok }; render();
    });
    $("ha-scan").onclick = () => run({}, "Scanning this network: listening for devices…");
    $("ha-range").oninput = (e) => { rangeVal = e.target.value; };
    $("ha-host").oninput = (e) => { hostVal = e.target.value; };
    $("ha-range-go").onclick = () => { const r = $("ha-range").value.trim(); if (r) run({ range: r }, `Scanning ${r}… (up to a minute)`); };
    $("ha-host-go").onclick = () => { const h = $("ha-host").value.trim(); if (h) run({ host: h }, `Scanning ${h}…`); };
    count();
  }

  function chosen() {
    return found.map((f, i) => ({ f, p: pick.get(i) })).filter(({ f, p }) => p && p.on && f.supported && !f.configured);
  }
  function count() {
    const n = chosen().length;
    addBtn.disabled = !n || !!busy;
    addBtn.textContent = n ? `ADD ${n} DEVICE${n === 1 ? "" : "S"}` : "ADD SELECTED";
  }

  async function run(what, label) {
    const where = what.range || what.host || "This network";
    busy = label; hint = ""; msg.textContent = ""; status = { text: label }; render();
    const r = await post("/api/home/scan", what, what.range ? 120 : 45);
    busy = false;
    if (r.error) { status = { text: `${where}: ${r.error}`, bad: true }; render(); return; }
    // keep earlier results (e.g. a network scan plus a range), newest first, one per address and kind
    const key = (f) => `${f.host}|${f.kind || f.label}`;
    const old = found.filter((f) => !r.found.some((n) => key(n) === key(f)));
    found = [...r.found, ...old];
    pick.clear();
    accounts = r.accounts || accounts;
    networks = r.networks || networks;
    if (!rangeVal && networks.length) rangeVal = networks[0];      // ready to scan this PC's own network
    hint = r.hint || "";
    const fresh = r.found.filter((f) => f.supported && !f.configured).length;
    const n = r.found.length;
    status = { text: !n ? `${where}: nothing found there.`
      : fresh ? `${where}: ${fresh} new ${fresh === 1 ? "device" : "devices"} found${n > fresh ? ` (${n} in all)` : ""}.`
      : `${where}: ${n} found, nothing new (already added or not supported).` };
    render();
  }

  addBtn.onclick = async () => {
    const list = chosen();
    const missing = list.filter(({ p }) => !p.name.trim());
    if (missing.length) { msg.textContent = "Give each device a name first."; msg.className = "cfg-status bad"; return; }
    if (!confirm(`Add ${list.length} device${list.length === 1 ? "" : "s"} to config.toml?\n\n` +
      list.map(({ f, p }) => `• ${p.name.trim()} (${KIND[f.kind]}, ${f.host})`).join("\n"))) return;
    addBtn.disabled = true; msg.textContent = "Saving…"; msg.className = "cfg-status";
    const r = await post("/api/home/add", { devices: list.map(({ f, p }) => ({ name: p.name.trim(), kind: f.kind, host: f.host })) });
    if (r.error || r.ok === false) { msg.textContent = r.error || "Couldn't save."; msg.className = "cfg-status bad"; count(); return; }
    list.forEach(({ f }) => { f.configured = true; });
    added = added || r.added.length > 0;
    msg.className = "cfg-status good";
    msg.textContent = r.added.length ? `Added: ${r.added.join(", ")}. Restart ${NAME} to use them.` : r.message;
    restartBtn.hidden = !(added && r.can_restart);
    render();
  };
  restartBtn.onclick = async () => {
    if (!confirm(`Restart ${NAME} now? It'll be back in about half a minute, and this page reloads by itself.`)) return;
    try { await J.api("/api/restart", {}); msg.textContent = "RESTARTING… this page reloads when it's back."; } catch (e) { msg.textContent = `Couldn't restart (${e.message}).`; }
  };

  async function open(o = {}) {
    veil.hidden = false; msg.textContent = ""; restartBtn.hidden = !added;
    if (o.note) status = o.note;                    // back from SETTINGS: what its CHECK said
    if (o.refresh && accounts.length) {             // and the accounts as saved now
      render();
      const r = await post("/api/home/accounts", {}, 20);
      if (r.accounts) accounts = r.accounts;
      render();
      return;
    }
    if (!found.length && !busy) run({}, "Scanning this network: listening for devices…"); else render();
  }
  $("ha-close").onclick = () => { veil.hidden = true; };
  const btn = $("home-add");
  if (btn) btn.onclick = () => open();
  J.openHomeAdd = open;
})();
