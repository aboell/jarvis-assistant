/* Jarvis HUD — core view. Talks to the local Jarvis process only. */
(() => {
  "use strict";
  const J = window.JARVIS;
  const $ = (id) => document.getElementById(id);

  // ------------------------------------------------------------------ API
  async function api(path, body) {
    const opt = { headers: { "X-Jarvis-Token": J.token } };
    if (body !== undefined) {
      opt.method = "POST";
      opt.headers["Content-Type"] = "application/json";
      opt.body = JSON.stringify(body);
    }
    const r = await fetch(path, opt);
    if (!r.ok) throw new Error(`${path}: ${r.status}`);
    return r.json();
  }
  J.api = api;

  // ------------------------------------------------------------------ helpers
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  function md(text) {
    // tiny, safe Markdown: escape first, then bold / code / bullet lists
    let h = esc(text).trim();
    h = h.replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>").replace(/`([^`]+)`/g, "<code>$1</code>");
    const lines = h.split("\n");
    let out = [], inList = false;
    for (const ln of lines) {
      const m = ln.match(/^\s*(?:[-*•]|\d+\.)\s+(.*)$/);
      if (m) { if (!inList) { out.push("<ul>"); inList = true; } out.push(`<li>${m[1]}</li>`); }
      else { if (inList) { out.push("</ul>"); inList = false; } out.push(ln); }
    }
    if (inList) out.push("</ul>");
    return out.join("\n").replace(/<\/li>\n/g, "</li>").replace(/<ul>\n/g, "<ul>").replace(/\n<ul>/g, "<ul>").replace(/<\/ul>\n/g, "</ul>");
  }
  const fmtBytes = (n) => {
    if (n == null) return "–";
    const u = ["B", "KB", "MB", "GB", "TB"]; let i = 0;
    while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
    return `${n.toFixed(n >= 100 || i === 0 ? 0 : 1)} ${u[i]}`;
  };
  J.fmtBytes = fmtBytes; J.esc = esc;

  // web addresses in help text ("a token from connect-pat.lgthinq.com"): links that open in the default
  // browser, in a new tab (POST /api/open_url). Not inside e-mail addresses; example.com etc. stay text.
  const WEB_RX = /(?<![@\w./-])((?:https?:\/\/)?(?:[a-z0-9-]+\.)+(?:com|net|org|io|dev|ai|app|co|us|gov|edu|tv|me)(?![a-z0-9-])(?::\d+)?(?:\/[^\s<>"')\]]*)?)/gi;
  J.linkify = (text) => esc(text).replace(WEB_RX, (m) => {
    let tail = "";
    while (/[.,;:!?]$/.test(m)) { tail = m.slice(-1) + tail; m = m.slice(0, -1); }
    const href = /^https?:/i.test(m) ? m : `https://${m}`;
    const host = href.replace(/^https?:\/\//i, "").split(/[/:]/)[0].toLowerCase();
    if (/(^|\.)example\.(com|net|org)$/.test(host)) return m + tail;
    return `<a class="ext" href="${href}" data-ext target="_blank" rel="noopener" title="Open in your browser">${m}</a>${tail}`;
  });
  document.addEventListener("click", async (e) => {
    const a = e.target.closest && e.target.closest("a[data-ext]");
    if (!a) return;
    e.preventDefault();
    try {
      const r = await api("/api/open_url", { url: a.href });
      if (!r.ok) throw new Error(r.error || "not opened");
    } catch { window.open(a.href, "_blank", "noopener"); }
  });
  const timeStr = (t) => new Date(t * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });

  // ------------------------------------------------------------------ tabs
  function bindTab(b) {
    b.addEventListener("click", () => {
      document.querySelectorAll(".tab").forEach((x) => x.classList.toggle("active", x === b));
      document.querySelectorAll(".view").forEach((v) => v.classList.toggle("active", v.id === `view-${b.dataset.view}`));
      try { sessionStorage.setItem("jarvis-view", b.dataset.view); } catch (_) {}   // the same tab after a reload
      window.dispatchEvent(new CustomEvent("jarvis:view", { detail: b.dataset.view }));
    });
  }
  document.querySelectorAll(".tab").forEach(bindTab);
  J.bindTab = bindTab;                            // tabs added later: custom pages (pages.js)
  function restoreView() {
    let v = null;
    try { v = sessionStorage.getItem("jarvis-view"); } catch (_) {}
    const b = v && document.querySelector(`.tab[data-view="${v}"]`);
    if (b && !b.classList.contains("active")) b.click();
  }
  setTimeout(restoreView, 0);
  J.restoreView = restoreView;
  $("brand-name").textContent = (J.name || "JARVIS").toUpperCase();
  const NAME = J.name || "Jarvis";                // the assistant's name, for text shown here

  // ------------------------------------------------------------------ clock
  function tick() {
    const d = new Date();
    $("clock").innerHTML = `${d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}<small>${d.toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" }).toUpperCase()}</small>`;
  }
  tick(); setInterval(tick, 1000 * 10);

  // ------------------------------------------------------------------ header: one line, always
  // When the tabs and the right side don't both fit, the tabs move left (the grid) and the header tightens a step
  // at a time (hdr-1: smaller gaps, the date under the time; hdr-2: no subtitle, button marks only; hdr-3: the
  // weather's first line only; hdr-4: no weather) until it fits. Re-checked when the window or anything in the header changes size.
  (function fitHeader() {
    const hdr = document.querySelector("header");
    if (!hdr) return;
    const STEPS = ["hdr-1", "hdr-2", "hdr-3", "hdr-4"];
    let queued = false;
    const fit = () => {
      queued = false;
      hdr.classList.remove(...STEPS);
      for (const s of STEPS) {
        if (hdr.scrollWidth <= hdr.clientWidth + 1) break;
        hdr.classList.add(s);
      }
    };
    const soon = () => { if (!queued) { queued = true; requestAnimationFrame(fit); } };
    window.addEventListener("resize", soon);
    if (window.ResizeObserver) {
      const ro = new ResizeObserver(soon);
      for (const el of hdr.querySelectorAll(".brand, .tabs, .header-right")) ro.observe(el);
    }
    document.fonts && document.fonts.ready.then(soon);
    soon();
  })();

  // ------------------------------------------------------------------ state + reactor
  const STATE_COLORS = {
    idle: [53, 227, 255], listening: [142, 241, 255], thinking: [255, 181, 71],
    speaking: [61, 255, 176], error: [255, 84, 104], offline: [90, 110, 130],
  };
  const STATE_WORDS = { idle: "STANDING BY", listening: "LISTENING", thinking: "PROCESSING", speaking: "SPEAKING", error: "FAULT", offline: "OFFLINE" };
  const S = { status: "offline", detail: "", mic: 0, spk: 0, color: [90, 110, 130], energy: 0 };

  function setState(status, detail) {
    S.status = STATE_COLORS[status] ? status : "idle";
    S.detail = detail || "";
    $("state-label").textContent = STATE_WORDS[S.status] || S.status.toUpperCase();
    const c = STATE_COLORS[S.status];
    document.documentElement.style.setProperty("--accent", `rgb(${c.join(",")})`);
    const showDetail = S.status === "thinking" || S.status === "idle" || S.status === "error";
    $("state-detail").textContent = showDetail ? S.detail : "";
    $("talk").classList.toggle("live", S.status === "listening");
    $("stop").hidden = !(S.status === "speaking" || S.status === "thinking");
    $("hdr-stop").classList.toggle("busy", S.status === "speaking" || S.status === "thinking" || S.status === "listening");
    $("mini-state").textContent = STATE_WORDS[S.status] || S.status.toUpperCase();
    $("mini-stop").hidden = $("stop").hidden;
  }

  const cv = $("reactor"), ctx = cv.getContext("2d");
  let W = 0, H = 0, DPR = 1;
  function resize() {
    DPR = Math.min(window.devicePixelRatio || 1, 2);
    const r = cv.getBoundingClientRect();
    W = r.width; H = r.height;
    cv.width = Math.round(W * DPR); cv.height = Math.round(H * DPR);
    ctx.setTransform(DPR, 0, 0, DPR, 0, 0);
  }
  window.addEventListener("resize", resize);
  new ResizeObserver(resize).observe(cv);

  const BARS = 96;
  const barSeed = Array.from({ length: BARS }, () => Math.random());
  const barVal = new Float32Array(BARS);
  const lerp = (a, b, t) => a + (b - a) * t;
  const rgba = (c, a) => `rgba(${c[0] | 0},${c[1] | 0},${c[2] | 0},${a})`;
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  // Core style: the energy orb (default) or the original ring HUD (?core=rings)
  const CORE = new URLSearchParams(location.search).get("core") === "rings" ? "rings" : "orb";
  const orb = window.JarvisOrb ? new window.JarvisOrb() : null;
  J.orb = orb;

  function audioLevel() {
    if (S.status === "listening") return Math.min(1, S.mic * 9);
    if (S.status === "speaking") return Math.min(1, S.spk * 7);
    if (S.status === "thinking") return 0.25;
    if (S.status === "idle") return Math.min(1, S.mic * 5) * 0.5;
    return 0;
  }

  // small voice orb on the FILESYSTEM view (state only, no transcript)
  const mcv = $("mini-orb"), mctx = mcv.getContext("2d");
  const miniOrb = window.JarvisOrb ? new window.JarvisOrb(30) : null;
  let MW = 0, MH = 0;
  function miniResize() {
    const d = Math.min(window.devicePixelRatio || 1, 2), r = mcv.getBoundingClientRect();
    MW = r.width; MH = r.height;
    mcv.width = Math.round(MW * d); mcv.height = Math.round(MH * d);
    mctx.setTransform(d, 0, 0, d, 0, 0);
  }
  new ResizeObserver(miniResize).observe(mcv);
  function drawMini(ts) {
    if (miniOrb && MW > 0 && $("view-fs").classList.contains("active")) {
      mctx.clearRect(0, 0, MW, MH);
      miniOrb.draw(mctx, MW / 2, MH / 2, Math.min(MW, MH) * 0.34, S.status, audioLevel(), ts, reduceMotion);
    }
    requestAnimationFrame(drawMini);
  }
  requestAnimationFrame(drawMini);

  function draw(ts) {
    if (CORE === "orb" && orb) {
      ctx.clearRect(0, 0, W, H);
      const focus = document.body.classList.contains("focus");
      const R = Math.max(60, Math.min(W * (focus ? 0.17 : 0.2), H * (focus ? 0.21 : 0.2)));
      orb.draw(ctx, W / 2, H * 0.4, R, S.status, audioLevel(), ts, reduceMotion);
      requestAnimationFrame(draw);
      return;
    }
    const t = ts / 1000;
    const target = STATE_COLORS[S.status];
    S.color = S.color.map((v, i) => lerp(v, target[i], 0.08));
    const col = S.color;
    // audio energy driving the bars
    const level = audioLevel();
    S.energy = lerp(S.energy, level, 0.25);

    ctx.clearRect(0, 0, W, H);
    const cx = W / 2, cy = H * 0.41;
    // keep the outer tick ring (≈1.5R) clear of the readout below the core
    const R = Math.max(60, Math.min(W * 0.3, H * 0.255));
    const spin = reduceMotion ? 0 : t;
    const speed = S.status === "thinking" ? 3.2 : S.status === "listening" ? 1.6 : 1;

    // ambient glow
    const g = ctx.createRadialGradient(cx, cy, R * 0.1, cx, cy, R * 1.9);
    g.addColorStop(0, rgba(col, 0.16 + S.energy * 0.15));
    g.addColorStop(0.5, rgba(col, 0.04));
    g.addColorStop(1, rgba(col, 0));
    ctx.fillStyle = g; ctx.fillRect(0, 0, W, H);

    ctx.save(); ctx.translate(cx, cy);

    // outer tick ring
    ctx.save(); ctx.rotate(spin * 0.05 * speed);
    for (let i = 0; i < 180; i++) {
      const a = (i / 180) * Math.PI * 2;
      const long = i % 15 === 0, mid = i % 5 === 0;
      const r1 = R * 1.34, r2 = r1 + (long ? 14 : mid ? 8 : 4);
      ctx.strokeStyle = rgba(col, long ? 0.75 : mid ? 0.4 : 0.2);
      ctx.lineWidth = long ? 2 : 1;
      ctx.beginPath(); ctx.moveTo(Math.cos(a) * r1, Math.sin(a) * r1); ctx.lineTo(Math.cos(a) * r2, Math.sin(a) * r2); ctx.stroke();
    }
    ctx.restore();

    // radial audio bars
    for (let i = 0; i < BARS; i++) {
      const a = (i / BARS) * Math.PI * 2 - Math.PI / 2;
      const wob = 0.5 + 0.5 * Math.sin(t * (2 + barSeed[i] * 4) + i * 0.7);
      let v;
      if (S.status === "thinking") v = 0.15 + 0.6 * Math.max(0, Math.sin(a * 2 - t * 5)) ** 3;
      else v = 0.06 + S.energy * (0.35 + 0.65 * wob) * (0.6 + 0.4 * barSeed[i]);
      barVal[i] = lerp(barVal[i], v, 0.35);
      const r1 = R * 1.1, r2 = r1 + barVal[i] * R * 0.36;
      ctx.strokeStyle = rgba(col, 0.25 + barVal[i] * 0.75);
      ctx.lineWidth = Math.max(2, (R * Math.PI * 2) / BARS * 0.45);
      ctx.beginPath(); ctx.moveTo(Math.cos(a) * r1, Math.sin(a) * r1); ctx.lineTo(Math.cos(a) * r2, Math.sin(a) * r2); ctx.stroke();
    }

    // segmented arcs (counter-rotating)
    const seg = (radius, count, gap, width, rot, alpha) => {
      ctx.save(); ctx.rotate(rot);
      ctx.strokeStyle = rgba(col, alpha); ctx.lineWidth = width; ctx.lineCap = "butt";
      for (let i = 0; i < count; i++) {
        const a0 = (i / count) * Math.PI * 2, a1 = a0 + (Math.PI * 2) / count - gap;
        ctx.beginPath(); ctx.arc(0, 0, radius, a0, a1); ctx.stroke();
      }
      ctx.restore();
    };
    seg(R * 1.0, 3, 0.35, 3, -spin * 0.4 * speed, 0.85);
    seg(R * 0.9, 24, 0.06, 6, spin * 0.25 * speed, 0.35);
    seg(R * 0.78, 8, 0.25, 2, -spin * 0.6 * speed, 0.6);

    // thinking sweep
    if (S.status === "thinking") {
      ctx.save(); ctx.rotate(spin * 4);
      ctx.strokeStyle = rgba(col, 0.95); ctx.lineWidth = 4;
      ctx.beginPath(); ctx.arc(0, 0, R * 1.18, 0, Math.PI * 0.45); ctx.stroke();
      ctx.restore();
    }
    // listening pulse rings
    if (S.status === "listening" && !reduceMotion) {
      for (let k = 0; k < 3; k++) {
        const p = ((t * 0.8 + k / 3) % 1);
        ctx.strokeStyle = rgba(col, 0.5 * (1 - p)); ctx.lineWidth = 2;
        ctx.beginPath(); ctx.arc(0, 0, R * (0.6 + p * 0.9), 0, Math.PI * 2); ctx.stroke();
      }
    }

    // inner hex lattice
    ctx.save(); ctx.rotate(spin * 0.1);
    ctx.strokeStyle = rgba(col, 0.28); ctx.lineWidth = 1;
    for (let ring = 1; ring <= 2; ring++) {
      const rr = R * (0.32 + ring * 0.13);
      ctx.beginPath();
      for (let i = 0; i <= 6; i++) { const a = (i / 6) * Math.PI * 2; ctx[i ? "lineTo" : "moveTo"](Math.cos(a) * rr, Math.sin(a) * rr); }
      ctx.stroke();
    }
    ctx.restore();

    // core
    const breath = reduceMotion ? 0.5 : 0.5 + 0.5 * Math.sin(t * (S.status === "idle" ? 1.2 : 3));
    const coreR = R * (0.3 + S.energy * 0.06 + breath * 0.015);
    const cg = ctx.createRadialGradient(0, 0, 0, 0, 0, coreR);
    cg.addColorStop(0, "rgba(255,255,255,0.95)");
    cg.addColorStop(0.25, rgba(col, 0.9));
    cg.addColorStop(0.7, rgba(col, 0.25));
    cg.addColorStop(1, rgba(col, 0));
    ctx.fillStyle = cg; ctx.beginPath(); ctx.arc(0, 0, coreR, 0, Math.PI * 2); ctx.fill();
    ctx.strokeStyle = rgba(col, 0.9); ctx.lineWidth = 2;
    ctx.beginPath(); ctx.arc(0, 0, R * 0.36, 0, Math.PI * 2); ctx.stroke();
    ctx.restore();

    requestAnimationFrame(draw);
  }
  requestAnimationFrame((ts) => { resize(); draw(ts); });

  // ------------------------------------------------------------------ comms log
  const log = $("log");
  let pending = null, captionTimer = null;
  function scrollLog() { log.scrollTop = log.scrollHeight; }
  function addMsg(kind, text, meta = {}) {
    const el = document.createElement("div");
    el.className = `msg ${kind}`;
    const t = meta.t ? timeStr(meta.t) : timeStr(Date.now() / 1000);
    let who = { user: meta.source === "web" ? "YOU · TYPED" : meta.source === "car" ? "YOU · CAR" : "YOU", assistant: (J.name || "JARVIS").toUpperCase(), notice: "SYSTEM", reminder: "REMINDER" }[kind] || kind.toUpperCase();
    let chip = "";
    if (kind === "assistant" && meta.backend) {
      const tag = { fallback: ["local", "LOCAL"], claude: ["claude", "CLAUDE"], chatgpt: ["claude", "CHATGPT"], remote_jarvis: ["claude", "REMOTE JARVIS"], system: ["", "ROUTING"] }[meta.backend] || ["", "SERVER"];
      chip = `<span class="chip ${tag[0]}">${tag[1]}${meta.seconds ? " · " + meta.seconds + "s" : ""}</span>`;
    }
    el.innerHTML = `<div class="who">${who}<span>${t}</span>${chip}</div><div class="body">${kind === "assistant" ? md(text) : esc(text)}</div>`;
    log.appendChild(el);
    $("log-count").textContent = `${log.querySelectorAll(".msg").length} ENTRIES`;
    scrollLog();
    return el;
  }
  function addTool(ev) {
    const el = document.createElement("div");
    el.className = "msg";
    let args = ev.args;
    try { args = JSON.stringify(JSON.parse(ev.args)); } catch (_) {}
    el.innerHTML = `<div class="tool" title="Click for result"><b>⟶ ${esc(ev.name)}</b>(${esc(args === "{}" ? "" : args)})<pre>${esc(ev.result)}</pre></div>`;
    el.firstChild.addEventListener("click", () => el.firstChild.classList.toggle("open"));
    if (pending) log.insertBefore(el, pending); else log.appendChild(el);
    scrollLog();
  }
  function setCaption(text) {
    clearInterval(sayAnim);
    $("caption").textContent = text;
    clearTimeout(captionTimer);
    captionTimer = setTimeout(() => { if (S.status === "idle") $("caption").textContent = ""; }, 15000);
  }

  // Captions that follow the voice: when spoken replies are on, the caption shows the piece
  // Jarvis is saying right now ("say" events arrive as each one starts playing) and lights
  // its words up in step with the audio. With speech off, the caption shows the text as written.
  let sayAnim = 0;
  const followVoice = () => !!(settings.speak && settings.voice_available);
  function sayCaption(text, seconds) {
    clearInterval(sayAnim);
    clearTimeout(captionTimer);
    const cap = $("caption");
    const words = text.split(/\s+/).filter(Boolean);
    cap.innerHTML = words.map((w) => `<span class="w">${esc(w)}</span>`).join(" ");
    const spans = [...cap.querySelectorAll(".w")];
    // where each word ends, as a share of the clip: by length, plus a beat after punctuation
    const weight = words.map((w) => w.length + 1 + (/[,;:]$/.test(w) ? 4 : /[.!?]$/.test(w) ? 6 : 0));
    const total = weight.reduce((a, b) => a + b, 0) || 1;
    let acc = 0;
    const ends = weight.map((x) => (acc += x) / total);
    const t0 = performance.now(), dur = Math.max(0.3, seconds) * 1000;
    const step = () => {
      const p = (performance.now() - t0) / dur;
      spans.forEach((s, i) => {
        const start = i ? ends[i - 1] : 0;
        s.classList.toggle("on", p >= start);
        s.classList.toggle("now", p >= start && p < ends[i]);
      });
      if (p >= 1) {
        clearInterval(sayAnim);
        captionTimer = setTimeout(() => { if (S.status === "idle") cap.textContent = ""; }, 15000);
      }
    };
    // a plain timer (not animation frames, which stop in background tabs and some browsers)
    step();
    sayAnim = setInterval(step, 50);
  }

  // ------------------------------------------------------------------ settings & backends
  let settings = { mode: "auto", mic: false, speak: false, voice_available: false };
  function renderSettings() {
    document.querySelectorAll("#mode-seg button").forEach((b) => {
      b.classList.toggle("on", b.dataset.mode === settings.mode);
      if (b.dataset.mode === "claude") b.disabled = !settings.claude_available;
      if (b.dataset.mode === "chatgpt") b.hidden = !settings.chatgpt_available;    // shown only when enabled
      if (b.dataset.mode === "remote_jarvis") b.hidden = !settings.remote_jarvis_available;
    });
    // more options than fit in one row: split them evenly over two rows
    const seg = $("mode-seg"), shown = [...seg.querySelectorAll("button")].filter((b) => !b.hidden).length;
    seg.style.setProperty("--cols", String(shown <= 4 ? shown : Math.ceil(shown / 2)));
    const ORDER_NAME = { local: "YOUR MODELS", claude: "CLAUDE", chatgpt: "CHATGPT", remote_jarvis: "REMOTE JARVIS" };
    const order = settings.order || ["local"];
    $("auto-order").textContent = order.length > 1 ? `AUTO ORDER: ${order.map((t) => ORDER_NAME[t] || t).join(" → ")}` : "";
    $("claude-first-toggle").checked = !!settings.claude_first;
    $("claude-first-toggle").disabled = !settings.claude_available;
    $("claude-first-row").style.display = settings.claude_available ? "" : "none";
    $("claude-opts").style.display = settings.claude_available ? "" : "none";
    document.querySelectorAll("#claude-model-seg button").forEach((b) => b.classList.toggle("on", b.dataset.cmodel === settings.claude_model));
    const fastOk = settings.claude_model === "opus";
    $("claude-fast-toggle").checked = !!settings.claude_fast && fastOk;
    $("claude-fast-toggle").disabled = !fastOk;
    renderCredit();
    $("mic-toggle").checked = !!settings.mic;
    $("mic-toggle").disabled = !settings.voice_available;
    $("speak-toggle").checked = !!settings.speak;
    $("speak-toggle").disabled = !settings.voice_available;
    $("talk").disabled = !settings.voice_available;
    $("mic-sub").textContent = settings.voice_available
      ? (settings.mic ? `Live · wake word "${J.wake || "Hey Jarvis"}"` : `Muted — ${NAME} isn't listening`)
      : "Voice not running (text mode)";
    renderLanguage();
    // collapsed AUDIO: one line, green = on, red = off
    const micOn = settings.voice_available && settings.mic, spkOn = settings.voice_available && settings.speak;
    const langs = settings.languages || [], lang = settings.language || "auto";
    $("audio-mini").innerHTML = `<span title="Microphone ${micOn ? "on" : "off"}"><i class="dot ${micOn ? "ok" : "bad"}"></i>MICROPHONE</span>`
      + `<span title="Speakers (spoken replies) ${spkOn ? "on" : "off"}"><i class="dot ${spkOn ? "ok" : "bad"}"></i>SPEAKERS</span>`
      + (langs.length > 1 ? `<span class="lang-mini" title="Language: ${lang === "auto" ? "detected per request" : esc(langName(lang))}">${esc(lang.toUpperCase())}</span>` : "");
    renderIntelMini();
    renderLink();
  }

  // ------------------------------------------------------------------ language switch (AUDIO)
  // AUTO: each spoken request's language is detected and answered in. A language: Jarvis hears and answers
  // in it, typed requests too. Shown with two or more [voice] languages (SETTINGS > VOICE > LANGUAGES).
  const langName = (code) => ((settings.languages || []).find((l) => l.code === code) || { name: code }).name;
  function renderLanguage() {
    const langs = settings.languages || [], row = $("lang-row"), seg = $("lang-seg");
    // the page's own text follows the switch (the main language on AUTO): reload in the new language
    if (langs.length) {
      const ui = settings.language && settings.language !== "auto" ? settings.language : langs[0].code;
      if (J.uiLang && ui !== J.uiLang) { location.reload(); return; }
    }
    row.hidden = !(settings.voice_available && langs.length > 1);
    if (row.hidden) return;
    const cur = settings.language || "auto";
    const want = ["auto", ...langs.map((l) => l.code)].join(",");
    if (seg.dataset.built !== want) {                  // rebuild only when the languages change
      seg.dataset.built = want;
      seg.style.setProperty("--cols", String(langs.length + 1));
      seg.innerHTML = `<button data-lang="auto" title="Detect the language of each spoken request">AUTO</button>`
        + langs.map((l) => `<button data-lang="${esc(l.code)}" title="${esc(l.name)} (${esc(l.native)}): hear and answer in it">${esc(l.code.toUpperCase())}</button>`).join("");
      seg.querySelectorAll("button").forEach((b) => b.addEventListener("click", () => changeSettings({ language: b.dataset.lang })));
    }
    seg.querySelectorAll("button").forEach((b) => b.classList.toggle("on", b.dataset.lang === cur));
    $("lang-sub").textContent = cur === "auto" ? "AUTO: answers in the language you speak"
      : `${langName(cur).toUpperCase()}: hears and answers in ${langName(cur)}`;
  }

  // ------------------------------------------------------------------ LINK TO ... ([link]; link.py)
  let linkSeen = null, extraLoaded = false;
  function renderLink() {
    const L = settings.link, b = $("link-btn");
    J.linkState = L || null;
    const chip = $("linked-chip"), devs = settings.linked_devices || [];      // devices linked to this one
    chip.hidden = !devs.length;
    chip.textContent = devs.length ? `LINKED: ${devs.join(", ").toUpperCase()}` : "";
    chip.title = devs.length ? `Linked to ${J.name || "Jarvis"} now: ${devs.join(", ")}. They see its views and hear its announcements.` : "";
    window.dispatchEvent(new CustomEvent("jarvis:link", { detail: L }));
    b.hidden = !(L && L.configured);
    if (!L || !L.configured) return;
    const name = L.name || "Jarvis", up = name.toUpperCase();
    const state = L.online ? "online" : /^looking for/.test(L.detail || "") ? "checking" : "offline";
    b.classList.toggle("on", !!L.linked);
    b.classList.toggle("offline", state === "offline");
    b.disabled = !L.linked && state === "offline";
    b.textContent = L.linked ? (state === "offline" ? `${up} OFFLINE · USING THIS PC` : `LINKED TO ${up} ✓`)
      : state === "offline" ? `${up} OFFLINE` : `LINK TO ${up}`;
    b.title = `Link to ${name}. Its calendars, home devices, files, focus and connected services show here, its `
      + `announcements and questions come to this device, and AUTO lets ${name} answer. Pick another option below `
      + `to have this device's AI answer instead, still using ${name}'s things. The microphone, speaker and text `
      + `messages stay on this device.` + (state === "offline" ? `\n\nRight now: ${L.detail}` : "")
      + (L.linked ? `\n\nClick to unlink.` : "");
    // LINK changed (here, by voice, or after a restart): reload so every view shows the right Jarvis
    if (linkSeen !== null && linkSeen !== !!L.linked) setTimeout(() => location.reload(), 250);
    linkSeen = !!L.linked;
    const seg = $("fs-source");
    seg.hidden = !L.linked;
    seg.querySelector('[data-src="link"]').textContent = up;
    seg.querySelectorAll("button").forEach((x) => x.classList.toggle("on", x.dataset.src === (L.fs || "local")));
    if (L.linked && state === "online" && !extraLoaded) loadExtraViews();
  }
  $("link-btn").addEventListener("click", async () => {
    const L = settings.link;
    if (!L) return;
    try { await api("/api/settings", { linked: !L.linked }); } catch (e) { toast("LINK", "Couldn't change the link: " + e.message); }
  });
  $("fs-source").addEventListener("click", async (e) => {
    const x = e.target.closest("[data-src]");
    if (!x || x.classList.contains("on")) return;
    try { await api("/api/settings", { fs_source: x.dataset.src }); location.reload(); }
    catch (err) { toast("FILESYSTEM", "Couldn't switch: " + err.message); }
  });
  // the linked Jarvis's views this HUD doesn't have (FrameworkMapper...): its tab, markup, styles and script
  async function loadExtraViews() {
    extraLoaded = true;
    let r;
    try { r = await api("/api/link/views"); } catch (_) { extraLoaded = false; return; }
    for (const v of r.views || []) {
      if (document.getElementById(`view-${v.id}`)) continue;
      if (v.css) { const st = document.createElement("style"); st.textContent = v.css; document.head.appendChild(st); }
      document.querySelector("main").insertAdjacentHTML("beforeend", v.html);
      const tab = document.createElement("button");
      Object.assign(tab, { className: "tab linked-tab", textContent: v.title, title: `From ${r.name || "the linked Jarvis"}` });
      tab.dataset.view = v.id;
      tab.setAttribute("role", "tab");
      document.querySelector('.tab[data-view="settings"]').before(tab);
      bindTab(tab);
      if (v.script) { const s = document.createElement("script"); s.src = `/link/static/${v.script}`; document.body.appendChild(s); }
    }
    restoreView();
  }
  // collapsed INTELLIGENCE: the routing mode and the model in use
  function renderIntelMini() {
    const b = backendState.find((x) => x.active)
      || backendState.find((x) => x.name === ({ server: "primary", local: "fallback", claude: "claude", chatgpt: "chatgpt", remote_jarvis: "remote_jarvis" }[settings.mode] || "primary"));
    const st = b ? (STATUS_DOT[b.status] || "") : "";
    $("intel-mini").innerHTML = `<div class="intel-line"><span class="mode">${esc((settings.mode || "auto").toUpperCase())}</span>`
      + (b ? `<span class="dot ${st}"></span><span class="model">${esc(b.label || LABEL[b.name] || b.name)}<small>${esc(b.model || "")}</small></span>` : `<span class="model"><small>…</small></span>`)
      + `</div>`;
  }
  async function changeSettings(patch) {
    try { settings = await api("/api/settings", patch); renderSettings(); }
    catch (e) { toast("ERROR", "Couldn't change setting: " + e.message); }
  }
  document.querySelectorAll("#mode-seg button").forEach((b) => b.addEventListener("click", () => changeSettings({ mode: b.dataset.mode })));
  $("mic-toggle").addEventListener("change", (e) => changeSettings({ mic: e.target.checked }));
  $("claude-first-toggle").addEventListener("change", (e) => changeSettings({ claude_first: e.target.checked }));
  document.querySelectorAll("#claude-model-seg button").forEach((b) =>
    b.addEventListener("click", () => changeSettings({ claude_model: b.dataset.cmodel })));
  $("claude-fast-toggle").addEventListener("change", (e) => {
    if (e.target.checked && !window.confirm(
      "Fast mode runs Opus up to 2.5x faster, but on a Claude subscription it is paid from USAGE CREDITS " +
      "($8 / $40 per million input/output tokens for Opus 5.5), even if your plan has usage left. " +
      "Usage credits must be turned on at claude.ai > Settings > Usage.\n\nTurn fast mode on?")) {
      e.target.checked = false; return;
    }
    changeSettings({ claude_fast: e.target.checked });
  });
  let lastTurn = null;
  function renderCredit() {
    const parts = [];
    if (settings.claude_fast && settings.claude_model === "opus") parts.push("FAST ON");
    if (settings.claude_fast_spent > 0) parts.push(`credits used ≈ $${settings.claude_fast_spent.toFixed(3)}`);
    if (lastTurn && lastTurn.fast) parts.push(`last ≈ $${(lastTurn.cost_est || 0).toFixed(4)} · ${lastTurn.api_s}s`);
    $("claude-credit").textContent = parts.join(" · ");
  }
  $("speak-toggle").addEventListener("change", (e) => changeSettings({ speak: e.target.checked }));

  const STATUS_DOT = { online: "ok", active: "ok", busy: "warn", slow: "warn", missing: "bad", offline: "bad" };
  const LABEL = { primary: "AI SERVER", fallback: "THIS PC", claude: "CLAUDE", chatgpt: "CHATGPT", remote_jarvis: "REMOTE JARVIS" };
  let backendState = [];
  const SHORT = { online: "", busy: "busy elsewhere", slow: "slow to respond", offline: "unreachable", missing: "model not found" };
  function renderBackends() {
    $("backends").innerHTML = backendState.map((b) => `
      <div class="backend ${b.active ? "active" : ""}" title="${esc(b.detail || b.status || "")}">
        <span class="dot ${STATUS_DOT[b.status] || ""}"></span>
        <div class="name">${esc(b.label || LABEL[b.name] || b.name)}<small>${esc(b.model)}${SHORT[b.status] ? " · " + SHORT[b.status] : ""}</small></div>
        <span class="st">${b.active ? "IN USE" : (b.status || "").toUpperCase()}</span>
      </div>`).join("");
    renderIntelMini();
  }
  async function refreshBackends() {
    try { backendState = await api("/api/backends"); renderBackends(); } catch (_) {}
  }
  setInterval(refreshBackends, 15000);

  // ------------------------------------------------------------------ telemetry
  function gauge(el, label, pct, valText) {
    const r = 26, c = 2 * Math.PI * r, p = Math.max(0, Math.min(100, pct || 0));
    const color = p > 85 ? "var(--red)" : p > 65 ? "var(--amber)" : "var(--cyan)";
    el.innerHTML = `<svg viewBox="0 0 66 66">
      <circle cx="33" cy="33" r="${r}" fill="none" stroke="rgba(53,227,255,.12)" stroke-width="5"/>
      <circle cx="33" cy="33" r="${r}" fill="none" stroke="${color}" stroke-width="5" stroke-linecap="butt"
        stroke-dasharray="${(c * p) / 100} ${c}" transform="rotate(-90 33 33)" style="filter:drop-shadow(0 0 4px ${color})"/>
      <text class="val" x="33" y="37" text-anchor="middle">${valText}</text></svg><div class="lbl">${label}</div>`;
  }
  const levelColor = (p) => (p > 85 ? "var(--red)" : p > 65 ? "var(--amber)" : "var(--cyan)");
  async function refreshTelemetry() {
    try {
      const d = await api("/api/telemetry");
      gauge($("g-cpu"), "CPU", d.cpu_percent, `${Math.round(d.cpu_percent)}%`);
      gauge($("g-ram"), "RAM", d.ram_percent, `${Math.round(d.ram_percent)}%`);
      const levels = [["CPU", d.cpu_percent], ["RAM", d.ram_percent]];
      if (d.gpu) {
        gauge($("g-gpu"), "GPU", d.gpu.utilization_percent, `${d.gpu.utilization_percent}%`);
        const vp = (100 * d.gpu.vram_used_mb) / d.gpu.vram_total_mb;
        gauge($("g-vram"), "VRAM", vp, `${Math.round(vp)}%`);
        levels.push(["GPU", d.gpu.utilization_percent], ["VRAM", vp]);
      }
      // collapsed TELEMETRY: small circles filled in the level's colour
      $("tele-mini").innerHTML = levels.map(([n, p]) => `<div title="${n} ${Math.round(p)}%">
        <div class="pip" style="background:${levelColor(p)};box-shadow:0 0 8px ${levelColor(p)}"></div>
        <div class="pip-lbl">${n}<b>${Math.round(p)}%</b></div></div>`).join("");
      $("uptime").textContent = `UP ${Math.floor(d.uptime_hours / 24)}D ${Math.round(d.uptime_hours % 24)}H`;
      // drive space lives in the FILESYSTEM view; keep this panel compact
      $("kv").innerHTML = `<dt>MEMORY</dt><dd>${d.ram_used_gb} / ${d.ram_total_gb} GB</dd>` +
        (d.gpu ? `<dt>GPU</dt><dd>${esc(d.gpu.name.replace("NVIDIA GeForce ", ""))} · ${d.gpu.temperature_c}°C</dd>` : "");
    } catch (_) {}
  }
  setInterval(refreshTelemetry, 4000);

  // Jarvis may still be starting when the page connects: ask again soon instead of
  // showing "not configured" until the next 5-minute refresh.
  let agendaRetry = null;
  function retryAgenda(ms) { clearTimeout(agendaRetry); agendaRetry = setTimeout(refreshAgenda, ms); }

  async function refreshAgenda() {
    try {
      const d = await api("/api/agenda");
      if (d.pending) { $("agenda").innerHTML = `<div class="empty">${esc(d.text)}</div>`; retryAgenda(3000); return; }
      // a calendar that couldn't be read (e.g. sign-in still loading): try again in a minute
      if (/^Calendar unavailable|Could not read/m.test(d.text || "")) retryAgenda(60000);
      const lines = (d.text || "").split("\n").slice(1); // drop header line
      let html = "";
      for (const ln of lines) {
        if (/^\S.*:\s*$/.test(ln)) { html += `<div class="day">${esc(ln.replace(/:\s*$/, ""))}</div>`; continue; }
        const m = ln.match(/^\s*-\s*(.+?):\s(.+?)(?:\s\(at (.+?)\))?\s\[(.+)\]\s*$/);
        if (m) {
          // "[only on DJ Sayles's calendar]" / "[Work; also on DJ Sayles's calendar]" -> a chip with the first name
          let cal = m[4], chip = "", theirs = false;
          const only = cal.match(/^only on (.+)'s calendar$/), also = cal.match(/^(.*); also on (.+)'s calendar$/);
          const first = (s) => s.split(/ and |'s and /)[0].trim().split(/\s+/)[0].toUpperCase();
          if (only) { cal = only[1] + "'s calendar"; chip = `<span class="chip other" title="Only on ${esc(only[1])}'s calendar, not yours">${esc(first(only[1]))} ONLY</span>`; theirs = true; }
          else if (also) { cal = also[1]; chip = `<span class="chip other" title="${esc(also[2])} has it too">+ ${esc(first(also[2]))}</span>`; }
          html += `<div class="ev${theirs ? " theirs" : ""}"><span class="tm">${esc(m[1])}</span><span>${esc(m[2])}${chip}<span class="cal">${esc(cal)}${m[3] ? " · " + esc(m[3]) : ""}</span></span></div>`;
        }
        else if (ln.trim() && !/^Could not read/.test(ln)) html += `<div class="empty">${esc(ln.trim())}</div>`;
      }
      $("agenda").innerHTML = html || `<div class="empty">${esc(d.text || "Nothing scheduled.")}</div>`;
      nextAppts = { current: d.current || null, next: d.next || null };
      renderCountdown();
    } catch (_) { $("agenda").innerHTML = `<div class="empty">Agenda unavailable.</div>`; retryAgenda(15000); }
  }

  // collapsed AGENDA: a countdown to the next appointment (and what's on now)
  let nextAppts = { current: null, next: null };
  const span = (ms) => {
    const m = Math.max(0, Math.round(ms / 60000)), d = Math.floor(m / 1440), h = Math.floor((m % 1440) / 60);
    return d ? `${d}D ${h}H` : h ? `${h}H ${String(m % 60).padStart(2, "0")}M` : `${m}M`;
  };
  function renderCountdown() {
    const now = Date.now(), { current, next } = nextAppts;
    let html = "";
    if (current && new Date(current.end) > now)
      html += `<div class="now"><div class="lbl">NOW · ENDS IN ${span(new Date(current.end) - now)}</div><div class="what">${esc(current.subject)}</div></div>`;
    if (next) {
      const st = new Date(next.start);
      if (st <= now) { refreshAgenda(); return; }               // it started: move on to the one after
      html += `<div class="lbl">NEXT APPOINTMENT IN</div><div class="count">${span(st - now)}</div>
        <div class="what">${esc(next.subject)}<small>${st.toLocaleString([], { weekday: "short", hour: "numeric", minute: "2-digit" })}${next.location ? " · " + esc(next.location) : ""}</small></div>`;
    } else if (!html) html = `<div class="empty">Nothing in the next few days.</div>`;
    $("agenda-mini").innerHTML = html;
  }
  setInterval(renderCountdown, 15000);

  // collapsible left panels (remembered per panel)
  document.querySelectorAll(".panel.fold").forEach((p) => {
    const key = `jarvis.fold.${p.id}`, btn = p.querySelector(".fold-btn");
    const set = (on) => { p.classList.toggle("collapsed", on); btn.setAttribute("aria-expanded", String(!on)); try { localStorage.setItem(key, on ? "1" : ""); } catch (_) {} };
    try { if (localStorage.getItem(key)) set(true); } catch (_) {}
    p.querySelector("h2").addEventListener("click", () => set(!p.classList.contains("collapsed")));
  });
  setInterval(refreshAgenda, 5 * 60 * 1000);

  async function refreshWeather() {
    try {
      const d = await api("/api/weather");
      if (d.pending) { setTimeout(refreshWeather, 3000); return; }
      if (d.now) $("wx").innerHTML = `<b>${esc(d.now.temperature)}</b> ${esc(d.now.conditions)}<span class="wx-more"><br>${esc((d.location || "").split(",")[0])} · feels ${esc(d.now.feels_like)}</span>`;
    } catch (_) {}
  }
  setInterval(refreshWeather, 15 * 60 * 1000);

  // ------------------------------------------------------------------ focus mode + VIP list
  let vipState = { items: [], focus: null };
  function renderFocus() {
    const f = vipState.focus, el = $("focus-state");
    const on = !!(f && f.active);
    let text = "FOCUS OFF";
    if (on) {
      const left = Math.max(0, Math.round((new Date(f.until) - Date.now()) / 60000));
      const what = f.reason === "meeting notes" ? "TAKING NOTES" : `FOCUS · ${left >= 60 ? Math.floor(left / 60) + "H " : ""}${left % 60}M LEFT`;
      text = `${what}${f.held ? ` · ${f.held} HELD` : ""}`;
    }
    el.textContent = text;
    el.classList.toggle("on", on);
    $("focus-end").disabled = !on;
  }
  function renderVips() {
    const items = vipState.items || [];
    $("vip-count").textContent = items.length ? `${items.filter((x) => x.enabled).length}/${items.length} ON` : "";
    $("vip-list").innerHTML = items.length ? items.map((x) => `
      <div class="vip ${x.enabled ? "" : "off"}" data-id="${x.id}">
        <label class="switch" title="${x.enabled ? "On: their email comes through in focus mode" : "Off"}">
          <input type="checkbox" ${x.enabled ? "checked" : ""} data-toggle="${x.id}"><span></span></label>
        <div class="who"><b>${esc(x.name || x.email)}</b>${x.name && x.email ? `<small>${esc(x.email)}</small>` : ""}</div>
        <button class="rm" type="button" data-remove="${x.id}" title="Remove ${esc(x.name || x.email)}">✕</button>
      </div>`).join("") : `<div class="empty">No VIPs yet. In focus mode only their email is announced. Add one below, or say “update VIP list”.</div>`;
    renderFocus();
  }
  async function vipAction(body) {
    try { vipState = await api("/api/vips", body); renderVips(); }
    catch (e) { toast("VIP LIST", "Couldn't change it: " + e.message); }
  }
  async function refreshVips() {
    try {
      const d = await api("/api/vips");
      vipState = d; renderVips();
      if (d.pending) setTimeout(refreshVips, 3000);
    } catch (_) {}
  }
  $("vip-list").addEventListener("change", (e) => {
    const id = e.target.dataset.toggle;
    if (id) vipAction({ action: "toggle", id: Number(id), enabled: e.target.checked });
  });
  $("vip-list").addEventListener("click", (e) => {
    const id = e.target.dataset.remove;
    if (!id) return;
    const x = vipState.items.find((v) => String(v.id) === id);
    if (window.confirm(`Remove ${x ? (x.name || x.email) : "this VIP"} from the VIP list?`)) vipAction({ action: "remove", id: Number(id) });
  });
  $("vip-add").addEventListener("submit", (e) => {
    e.preventDefault();
    const name = $("vip-name").value.trim(), email = $("vip-email").value.trim();
    if (!name && !email) { toast("VIP LIST", "Give a name, an email address (or @domain), or both."); return; }
    if (email && !/^(@[\w.-]+\.\w+|[^@\s]+@[\w.-]+\.\w+)$/.test(email)) { toast("VIP LIST", "That email doesn't look right."); return; }
    $("vip-name").value = ""; $("vip-email").value = "";
    vipAction({ action: "add", name, email });
  });
  document.querySelectorAll(".vip-all [data-all]").forEach((b) => b.addEventListener("click", () => vipAction({ action: b.dataset.all })));
  document.querySelectorAll("#focus-seg button").forEach((b) => b.addEventListener("click", async () => {
    try { vipState = await api("/api/focus", b.dataset.stop ? { action: "stop" } : { action: "start", minutes: Number(b.dataset.min) }); renderVips(); }
    catch (e) { toast("FOCUS", "Couldn't change focus mode: " + e.message); }
  }));
  setInterval(renderFocus, 30000);

  // ------------------------------------------------------------------ text messages (the last [texts] show)
  let texts = { items: [], available: true, pending: true };
  function textTime(iso) {
    const d = new Date(iso), now = new Date();
    const t = d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
    return d.toDateString() === now.toDateString() ? t : "YDAY " + t;
  }
  // BY TIME (every text, newest first) or BY CONVERSATION; remembered in this browser
  const openChats = new Set();                     // conversations expanded (kept while the list refreshes)
  let textsView = "time";
  try { textsView = localStorage.getItem("jarvis.textsView") === "chat" ? "chat" : "time"; } catch (_) {}
  const pic = (m) => m.picture ? `<span class="txt-pic">${m.text ? " · " : ""}📷 picture</span>` : "";
  function textRow(m, inChat) {
    const who = inChat ? (m.sent ? "You" : m.who) : `${m.sent ? "→ " : ""}${m.who}`;
    return `
      <div class="txt${m.sent ? " sent" : ""}${m.known ? "" : " unknown"}" data-id="${esc(m.id)}" tabindex="0"
           role="button" title="Show the whole message">
        <div class="txt-head"><b>${esc(who)}</b><small>${esc(textTime(m.at))}</small></div>
        <div class="txt-body">${esc(m.text || "")}${pic(m)}</div>
      </div>`;
  }
  function renderTexts() {
    const items = texts.items || [];
    document.querySelectorAll("#texts-seg button").forEach((b) => b.classList.toggle("on", b.dataset.view === textsView));
    const L = J.linkState;
    const from = L && L.linked && (L.views || []).includes("texts") ? `${String(L.name || "").toUpperCase()} · ` : "";
    const tag = from + (texts.tag || "24H");
    if (!texts.available) {
      $("texts-count").textContent = tag;
      $("texts-list").innerHTML = texts.pending ? `<div class="empty">Loading…</div>`
        : `<div class="empty">${esc(texts.note || "Phone Link isn't set up on this PC, so texts can't be shown.")}</div>`;
      return;
    }
    if (!items.length) {
      $("texts-count").textContent = tag;
      $("texts-list").innerHTML = `<div class="empty">No texts in the last ${esc(texts.span || "24 hours")}.</div>`;
      return;
    }
    if (textsView === "time") {
      $("texts-count").textContent = `${items.length} · ${tag}`;
      $("texts-list").innerHTML = items.map((m) => textRow(m, false)).join("");
      return;
    }
    // conversations, the most recently active first; inside each, oldest to newest like a chat
    const chats = new Map();
    for (const m of items) {                       // items come newest first
      const key = String(m.thread ?? m.who);
      if (!chats.has(key)) chats.set(key, { latest: m.at, msgs: [], names: new Set(), known: false });
      const c = chats.get(key);
      c.msgs.push(m);
      if (!m.sent) { c.names.add(m.who); c.known = c.known || m.known; }
      else if (!c.names.size) m.who.split(", ").forEach((n) => c.names.add(n));
    }
    $("texts-count").textContent = `${chats.size} CHAT${chats.size === 1 ? "" : "S"} · ${tag}`;
    // collapsed by default: the name, how many, and the latest line; click the header to open the conversation
    $("texts-list").innerHTML = [...chats.entries()].map(([key, c]) => {
      const open = openChats.has(key), last = c.msgs[0];
      const preview = `${last.sent ? "You: " : ""}${last.text || (last.picture ? "📷 picture" : "")}`;
      return `
      <div class="txt-chat${open ? " open" : ""}">
        <button type="button" class="txt-chat-head" data-chat="${esc(key)}" aria-expanded="${open}"
                title="${open ? "Collapse" : "Show the conversation"}">
          <span class="chev">${open ? "▾" : "▸"}</span><b>${esc([...c.names].join(", "))}</b>
          <small>${c.msgs.length} · ${esc(textTime(c.latest))}</small>
          ${open ? "" : `<span class="txt-chat-last">${esc(preview)}</span>`}
        </button>
        ${open ? c.msgs.slice().reverse().map((m) => textRow(m, true)).join("") : ""}
      </div>`;
    }).join("");
  }
  $("texts-list").addEventListener("click", (e) => {
    const head = e.target.closest("[data-chat]");
    if (!head) return;
    const key = head.dataset.chat;
    openChats.has(key) ? openChats.delete(key) : openChats.add(key);
    renderTexts();
  });
  document.querySelectorAll("#texts-seg button").forEach((b) => b.addEventListener("click", () => {
    textsView = b.dataset.view;
    try { localStorage.setItem("jarvis.textsView", textsView); } catch (_) {}
    closeText();
    renderTexts();
  }));
  // a text in full, over the panel, with ✕ (or Esc) to close
  function openText(id) {
    const m = (texts.items || []).find((x) => x.id === id);
    if (!m) return;
    const d = new Date(m.at);
    $("txt-full-who").textContent = m.sent ? `You → ${m.who}` : m.who;
    $("txt-full-when").textContent = d.toLocaleString([], { weekday: "short", month: "short", day: "numeric",
                                                            hour: "numeric", minute: "2-digit" });
    $("txt-full-body").innerHTML = (m.text ? esc(m.text) : "") +
      (m.picture ? `<div class="txt-pic">📷 This text has a picture (open it in Phone Link or on the phone).</div>` : "");
    $("txt-full").hidden = false;
    $("txt-full-close").focus();
  }
  function closeText() { $("txt-full").hidden = true; }
  $("texts-list").addEventListener("click", (e) => {
    const row = e.target.closest(".txt[data-id]");
    if (row) openText(row.dataset.id);
  });
  $("texts-list").addEventListener("keydown", (e) => {
    const row = e.target.closest(".txt[data-id]");
    if (row && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); openText(row.dataset.id); }
  });
  $("txt-full-close").addEventListener("click", closeText);       // Esc closes it too (the keydown handler below)
  async function refreshTexts() {
    try {
      texts = await api("/api/texts"); renderTexts();
      if (texts.pending) setTimeout(refreshTexts, 3000);
    } catch (e) {
      const L = J.linkState;
      if (L && L.linked && (L.views || []).includes("texts")) {      // the linked Jarvis's texts: say it's away
        texts = { items: [], available: false, note: `${L.name} can't be reached, so its texts can't be shown.` };
        renderTexts();
      }
    }
  }
  setInterval(refreshTexts, 5 * 60 * 1000);      // older ones drop off the 24-hour list

  // ------------------------------------------------------------------ COMMS LOG width: drag its left edge
  (function () {
    const view = $("view-core"), col = $("comms-col"), handle = $("comms-resize"), KEY = "jarvis.commsWidth";
    const MIN = 240;
    // never squeeze the orb below 300 px: everything else in the row is measured, the rest can go to the log
    const max = () => {
      const others = [...view.children].filter((c) => c !== col && c !== view.querySelector(".core"))
        .reduce((s, c) => s + c.getBoundingClientRect().width, 0);
      const gaps = 16 * (view.children.length - 1) + 32;
      return Math.max(MIN, view.clientWidth - others - gaps - 300);
    };
    const set = (w, save) => {
      w = Math.round(Math.min(max(), Math.max(MIN, w)));
      view.style.setProperty("--comms-w", w + "px");
      if (save) try { localStorage.setItem(KEY, String(w)); } catch (_) {}
    };
    try { const w = Number(localStorage.getItem(KEY)); if (w) set(w, false); } catch (_) {}
    let start = null;
    handle.addEventListener("pointerdown", (e) => {
      start = { x: e.clientX, w: col.getBoundingClientRect().width };
      handle.setPointerCapture(e.pointerId);
      document.body.classList.add("col-resizing");
      e.preventDefault();
    });
    handle.addEventListener("pointermove", (e) => { if (start) set(start.w + (start.x - e.clientX), false); });
    const end = () => {
      if (!start) return;
      start = null;
      document.body.classList.remove("col-resizing");
      set(col.getBoundingClientRect().width, true);
    };
    handle.addEventListener("pointerup", end);
    handle.addEventListener("pointercancel", end);
    handle.addEventListener("dblclick", () => {
      view.style.removeProperty("--comms-w");
      try { localStorage.removeItem(KEY); } catch (_) {}
    });
    handle.addEventListener("keydown", (e) => {              // ← wider, → narrower
      const step = e.shiftKey ? 60 : 20, w = col.getBoundingClientRect().width;
      if (e.key === "ArrowLeft") { set(w + step, true); e.preventDefault(); }
      if (e.key === "ArrowRight") { set(w - step, true); e.preventDefault(); }
    });
    window.addEventListener("resize", () => {                 // a smaller window: keep the orb visible
      const w = col.getBoundingClientRect().width;
      if (view.style.getPropertyValue("--comms-w") && w > max()) set(max(), false);
    });
  })();

  // ------------------------------------------------------------------ briefing hints
  // Morning briefing 7-10 AM, wrap-up 3-6 PM, each until it's been asked for today.
  let hints = {};
  const todayIso = () => { const d = new Date(); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`; };
  function renderHints() {
    const h = new Date().getHours(), today = todayIso(), out = [];
    if (h >= 7 && h < 10 && hints.brief_done !== today && !hints.pending)
      out.push(`<div class="hint"><b>MORNING BRIEFING</b><span>“Brief me this morning”</span><small>Calendar, mail that needs you, deadlines, weather, headlines</small></div>`);
    if (h >= 15 && h < 18 && hints.wrap_done !== today && !hints.pending)
      out.push(`<div class="hint"><b>END OF DAY</b><span>“Wrap up my day”</span><small>What's open, who you're waiting on, tomorrow's first commitment</small></div>`);
    $("hints").innerHTML = out.join("");
  }
  async function refreshHints() {
    try { hints = await api("/api/hints"); renderHints(); if (hints.pending) setTimeout(refreshHints, 3000); } catch (_) {}
  }
  setInterval(renderHints, 60000);

  // ------------------------------------------------------------------ quick commands overlay
  const COMMANDS = [
    ["DAILY", [
      ["Brief me this morning", "Today's meetings, when to leave, mail that needs you, deadlines, weather, headlines"],
      ["Wrap up my day", "What's still open, who you're waiting on, tomorrow's first commitment"],
    ]],
    ["FOCUS & VIPS", [
      ["Focus for 90 minutes", "Hold email announcements except from VIPs; hear what came in after"],
      ["End focus", "Stop focus mode now and hear what was held"],
      ["Update VIP list", "Hear the list, then add, remove or turn people on or off"],
      ["Add … to my VIPs", "A name, an email address, or @company.com"],
      ["Turn all VIPs off", "Keep the list but let nobody through (or “on”)"],
    ]],
    ["EMAIL", [
      ["What needs me?", "Unread mail sorted: needs you, bills & receipts, FYI"],
      ["Any new texts?", "Texts from your phone through Phone Link (read-only)"],
      ["Read me anything important since 8", "The same, from a time you name"],
      ["Check my email", "Unread counts and newest messages (“…in the Receipts folder”)"],
      ["Read number 2", "Read one email from the last list"],
      ["Reply to that and say …", "Read back, sent only after your yes (from the car: waits for the desk)"],
      ["Send an email to … about …", "Compose and send after a read-back"],
      ["Remind me if … hasn't replied by Friday", "Watch for a reply; quiet if it comes"],
      ["Who am I waiting on?", "Sent mail with no answer for 3+ days"],
      ["Find deadlines", "Due dates in your mail; “add number 2” puts one on the calendar"],
    ]],
    ["MEETINGS", [
      ["Prep me for my next meeting", "Who's in it, their latest email, what was agreed last time"],
      ["Take notes", "Record and transcribe this meeting on this PC"],
      ["Stop taking notes", "Summary, decisions and action items a minute later"],
      ["Go through the action items", "Make a reminder for each one you approve"],
      ["What's on my calendar tomorrow?", "Your schedule from every calendar"],
      ["Add … to my calendar on Friday at 2", "A new event, after a read-back"],
      ["Move my 2 o'clock to 3", "Move, rename or relocate an event; “cancel lunch on Friday” deletes one (both after a read-back)"],
    ]],
    ["DESK HELPERS", [
      ["Make this more professional", "Rewrites what you copied; the result goes back on the clipboard"],
      ["Summarize what I copied", "Also: “turn this into bullet points”"],
      ["Add to my list: …", "Quick capture to your to-do list"],
      ["What's on my list?", "Read the to-do list; “mark 2 done”"],
      ["Remind me to … at 3", "A spoken reminder"],
      ["Remember that …", "Save a fact to long-term memory"],
      ["What do you remember about …?", "Search long-term memory; “forget …” removes a note"],
      ["What reminders do I have?", "Upcoming reminders; “cancel the 3 o'clock one”"],
      ["Find my … file", "Search your files; “open the second one”"],
      ["Open drive D", "Drives and folders as a map on the FILESYSTEM screen; “what's taking up space?”"],
      ["Open the calculator", "Apps from the [apps] list in SETTINGS"],
      ["How's this PC doing?", "CPU, RAM, disk, GPU and uptime; “what's using the most memory?”"],
      ["Run the backup sync", "SyncBack profiles by name, or “all”; “did the syncs run?”"],
    ]],
    ["DRIVING & PLACES", [
      ["I'm driving to …", "Watches the trip: arrival time, traffic and rain ahead; “how much longer?”, “end the trip”"],
      ["How long to drive to …?", "Travel time with traffic"],
      ["Where am I?", "From the phone's GPS (car app); “save this as work”"],
      ["Find gas near me", "Places ranked by drive time, with opening hours: coffee, a store by name, EV chargers"],
      ["How's traffic on I-80?", "Speed against normal, accidents, closures; shows a traffic map"],
      ["Show me the map", "Live traffic on the HUD and the car screen; “take me to the second one” starts navigation (car app)"],
    ]],
    ["MOVIES & TV", [
      ["Do we have …?", "Your Radarr / Sonarr library: downloaded, how many seasons"],
      ["Download …", "A movie or show, after a read-back and your yes"],
      ["What's downloading?", "The Radarr / Sonarr queue with time left; “any stalled torrents?” (qBittorrent)"],
      ["Scan the Movies library", "Plex picks up new files; “is Plex scanning?”"],
    ]],
    ["HOME", [
      ["Show home status", "Every device on the HOME screen, with a short spoken overview"],
      ["Turn on the living room lights", "Lutron lights; also “dim the front lights to 40”, “turn off all the lights”"],
      ["Put Netflix on the bedroom TV", "Rokus and Google TVs: “turn off the basement TV”, “volume up on the living room TV”, “mute”"],
      ["Kitchen speaker volume 30", "Google speakers and the Bose: “pause the office speaker”, “turn on the basement soundbar”"],
      ...(Array.isArray(J.homeCmds) ? J.homeCmds : []),   // each home brand's own examples (tools/home_brands.py)
      ["How long was the living room TV on today?", "Home history: on-time, sessions and what played; “how cold did the garage freezer get last night”, “how often did the sprinklers run this month”, “when did Alex get home”, “what was on the most this week” (graphs: the 📈 on each HOME card)"],
      ["Is the internet up?", "FortiGate: link and bandwidth; also “who's home?”, “any new devices on the network?”"],
      ["Is the printer low on ink?", "Ink levels and printer errors"],
    ]],
    ["INFO & MEDIA", [
      ["What's the weather?", "Now and the forecast"],
      ["Show me the radar", "Live rain and snow (US); on a trip, “will I hit rain?”"],
      ["What's the latest news?", "Headlines (or a topic: “cybersecurity news”)"],
      ["Tell me more about number 2", "A story from the headlines, summarized; “read me the article” for all of it"],
      ["Look up … on Wikipedia", "Facts and recent topics; “search the web for …” opens the results"],
      ["Play … radio", "Music on YouTube Music; pause, skip and volume too"],
      ["What's playing?", "The music or media on this PC right now"],
      ["Stop", `Say “${J.wake || "Hey Jarvis"}, stop” to cut a reply off`],
    ]],
    [NAME.toUpperCase(), [
      ["Switch to Claude", "Or “use the AI server”, “use this PC”, “back to auto”"],
      ["Speak faster", "Also: change voice, “keep music at 30 percent while you talk”"],
    ]],
  ];
  $("cmds-grid").innerHTML = COMMANDS.map(([group, rows]) => `
    <section class="cmds-group"><h3>${esc(group)}</h3>
      ${rows.map(([say, what]) => `<button type="button" class="cmd" data-say="${esc(J.t ? J.t(say) : say)}">
        <span class="say">“${esc(say)}”</span><span class="what">${esc(what)}</span></button>`).join("")}
    </section>`).join("");
  function showCommands(on) {
    $("cmds").hidden = !on;
    $("cmds-btn").classList.toggle("on", on);
    $("cmds-btn").setAttribute("aria-expanded", String(on));
  }
  $("cmds-btn").addEventListener("click", () => showCommands($("cmds").hidden));
  $("cmds-close").addEventListener("click", () => showCommands(false));
  $("cmds").addEventListener("click", (e) => { if (e.target === $("cmds")) showCommands(false); });
  $("cmds-grid").addEventListener("click", (e) => {
    const b = e.target.closest(".cmd");
    if (!b) return;
    showCommands(false);
    const input = $("text");
    input.value = b.dataset.say;
    input.focus();
    const i = input.value.indexOf("…");          // put the cursor on the part to fill in
    if (i >= 0) input.setSelectionRange(i, i + 1); else input.setSelectionRange(input.value.length, input.value.length);
  });
  document.addEventListener("keydown", (e) => {
    const typing = ["INPUT", "TEXTAREA"].includes(document.activeElement?.tagName);
    if (e.key === "Escape" && !$("cmds").hidden) { showCommands(false); e.stopImmediatePropagation(); return; }
    if (e.key === "Escape" && !$("txt-full").hidden) { $("txt-full").hidden = true; e.stopImmediatePropagation(); return; }
    if (!typing && e.key === "?") { e.preventDefault(); showCommands($("cmds").hidden); }
  }, true);

  // ------------------------------------------------------------------ input
  $("command").addEventListener("submit", async (e) => {
    e.preventDefault();
    const text = $("text").value.trim();
    if (!text) return;
    $("text").value = "";
    try { await api("/api/message", { text }); } catch (err) { toast("ERROR", err.message); }
  });
  $("talk").addEventListener("click", async () => {
    try { await api("/api/talk", {}); } catch (err) { toast("VOICE", "Voice isn't running."); }
  });
  const stopTalking = async () => { try { await api("/api/stop", {}); } catch (_) {} };
  $("stop").addEventListener("click", stopTalking);
  $("hdr-stop").addEventListener("click", stopTalking);

  // tell Jarvis whether this page is the window in front (the mini window shows when it isn't)
  let lastPresence = null;
  function reportPresence(force) {
    const focused = document.visibilityState === "visible" && document.hasFocus();
    if (!force && focused === lastPresence) return;
    lastPresence = focused;
    api("/api/presence", { focused }).catch(() => { lastPresence = null; });
  }
  window.addEventListener("focus", () => reportPresence());
  window.addEventListener("blur", () => reportPresence());
  document.addEventListener("visibilitychange", () => reportPresence());
  setInterval(() => reportPresence(true), 3000);   // re-sent regularly: catches missed events and Jarvis restarts
  $("mini-stop").addEventListener("click", stopTalking);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && ["speaking", "thinking", "listening"].includes(S.status)) { e.preventDefault(); stopTalking(); return; }
    if (e.key === "/" && document.activeElement !== $("text") && document.activeElement?.tagName !== "INPUT") { e.preventDefault(); $("text").focus(); }
  });

  // ------------------------------------------------------------------ confirm + toasts
  let confirmId = null, confirmTimer = null;
  function showConfirm(ev) {
    confirmId = ev.id;
    $("confirm-q").textContent = ev.question;
    $("confirm").classList.add("show");
    let left = Math.round(ev.timeout || 45);
    $("confirm-count").textContent = `${left}s`;
    clearInterval(confirmTimer);
    confirmTimer = setInterval(() => { left--; $("confirm-count").textContent = `${Math.max(0, left)}s`; if (left <= 0) hideConfirm(); }, 1000);
  }
  function hideConfirm() { $("confirm").classList.remove("show"); clearInterval(confirmTimer); confirmId = null; }
  async function answer(yes) {
    const id = confirmId; hideConfirm();
    if (id) try { await api("/api/confirm", { id, answer: yes }); } catch (_) {}
  }
  $("confirm-yes").addEventListener("click", () => answer(true));
  $("confirm-no").addEventListener("click", () => answer(false));
  function toast(title, text) {
    const el = document.createElement("div");
    el.className = "toast"; el.innerHTML = `<b>${esc(title)}</b>${esc(text)}`;
    $("toasts").appendChild(el);
    setTimeout(() => el.remove(), 9000);
  }

  // ------------------------------------------------------------------ start screen
  const splash = $("splash");
  // The HUD starts straight away (Jarvis's voice plays on the PC, so the browser needs no
  // click to allow sound). ?splash shows the intro screen anyway.
  let splashOn = new URLSearchParams(location.search).has("splash");
  $("splash-title").textContent = (J.name || "JARVIS").toUpperCase().split("").join(" ");
  if (!splashOn) splash.classList.add("gone");
  else if (window.JarvisOrb) {
    const sc = $("splash-orb"), sctx = sc.getContext("2d"), so = new window.JarvisOrb();
    const loop = (ts) => {
      if (!splashOn) return;
      const d = Math.min(window.devicePixelRatio || 1, 2), w = sc.clientWidth, h = sc.clientHeight;
      if (sc.width !== Math.round(w * d)) { sc.width = Math.round(w * d); sc.height = Math.round(h * d); }
      sctx.setTransform(d, 0, 0, d, 0, 0);
      sctx.clearRect(0, 0, w, h);
      const r = Math.min(h * 0.16, w * 0.2, 170), cy = h * 0.38;
      so.draw(sctx, w / 2, cy, r, "idle", 0.08, ts, reduceMotion);
      const txt = splash.querySelector(".splash-text");
      const top = `${Math.round(cy + r * 1.1 + 64)}px`;
      if (txt.style.top !== top) txt.style.top = top;
      requestAnimationFrame(loop);
    };
    requestAnimationFrame(loop);
  }
  function enter(silent) {
    splashOn = false;
    splash.classList.add("gone");
    try { sessionStorage.setItem("jarvis.init", "1"); } catch (_) {}
    if (silent && settings.voice_available && settings.speak) changeSettings({ speak: false });
    $("text").focus();
  }
  $("splash-go").addEventListener("click", () => enter(false));
  $("splash-silent").addEventListener("click", () => enter(true));

  // ------------------------------------------------------------------ focus view
  function setFocus(on) {
    document.body.classList.toggle("focus", on);
    try { localStorage.setItem("jarvis.focus", on ? "1" : ""); } catch (_) {}
    setTimeout(resize, 0);
  }
  try { if (localStorage.getItem("jarvis.focus")) setFocus(true); } catch (_) {}
  if (new URLSearchParams(location.search).has("focus")) setFocus(true);
  $("focus-btn").addEventListener("click", () => setFocus(!document.body.classList.contains("focus")));
  document.addEventListener("keydown", (e) => {
    if (splashOn && e.key === "Enter") { enter(false); return; }
    const typing = ["INPUT", "TEXTAREA"].includes(document.activeElement?.tagName);
    if (!typing && (e.key === "f" || e.key === "F")) setFocus(!document.body.classList.contains("focus"));
  });

  // ------------------------------------------------------------------ websocket
  let ws, retry = 0;
  function setLink(ok) {
    $("link-dot").className = `dot ${ok ? "ok" : "bad"}`;
    $("link-text").textContent = ok ? "ONLINE" : "RECONNECTING";
    if (!ok) setState("offline", `Connection to ${NAME} lost`);
  }
  // Lost the connection: wait for Jarvis to answer again. A restarted Jarvis has a new
  // token, so this page can't rejoin it; reload instead (no new tab needed).
  async function reconnect() {
    try {
      const r = await fetch("/alive", { cache: "no-store" });
      const { launch } = await r.json();
      if (launch && J.launch && launch !== J.launch) { location.reload(); return; }
      connect();                                   // same Jarvis (a network blip): just rejoin
    } catch (_) {
      setTimeout(reconnect, 1500);                 // Jarvis still down: keep checking
    }
  }
  function connect() {
    ws = new WebSocket(`ws://${location.host}/ws?token=${encodeURIComponent(J.token)}`);
    ws.onopen = () => { retry = 0; setLink(true); refreshBackends(); refreshTelemetry(); refreshAgenda(); refreshWeather(); refreshVips(); refreshTexts(); refreshHints(); reportPresence(true); };
    ws.onclose = () => { setLink(false); setTimeout(reconnect, Math.min(3000, 500 * 2 ** retry++)); };
    ws.onmessage = (m) => handle(JSON.parse(m.data));
  }
  function handle(ev) {
    switch (ev.type) {
      case "hello":
        settings = ev.settings; renderSettings();
        log.innerHTML = "";
        for (const h of ev.history || []) handle({ ...h, replay: true });
        setState(ev.state.status, ev.state.detail);
        { // preview a state's look: ?demo=listening|thinking|speaking|error
          const demo = new URLSearchParams(location.search).get("demo");
          if (demo) { setState(demo, "Preview"); if (demo === "speaking" || demo === "listening") { S.spk = 0.09; S.mic = 0.07; } }
        }
        break;
      case "state":
        setState(ev.status, ev.detail);
        if (ev.status === "speaking" && ev.detail && !followVoice()) setCaption(ev.detail);
        break;
      case "say": if (followVoice()) sayCaption(ev.text, ev.seconds); break;
      case "level": S.mic = ev.mic; S.spk = ev.spk; $("mic-meter").style.width = `${Math.min(100, ev.mic * 900)}%`; break;
      case "settings": settings = ev; J.launcher = ev.launcher || J.launcher; renderSettings(); break;
      case "user":
        addMsg("user", ev.text, ev);
        if (!ev.replay) { setCaption(`“${ev.text}”`); }
        pending = addMsg("assistant", "", { t: ev.t }); pending.classList.add("pending");
        if (ev.replay) { pending.remove(); pending = null; }
        break;
      case "delta":
        if (!pending) { pending = addMsg("assistant", ""); pending.classList.add("pending"); }
        pending.dataset.raw = (pending.dataset.raw || "") + ev.text;
        pending.querySelector(".body").innerHTML = md(pending.dataset.raw);
        if (!followVoice() || ev.source === "car") setCaption(pending.dataset.raw.replace(/\s+/g, " ").slice(-220));
        scrollLog();
        break;
      case "assistant":
        if (pending) pending.remove();
        pending = null;
        addMsg("assistant", ev.text, ev);
        // with the voice on, the caption is driven by "say" events instead
        if (!ev.replay && (!followVoice() || ev.source === "car"))
          setCaption(ev.text.replace(/[*`#]/g, "").replace(/\s+/g, " ").slice(0, 220));
        break;
      case "tool": addTool(ev); break;
      case "notice": addMsg("notice", ev.text, ev); break;
      case "pages": window.dispatchEvent(new CustomEvent("jarvis:pages")); break;   // saved in SETTINGS > PAGES
      case "reminder": addMsg("reminder", ev.text, ev); if (!ev.replay) toast("REMINDER", ev.text); break;
      case "mail": {
        const line = `New email on ${ev.account} from ${ev.from}: ${ev.subject}`;
        addMsg("notice", line, ev);
        if (!ev.replay && !ev.held) toast(`NEW EMAIL · ${String(ev.account).toUpperCase()}`, `${ev.from}: ${ev.subject}`);
        break;
      }
      case "map": {
        const el = addMsg("notice", ev.caption || "Map", ev);
        el.classList.add("map");
        const img = document.createElement("img");
        img.className = "map-img";
        img.alt = ev.caption || "Map";
        img.src = `/api/map/${encodeURIComponent(ev.id)}.png?w=560&h=350&token=${encodeURIComponent(J.token)}`;
        img.onerror = () => { img.remove(); };       // maps from before a restart are gone
        img.onload = scrollLog;
        el.querySelector(".body").appendChild(img);
        break;
      }
      case "traffic":
        addMsg("notice", ev.text, ev);
        if (!ev.replay) toast("TRAFFIC", ev.text);
        break;
      case "backend":
        backendState = backendState.map((b) => b.name === ev.name
          ? { ...b, status: ev.status === "active" ? "online" : ev.status, detail: ev.detail || "", active: ev.status === "active" }
          : { ...b, active: ev.status === "active" ? false : b.active });
        renderBackends();
        break;
      case "claude_usage":
        lastTurn = ev; settings.claude_fast_spent = ev.fast_spent; renderCredit();
        break;
      case "vips": vipState.items = ev.items; renderVips(); break;
      case "focus": vipState.focus = ev; renderFocus(); break;
      case "texts": refreshTexts(); break;
      case "hints": hints = ev; renderHints(); break;
      case "confirm": showConfirm(ev); break;
      case "confirm_done": if (confirmId === ev.id) hideConfirm(); break;
      case "fs_scan": window.dispatchEvent(new CustomEvent("jarvis:fs_scan", { detail: ev })); break;
      case "fs_show": if (J.fsShow) J.fsShow(ev.path); break;
      case "home_show": if (J.homeShow) J.homeShow(); break;
    }
  }
  connect();
  J.toast = toast;
})();
