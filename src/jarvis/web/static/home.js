// HOME screen: every home device Jarvis knows, grouped, with one-touch controls.
(() => {
  const J = window.JARVIS;
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const grid = $("home-grid"), net = $("home-net"), stamp = $("home-stamp"), alerts = $("home-alerts");
  let snap = null, loading = false, timer = null;

  const ICON = { light: "💡", switch: "💡", thermostat: "🌡", sensor: "❄", roku: "📺", androidtv: "📺", cast: "🔊",
    bose: "🔊", washer: "🧺", dryer: "🌀", dishwasher: "🍽", ge: "🍽", charger: "🔌", camera: "📷", plug: "⏻",
    printer: "🖨", purifier: "🌬", fence: "🐕", sprinkler: "💧" };
  const STATE = { on: "ON", off: "OFF", idle: "OK", alert: "ALERT", offline: "OFFLINE", noaccess: "NO ACCESS", unknown: "—" };

  // swatches for the Govee preset buttons (names match the Govee driver's colours)
  const SWATCH = { red: "#ff2a2a", orange: "#ff8000", yellow: "#ffd000", green: "#20e040", teal: "#00ffc0",
    cyan: "#00ffff", blue: "#2050ff", purple: "#8000ff", violet: "#8000ff", magenta: "#ff00ff", pink: "#ff60a0",
    white: "#ffffff", gold: "#ffb000", amber: "#ffa000", lime: "#80ff00", "warm white": "#ffc070",
    "cool white": "#dbe9ff", "neutral white": "#fff4e0" };
  const dots = (text) => {
    const t = String(text).toLowerCase();
    const names = (t.match(/warm white|cool white|neutral white|[a-z]+/g) || []).filter((w) => SWATCH[w]);
    return names.map((n) => `<i class="sw" style="background:${SWATCH[n]}"></i>`).join("");
  };

  function presets(it) {
    const p = it.presets;
    if (!p) return "";
    const b = (act, value, label) =>
      `<button class="hc-btn hp-btn" data-act="${act}" data-val="${esc(value)}" title="${esc(act)}: ${esc(value)}">${label}</button>`;
    const row = (title, list, act, withDots) => list && list.length
      ? `<div class="hp-sec"><span class="hp-lbl">${title}</span><div class="hc-row">${list
          .map((v) => b(act, v, (withDots ? dots(v) : "") + esc(String(v).toUpperCase()))).join("")}</div></div>` : "";
    return `<div class="hc-presets">${row("SCENES", p.scenes, "scene")}${row("PATTERNS", p.patterns, "pattern", true)}${row("COLORS", p.colors, "color", true)}${row("MUSIC", p.music, "music")}</div>`;
  }

  const active = () => document.getElementById("view-home").classList.contains("active");

  // fresh: re-read every device now; maxAge: accept the server's warm copy up to this many seconds old
  async function load(fresh, maxAge) {
    if (loading) return;
    loading = true;
    if (snap === null || fresh) stamp.textContent = "UPDATING…";
    try {
      const q = fresh ? "?fresh=1" : maxAge != null ? `?max_age=${maxAge}` : "";
      snap = await J.api(`/api/home${q}`);
      render();
      if (snap.pending) setTimeout(() => load(false), 3000);   // Jarvis still starting: try again
    } catch (e) {
      if (snap === null) stamp.textContent = `COULDN'T REACH ${(J.name || "Jarvis").toUpperCase()}`;
    } finally { loading = false; }
  }

  // "JUST NOW" / "3 MIN AGO" / "2 H 5 MIN AGO" (the clock time is in the tooltip)
  function ago(at) {
    if (!at) return "";
    const s = Math.max(0, Date.now() / 1000 - at);
    return s < 45 ? "JUST NOW" : s < 3600 ? `${Math.round(s / 60)} MIN AGO`
      : s < 86400 ? `${Math.floor(s / 3600)} H ${Math.round((s % 3600) / 60)} MIN AGO` : `${Math.floor(s / 86400)} D AGO`;
  }
  const clock = (at) => new Date(at * 1000).toLocaleString([], { weekday: "short", hour: "numeric", minute: "2-digit", second: "2-digit" });
  function footer(it) {
    const span = (lbl, at, tip) =>
      `<span class="hc-at" data-at="${at}" data-lbl="${lbl}" title="${tip} ${esc(clock(at))}">${lbl} ${ago(at)}</span>`;
    const rows = [];
    if (it.reported) rows.push(span("REPORTED", it.reported, "Last reading from the sensor:"));
    if (it.at) rows.push(span("CHECKED", it.at, `${J.name || "Jarvis"} read this status:`));
    if (it.access) {                       // a service that won't let Jarvis in: is the network fine, at least?
      const net = it.access.network === true ? '<b class="ok">✓</b>' : it.access.network === false ? '<b class="no">✗</b>' : "?";
      rows.unshift(`<span class="hc-access" title="Network: did the service answer? Access: did it let ${esc(J.name || "Jarvis")} in?">NETWORK ${net} · ACCESS <b class="no">✗</b></span>`);
    }
    return rows.length ? `<div class="hc-foot">${rows.join("")}</div>` : "";
  }
  const reage = () => document.querySelectorAll("#home-grid .hc-at").forEach((el) => {
    el.textContent = `${el.dataset.lbl} ${ago(Number(el.dataset.at))}`;
  });

  // ---------------------------------------------------------------- controls per kind
  function controls(it) {
    const b = (act, label, value = "", cls = "") =>
      `<button class="hc-btn ${cls}" data-act="${act}" data-val="${esc(value)}" title="${esc(act)} ${esc(value)}">${label}</button>`;
    const on = it.state === "on";
    switch (it.kind) {
      case "light":
        return `<div class="hc-row">${b(on ? "off" : "on", on ? "TURN OFF" : "TURN ON", "", on ? "lit" : "")}</div>
          <input class="hc-slider" type="range" min="0" max="100" step="5" value="${it.level ?? 0}" data-act="level" aria-label="Brightness">${presets(it)}`;
      case "switch": case "plug":
        return `<div class="hc-row">${b(on ? "off" : "on", on ? "TURN OFF" : "TURN ON", "", on ? "lit" : "")}</div>`;
      case "roku": case "androidtv":
        return `<div class="hc-row">${b("on", "ON")}${b("off", "OFF")}${b("volume", "VOL −", "down 2")}${b("volume", "VOL +", "up 2")}${b("mute", "MUTE")}</div>`;
      case "cast": case "bose":
        return `<div class="hc-row">${b("play", "▶")}${b("pause", "❚❚")}${b("mute", "MUTE")}${it.kind === "bose" ? b(on ? "off" : "on", on ? "OFF" : "ON") : ""}</div>
          <input class="hc-slider" type="range" min="0" max="100" step="5" value="${it.level ?? 0}" data-act="volume" aria-label="Volume">`;
      case "thermostat":
        return `<div class="hc-row">${b("level", "− 1°", "down 1")}${b("level", "+ 1°", "up 1")}${b("mode", "HEAT", "heat")}${b("mode", "COOL", "cool")}${b("eco", "ECO", "on")}${b("off", "OFF")}</div>`;
      case "purifier":
        return `<div class="hc-row">${b(on ? "off" : "on", on ? "TURN OFF" : "TURN ON", "", on ? "lit" : "")}${b("mode", "AUTO", "auto")}${b("mode", "NIGHT", "night")}</div>
          <input class="hc-slider" type="range" min="0" max="100" step="5" value="${it.level ?? 0}" data-act="fan" aria-label="Fan speed">`;
      case "sprinkler":
        return `<div class="hc-row">${on ? b("stop", "STOP WATERING", "", "lit") : ""}${b("rain_delay", "RAIN DELAY 24H", "24")}${b("rain_delay", "48H", "48")}${b("rain_delay", "CANCEL DELAY", "cancel")}</div>`;
      case "charger":
        return `<div class="hc-row">${b("start", "START CHARGING")}${b("stop", "STOP")}</div>`;
      case "camera":
        return `<div class="hc-row">${b("snapshot", "SHOW PICTURE")}</div><div class="hc-pic"></div>`;
      default:
        return "";
    }
  }

  // printer: one line per ink, name and level side by side, with a bar in the ink's colour
  const INK = { black: "#c8d2dc", cyan: "#00d8ff", magenta: "#ff3ec8", yellow: "#ffd400", "photo black": "#9aa4ae",
    "tri-color": "linear-gradient(90deg,#00d8ff,#ff3ec8,#ffd400)", color: "linear-gradient(90deg,#00d8ff,#ff3ec8,#ffd400)" };
  function supplies(it) {
    if (!it.supplies) return "";
    return `<div class="hc-ink">${it.supplies.map((s) => {
      const key = s.name.toLowerCase(), low = s.pct <= 15;
      return `<div class="ink-row${low ? " low" : ""}"><span class="ink-name">${esc(s.name.toUpperCase())}</span>
        <span class="ink-bar"><i style="width:${Math.max(2, Math.min(100, s.pct))}%;background:${INK[key] || "var(--cyan)"}"></i></span>
        <span class="ink-pct">${s.pct}%</span></div>`;
    }).join("")}</div>`;
  }

  function card(it) {
    const hum = it.humidity != null ? `<span class="hc-sep">/</span><span class="hc-hum">${Math.round(it.humidity)}%</span>` : "";
    const big = it.temp != null ? `<div class="hc-big">${Math.round(it.temp)}°${hum}</div>` : "";
    return `<div class="hcard st-${it.state}${it.wide ? " wide" : ""}" data-name="${esc(it.name)}">
      <div class="hc-head"><span class="hc-ico">${ICON[it.kind] || "•"}</span><span class="hc-name">${esc(it.name)}</span>
        <span class="hc-state">${STATE[it.state] || "—"}</span><button class="hc-hist" title="History and graphs" aria-label="History">📈</button></div>
      ${big}<div class="hc-text">${esc(it.supplies ? it.summary : it.text)}</div>${supplies(it)}${it.state === "noaccess" ? "" : controls(it)}${footer(it)}</div>`;
  }

  // as many 360 px columns as fit (the HOME view may be hidden: then use the window's width)
  function columns() {
    const w = grid.clientWidth || (document.documentElement.clientWidth - 40);
    return Math.max(1, Math.floor((w + 14) / (360 + 14)));
  }
  let lastCols = 0;
  window.addEventListener("resize", () => {
    const n = columns();
    if (n !== lastCols && snap && !snap.pending) { lastCols = n; render(); }
  });

  // switches and access points as chips beside the internet status
  function infra(inf) {
    if (!inf) return "";
    const sw = (inf.switches || []).map((s) => `<span class="hx ${s.up ? "ok" : "bad"}" title="${esc(s.model)} · PoE ${s.poe_w} W${s.poe_budget ? " of " + s.poe_budget + " W" : ""}">
        <i class="hx-k">SW</i> ${esc(s.name)} <b>${s.up ? `${s.ports_up}/${s.ports} PORTS` : "DOWN"}</b>${s.up && s.poe_w ? ` <em>PoE ${s.poe_w} W</em>` : ""}</span>`);
    const ap = (inf.aps || []).map((a) => {
      const tip = (a.radios || []).map((r) => `${r.band} ch ${r.channel}: ${r.clients} clients, ${r.util}% busy`).join(" · ")
        + (a.cpu != null ? ` · CPU ${a.cpu}%` : "") + (a.mem != null ? ` · memory ${a.mem}%` : "");
      const busy = Math.max(0, ...(a.radios || []).map((r) => r.util || 0));
      return `<span class="hx ${a.up ? (busy >= 70 ? "warn" : "ok") : "bad"}" title="${esc(a.model)} · ${esc(tip)}">
        <i class="hx-k">AP</i> ${esc(a.name)} <b>${a.up ? `${a.clients} CLIENTS` : "DOWN"}</b>${a.up && a.radios.length ? ` <em>${busy}% BUSY</em>` : ""}</span>`;
    });
    return sw.length + ap.length ? `<span class="hx-sep"></span>${sw.join("")}${ap.join("")}` : "";
  }

  function render() {
    if (!snap) return;
    if (snap.pending) { grid.innerHTML = `<div class="home-wait">${esc(J.name || "Jarvis")} is still starting…</div>`; return; }
    const n = snap.network;
    if (n) {
      const ppl = (n.people || []).map((p) => `<span class="hp ${p.home ? "in" : "out"}">${esc(p.name)} ${p.home ? "HOME" : "AWAY"}</span>`).join("");
      net.innerHTML = `<span class="dot ${n.up ? "ok" : n.up === false ? "bad" : "warn"}"></span>
        <b>INTERNET ${n.up ? "UP" : n.up === false ? "DOWN" : "?"}</b>
        ${n.down != null ? `<span class="hn">↓ ${n.down} Mbps</span><span class="hn">↑ ${n.upload} Mbps</span>` : ""}${ppl}${infra(n.infra)}`;
    } else net.innerHTML = "";
    alerts.innerHTML = (snap.alerts || []).map((a) => `<div class="ha">⚠ ${esc(a)}</div>`).join("");
    // Columns that stack: group i goes to column i % n (same left-to-right order as before), and each group
    // sits right under the one above it instead of waiting for the tallest group in the row.
    const panel = (g) => `<div class="panel hgroup" data-group="${g.id}">
        <h2>${esc(g.title)}<span class="tag">${g.items.length}</span></h2>
        <div class="hcards">${g.items.map(card).join("")}</div></div>`;
    const ncol = columns();
    lastCols = ncol;
    const cols = Array.from({ length: ncol }, () => []);
    snap.groups.forEach((g, i) => cols[i % ncol].push(panel(g)));
    grid.style.setProperty("--home-cols", ncol);
    grid.innerHTML = snap.groups.length
      ? cols.map((c) => `<div class="hcol">${c.join("")}</div>`).join("")
      : `<div class="home-wait">No home devices are set up yet.</div>`;
    stamp.textContent = `UPDATED ${new Date(snap.at * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit", second: "2-digit" })}`;
  }

  // ---------------------------------------------------------------- actions
  async function act(cardEl, action, value) {
    const name = cardEl.dataset.name;
    cardEl.classList.add("busy");
    try {
      if (action === "snapshot") {
        const pic = cardEl.querySelector(".hc-pic");
        pic.innerHTML = `<div class="home-wait">FETCHING PICTURE…</div>`;
        const img = new Image();
        img.onload = () => { pic.innerHTML = ""; pic.appendChild(img); };
        img.onerror = () => { pic.innerHTML = `<div class="home-wait">No picture (the camera may be asleep).</div>`; };
        img.src = `/api/home/camera?name=${encodeURIComponent(name)}&token=${encodeURIComponent(J.token)}&t=${Date.now()}`;
        return;
      }
      const r = await J.api("/api/home/control", { name, action, value });
      if (r.item) {
        for (const g of snap.groups) g.items = g.items.map((i) => (i.name === name ? r.item : i));
        const fresh = document.createElement("div");
        fresh.innerHTML = card(r.item);
        cardEl.replaceWith(fresh.firstElementChild);
      }
      if (r.text && J.toast && !/^(ok|turned|volume|already)/i.test(r.text)) J.toast(`${name}: ${r.text}`);
    } catch (e) {
      if (J.toast) J.toast(`${name}: that didn't work`);
    } finally { cardEl.classList.remove("busy"); }
  }

  grid.addEventListener("click", (e) => {
    const h = e.target.closest(".hc-hist");
    if (h && J.homeHistory) return J.homeHistory(h.closest(".hcard").dataset.name);
    const btn = e.target.closest(".hc-btn");
    if (btn) act(btn.closest(".hcard"), btn.dataset.act, btn.dataset.val);
  });
  grid.addEventListener("change", (e) => {
    const sl = e.target.closest(".hc-slider");
    if (sl) act(sl.closest(".hcard"), sl.dataset.act, sl.value);
  });
  $("home-refresh").addEventListener("click", () => load(true));
  net.title = "Internet, Wi-Fi and who's home: click for history";
  net.addEventListener("click", () => J.homeHistory && J.homeHistory("@network", "Network"));

  // Prepopulate like FILESYSTEM: fetch the server's warm snapshot when the HUD loads and keep it current in the
  // background, so opening HOME shows everything at once. While HOME is open, refresh every 30 s.
  setTimeout(() => load(false), 1500);
  setInterval(() => { if (!active()) load(false); }, 120000);
  setInterval(reage, 30000);
  window.addEventListener("jarvis:view", (e) => {
    clearInterval(timer);
    if (e.detail === "home") {
      if (snap && !snap.pending) { render(); reage(); }        // instant: what we already have
      load(false, 45);                                          // then anything newer than 45 s
      timer = setInterval(() => active() && load(false, 30), 30000);
    }
  });
  J.homeShow = () => {
    const tab = document.querySelector('.tab[data-view="home"]');
    if (!active()) tab.click(); else load(true);
  };
})();
