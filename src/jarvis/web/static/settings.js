// SETTINGS screen: config.toml as a form. Each section and setting comes from your config.toml plus the
// documented ones in config.example.toml (with their notes). Saving changes only the lines that changed
// (comments stay); the previous file is kept in data/config_backups. Secrets are never sent to this page:
// it only knows whether each is set, and a blank secret box means "keep it".
(() => {
  const J = window.JARVIS;
  const $ = (id) => document.getElementById(id);
  // help text, in the screen's language (languages/ui/<code>.json; the help comes from config.example.toml),
  // with web addresses opening in the browser. Translated whole before the addresses become links.
  const link = (s) => (J.linkify || esc)(J.t ? J.t(s) : s);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const nav = $("cfg-nav"), body = $("cfg-body"), status = $("cfg-status"), search = $("cfg-search");
  const saveBtn = $("cfg-save"), discardBtn = $("cfg-discard"), rawBtn = $("cfg-raw-btn"), restartBtn = $("cfg-restart");

  let snap = null, work = null, orig = "", schema = new Map(), current = null, rawMode = false, rawText = "";
  let loaded = false, modelsData = null, loading = null;
  // guided set-up from HOME > + ADD DEVICES: {key, section, field, title, how, command, result, focus}
  let guide = null;
  let readonly = false;               // showing the LINKED Jarvis's settings (read-only)
  const PAGES = "\u0000pages";         // SETTINGS > PAGES (not a config.toml section)
  const linkedBtn = $("cfg-linked");
  function showLinkedBtn(L) {
    const ok = !!(L && L.linked && L.online && L.settings);
    linkedBtn.hidden = !ok && !readonly;
    const up = ((L && L.name) || "LINKED JARVIS").toUpperCase();
    linkedBtn.textContent = readonly ? "← THIS PC'S SETTINGS" : `READ-ONLY ${up} SETTINGS`;
    linkedBtn.title = readonly ? "Back to this PC's own settings" : `See ${(L && L.name) || "the linked Jarvis"}'s settings (read-only)`;
  }
  window.addEventListener("jarvis:link", (e) => showLinkedBtn(e.detail));
  linkedBtn.onclick = async () => {
    if (!readonly && isDirty() && !confirm("You have unsaved changes here. Leave them unsaved and look at the linked settings?")) return;
    readonly = !readonly;
    guide = null;
    if (rawMode) { rawMode = false; rawBtn.classList.remove("active"); rawBtn.textContent = "EDIT FILE"; }
    $("view-settings").classList.toggle("readonly", readonly);
    current = null;
    showLinkedBtn(J.linkState);
    await load();
  };

  const clone = (x) => JSON.parse(JSON.stringify(x));
  const isObj = (v) => v && typeof v === "object" && !Array.isArray(v);
  const isSecret = (v) => isObj(v) && v.$secret;
  const isToml = (v) => isObj(v) && "$toml" in v;
  const isTable = (v) => isObj(v) && !isSecret(v) && !isToml(v);
  const isAot = (v) => Array.isArray(v) && v.length > 0 && v.every(isTable);
  const SECRET_KEY = /(?:^|_)(?:key|token|password|passwd|secret|pat)$/i;
  const keyIsSecret = (parts, k) => SECRET_KEY.test(k) || (parts.join(".") === "calendar.ics" && k === "url");

  function getAt(parts, root = work) {
    let d = root;
    for (const p of parts) { if (!isObj(d) || !(p in d)) return undefined; d = d[p]; }
    return d;
  }
  function ensureAt(parts) {
    let d = work;
    for (const p of parts) { if (!isObj(d[p]) || isSecret(d[p]) || isToml(d[p])) d[p] = {}; d = d[p]; }
    return d;
  }

  // ---------------------------------------------------------------- sections
  function sections() {
    const out = new Map();
    const add = (parts, array, present) => {
      const key = parts.join(".");
      const s = out.get(key) || { parts, key, array, present: false, help: "", optional: false, fields: [] };
      s.present = s.present || present; s.array = s.array || array;
      out.set(key, s);
    };
    // the documented ones first, in the example's order
    for (const s of schema.values()) add(s.parts, s.array, getAt(s.parts) !== undefined);
    // then anything else in config.toml
    (function walk(d, parts) {
      for (const [k, v] of Object.entries(d)) {
        if (isTable(v)) { add([...parts, k], false, true); walk(v, [...parts, k]); }
        else if (isAot(v)) add([...parts, k], true, true);
      }
    })(work, []);
    if (Object.entries(work).some(([, v]) => !isTable(v) && !isAot(v))) add([], false, true);
    for (const s of out.values()) {
      const sc = schema.get(s.key);
      if (sc) { s.help = sc.help; s.optional = sc.optional; s.fields = sc.fields; }
      else s.optional = true;
    }
    return [...out.values()];
  }

  const title = (s) => (s.parts.length ? s.parts.join(" › ") : "general").toUpperCase();

  // the menu's nested sections start collapsed; opening one (or a section inside it) expands it. Remembered per browser.
  const NAV_OPEN = "jarvis.settings.navOpen";
  let navShownFor;
  const navOpen = new Set((() => { try { return JSON.parse(localStorage.getItem(NAV_OPEN)) || []; } catch { return []; } })());
  const keepNavOpen = () => { try { localStorage.setItem(NAV_OPEN, JSON.stringify([...navOpen])); } catch { /* not kept */ } };

  function renderNav() {
    const q = search.value.trim().toLowerCase();
    const list = sections().filter((s) => !q || s.key.toLowerCase().includes(q) || (s.help || "").toLowerCase().includes(q)
      || s.fields.some((f) => f.key.toLowerCase().includes(q) || (f.help || "").toLowerCase().includes(q)));
    const isHome = (s) => s.key === "home" || s.key.startsWith("home.");
    // the menu as a tree: PAGES (with HOME's sections under it), then every other section under its nearest parent
    const keys = new Set(list.map((s) => s.key));
    const parentOf = (s) => {
      if (!readonly && s.key === "home") return PAGES;
      for (let n = s.parts.length - 1; n > 0; n--) { const k = s.parts.slice(0, n).join("."); if (keys.has(k)) return k; }
      return null;
    };
    const rows = [];
    if (!readonly) rows.push({ key: PAGES, parent: null, pages: true });
    for (const s of readonly ? [] : list.filter(isHome)) rows.push({ key: s.key, parent: parentOf(s), s });
    for (const s of list.filter((x) => readonly || !isHome(x))) rows.push({ key: s.key, parent: parentOf(s), s });
    const byKey = new Map(rows.map((r) => [r.key, r]));
    const hasKids = new Set(rows.map((r) => r.parent).filter((p) => p !== null));
    if (current !== navShownFor) {                           // a section opened from anywhere: its parents open too
      navShownFor = current;
      for (let p = byKey.get(current)?.parent; p != null; p = byKey.get(p)?.parent) navOpen.add(p);
      keepNavOpen();
    }
    const depth = (r) => { let d = 0; for (let p = r.parent; p != null; p = byKey.get(p)?.parent) d++; return d; };
    const shown = (r) => { for (let p = r.parent; p != null; p = byKey.get(p)?.parent) if (!q && !navOpen.has(p)) return false; return true; };
    const twisty = (r) => hasKids.has(r.key)
      ? `<span class="cfg-tw" data-tw="${esc(r.key)}" title="${navOpen.has(r.key) || q ? "Collapse" : "Expand"}">${navOpen.has(r.key) || q ? "▾" : "▸"}</span>`
      : `<span class="cfg-tw none"></span>`;
    const html = rows.filter(shown).map((r) => {
      const pad = `style="padding-left:${6 + depth(r) * 14}px"`;
      if (r.pages) return `<button class="cfg-nav-item cfg-nav-pages${current === PAGES ? " active" : ""}" data-pages ${pad}
        title="Build your own tabs from a server or web API, without code">${twisty(r)}PAGES <i>your own tabs</i></button>`;
      const s = r.s;
      return `<button class="cfg-nav-item${s.key === current ? " active" : ""}${s.present ? "" : " absent"}" data-key="${esc(s.key)}" ${pad}
        title="${esc(s.present ? s.key || "settings outside any section" : "Not set up — click to see it and add it")}">
        ${twisty(r)}${esc(s.parts.length ? s.parts[s.parts.length - 1] : "general")}${s.array ? " <i>[ ]</i>" : ""}${s.present ? "" : " <i>+</i>"}</button>`;
    }).join("");
    nav.innerHTML = html || `<div class="cfg-empty">Nothing matches.</div>`;
  }

  // ---------------------------------------------------------------- fields
  function kindOf(v) {
    if (isSecret(v)) return "secret";
    if (typeof v === "boolean") return "bool";
    if (typeof v === "number") return Number.isInteger(v) ? "int" : "float";
    if (typeof v === "string") return "str";
    if (Array.isArray(v) && v.every((x) => typeof x === "string")) return "list";
    return "toml";
  }
  function tomlOf(v) {
    if (isToml(v)) return v.$toml;
    const one = (x) => typeof x === "string" ? JSON.stringify(x) : Array.isArray(x) ? `[${x.map(one).join(", ")}]`
      : isObj(x) ? `{ ${Object.entries(x).map(([k, y]) => `${/^[A-Za-z0-9_-]+$/.test(k) ? k : JSON.stringify(k)} = ${one(y)}`).join(", ")} }` : String(x);
    return one(v);
  }

  function fieldHtml(id, key, v, help, opts = {}) {
    const k = kindOf(v);
    let input;
    if (k === "bool") input = `<label class="cfg-switch"><input type="checkbox" data-f="${id}" ${v ? "checked" : ""}><span>${v ? "ON" : "OFF"}</span></label>`;
    else if (k === "int" || k === "float") input = `<input class="cfg-in num" type="number" step="${k === "int" ? 1 : "any"}" data-f="${id}" value="${esc(v)}">`;
    else if (k === "secret") input = `<input class="cfg-in" type="password" autocomplete="new-password" data-f="${id}" value="${esc(v.$new ?? "")}"
        placeholder="${v.set ? "saved — type a new one to replace it" : "not set"}">${v.set && v.$new === undefined ? `<button class="cfg-link" data-clear="${id}" title="Remove the saved value">clear</button>` : ""}`;
    else if (k === "str") input = `<input class="cfg-in" type="text" spellcheck="false" data-f="${id}" value="${esc(v)}">`;
    else if (k === "list") input = `<textarea class="cfg-in" rows="${Math.min(8, Math.max(2, v.length + 1))}" spellcheck="false" data-f="${id}" placeholder="one per line">${esc(v.join("\n"))}</textarea>`;
    else input = `<textarea class="cfg-in mono" rows="2" spellcheck="false" data-f="${id}" title="TOML value">${esc(tomlOf(v))}</textarea>`;
    const ov = opts.override !== undefined ? `<div class="cfg-ov">Changed by voice to <b>${esc(opts.override)}</b>, which wins over this (data/user_settings.json).</div>` : "";
    return `<div class="cfg-field">
      <div class="cfg-key">${esc(key)}${k === "secret" ? ` <span class="cfg-tag">SECRET</span>` : ""}
        ${opts.removable ? `<button class="cfg-x" data-rm="${id}" title="Remove this setting from config.toml">×</button>` : ""}</div>
      <div class="cfg-val">${input}</div>
      ${help ? `<div class="cfg-help">${link(help)}</div>` : ""}${ov}</div>`;
  }

  function unsetHtml(id, f) {
    return `<div class="cfg-field unset">
      <div class="cfg-key">${esc(f.key)}</div>
      <div class="cfg-val"><span class="cfg-def">${f.default === "" ? "(empty)" : esc(tomlOf(f.default))}</span>
        <button class="cfg-link" data-set="${id}">set</button></div>
      ${f.help ? `<div class="cfg-help">${link(f.help)}</div>` : ""}</div>`;
  }

  // every input on screen maps to a place in `work`
  let slots = [];
  function slot(container, key, parts, schemaField) { slots.push({ container, key, parts, schemaField }); return slots.length - 1; }

  function tableFields(container, sec, parts) {
    const docs = new Map(sec.fields.map((f) => [f.key, f]));
    const rows = [];
    for (const [k, v] of Object.entries(container)) {
      if (k === "$index" || isTable(v) || isAot(v)) continue;
      const f = docs.get(k);
      const ovKey = [...parts, k].join(".");
      rows.push(fieldHtml(slot(container, k, parts, f), k, v, f?.help,
        { removable: true, override: snap.overrides?.[ovKey] }));
    }
    for (const f of sec.fields) {
      if (f.key in container || f.key.includes(".")) continue;
      rows.push(unsetHtml(slot(container, f.key, parts, f), f));
    }
    rows.push(`<div class="cfg-add" data-add="${slot(container, null, parts, null)}">
      <input class="cfg-in" placeholder="new setting name" data-addk>
      <select class="cfg-in" data-addt><option value="str">text</option><option value="int">number</option>
        <option value="bool">on / off</option><option value="list">list</option></select>
      <button class="btn" data-addgo>ADD</button></div>`);
    return rows.join("");
  }

  function renderBody() {
    if (current === PAGES) {                   // SETTINGS > PAGES: the page builder (pagesbuilder.js)
      if (readonly) current = null;
      else { J.pagesBuilder.render(body); return; }
    }
    renderForm();
    if (readonly) {                 // the linked Jarvis's settings: look, don't touch
      const who = (J.linkState && J.linkState.name) || "the linked Jarvis";
      body.insertAdjacentHTML("afterbegin", `<div class="cfg-ro"><b>READ-ONLY: ${esc(who.toUpperCase())}'S SETTINGS</b>
        <span>What ${esc(who)} uses now. Change them on that PC; secrets show only whether they're set.</span></div>`);
      body.querySelectorAll("input, textarea, select, button").forEach((el) => { el.disabled = true; });
      body.querySelectorAll("[data-set], [data-rm], [data-clear], [data-rmsec], [data-rmitem], .cfg-add, [data-models]")
        .forEach((el) => { el.hidden = true; });
      return;
    }
    if (guide && !rawMode) {
      body.insertAdjacentHTML("afterbegin", guideHtml());
      wireGuide();
    }
  }

  function renderForm() {
    slots = [];
    if (rawMode) {
      body.innerHTML = `<div class="cfg-head"><h3>CONFIG.TOML</h3>
        <p class="cfg-help">The whole file. Saved secrets appear as <code>"__KEEP:…__"</code> markers: leave them as they are
        to keep the saved value, or replace one with a new value. Checked before it's saved.</p></div>
        <textarea class="cfg-raw" id="cfg-raw" spellcheck="false">${esc(rawText)}</textarea>`;
      $("cfg-raw").addEventListener("input", (e) => { rawText = e.target.value; dirty(); });
      return;
    }
    const sec = sections().find((s) => s.key === current) || sections()[0];
    if (!sec) { body.innerHTML = `<div class="cfg-empty">No settings.</div>`; return; }
    current = sec.key;
    const head = `<div class="cfg-head"><h3>${esc(title(sec))}</h3>${sec.help ? `<p class="cfg-help">${link(sec.help)}</p>` : ""}</div>`;
    const v = getAt(sec.parts);
    if (v === undefined || (sec.array && Array.isArray(v) && !v.length)) {
      body.innerHTML = head + `<div class="cfg-absent">Not in your config.toml.
        <button class="btn primary" data-create>${sec.array ? "ADD ONE" : "ADD THIS SECTION"}</button></div>`
        + (sec.fields.length ? `<div class="cfg-preview">${sec.fields.map((f) => unsetHtml(-1, f)).join("")}</div>` : "");
      body.querySelector("[data-create]").onclick = () => { create(sec); };
      return;
    }
    let html = head;
    if (sec.key === "llm" || sec.key.startsWith("llm.") && sec.key !== "llm.claude") {
      html += `<div class="cfg-models"><button class="btn" data-models>CHECK AI MODELS</button>
        <span class="cfg-help">Asks the AI servers ${esc(J.name || "Jarvis")} is using now (the saved settings) about their models: size, context, memory, tools.</span>
        <div class="mi-list" id="cfg-models-out"></div></div>`;
    }
    if (sec.key === "voice") html += langsHtml();
    if (sec.key === "home.nest") {
      html += `<div class="cfg-models cfg-reauth"><button class="btn primary" data-nest-signin>RE-AUTHORIZE NEST</button>
        <span class="cfg-help" id="cfg-nest-out">Opens Google's sign-in page in this PC's browser; choose the account that owns the thermostat and allow access.</span>
        <p class="cfg-help cfg-reauth-note">Signed out every 7 days? Google does that while the OAuth consent screen (Google Cloud) is in Testing: publishing it ("In production") keeps the sign-in.</p></div>`;
    }
    if (sec.array) {
      html += v.map((item, n) => `<div class="cfg-item"><div class="cfg-item-head"><b>${esc(item.name || item.label || item.address || `#${n + 1}`)}</b>
          <button class="cfg-link danger" data-rmitem="${n}">remove</button></div>${tableFields(item, sec, sec.parts)}</div>`).join("");
      html += `<button class="btn" data-additem>+ ADD ANOTHER</button>`;
    } else {
      html += tableFields(v, sec, sec.parts);
      if (sec.parts.length) html += `<div class="cfg-foot"><button class="cfg-link danger" data-rmsec>remove this section</button></div>`;
    }
    body.innerHTML = html;
    wire(sec);
    if (sec.key === "voice") wireLangs();
  }

  // ---------------------------------------------------------------- LANGUAGES (SETTINGS > voice)
  // Which languages Jarvis listens and answers in ([voice] languages, the main one first), and the voice for
  // each: the main language's is tts_voice when the voice engine speaks it, the others' are language_voices.
  // Changes go in the form like any other setting: SAVE, then RESTART JARVIS. ▶ plays the voice on this PC.
  let langCat = null, langCatLoading = false;
  function langState() {
    const v = getAt(["voice"]) || {};
    const on = Array.isArray(v.languages) && v.languages.length ? v.languages.slice() : ["en"];
    const lv = isObj(v.language_voices) ? v.language_voices : {};
    return { v, on, main: on[0], lv, engine: v.tts_engine || "kokoro" };
  }
  // the language a voice speaks ("bm_daniel" -> "en"), or null for one no language lists
  const voiceOwner = (voice) => (langCat.languages.find((x) => Object.values(x.voices).some((l) => l.includes(voice))) || {}).code || null;
  function langVoice(L, st) {
    const owner = voiceOwner(st.v.tts_voice);
    const usesMain = L.code === st.main && L.defaults[st.engine] !== undefined && (owner === null || owner === L.code);
    if (usesMain) return { usesMain, voice: st.v.tts_voice, engines: [st.engine] };
    const first = L.defaults[st.engine] !== undefined ? st.engine : Object.keys(L.defaults)[0];
    return { usesMain, voice: st.lv[L.code] || L.defaults[first], engines: Object.keys(L.voices) };
  }
  function langsHtml() {
    if (!langCat) {
      if (!langCatLoading) {
        langCatLoading = true;
        J.api("/api/languages").then((c) => { langCat = c; if (current === "voice") renderBody(); })
          .catch(() => { langCat = { languages: [], error: true }; if (current === "voice") renderBody(); })
          .finally(() => { langCatLoading = false; });
      }
      return `<div class="cfg-langs"><h4>LANGUAGES</h4><span class="cfg-help">Loading…</span></div>`;
    }
    if (langCat.error || !langCat.languages.length) return "";
    const st = langState();
    const stt = String(st.v.stt_model || "");
    const cohere = String(st.v.stt_engine || "").toLowerCase() === "cohere";   // hears all its languages
    const sttNote = !cohere && st.on.some((c) => c !== "en") && stt.endsWith(".en")
      ? `<span class="cfg-help">Whisper <code>${esc(stt)}</code> hears English only, so Jarvis uses <code>${esc(stt.slice(0, -3))}</code> with these languages (a little slower${/^(tiny|base)\./.test(stt) ? `; <code>small</code> hears other languages better` : ""}).</span>` : "";
    const rows = langCat.languages.map((L) => {
      const on = st.on.includes(L.code), isMain = L.code === st.main;
      const lv = langVoice(L, st);
      const opts = lv.engines.map((e) => {
        const names = L.voices[e] || [];
        const list = names.includes(lv.voice) || e !== lv.engines[0] || !lv.voice ? names : [lv.voice, ...names];
        return `<optgroup label="${esc(e.toUpperCase())}">${list.map((n) =>
          `<option value="${esc(n)}" ${n === lv.voice ? "selected" : ""}>${esc(n)}</option>`).join("")}</optgroup>`;
      }).join("");
      const note = isMain && !lv.usesMain
        ? `<div class="note">The main voice (${esc(st.engine)} ${esc(st.v.tts_voice || "")}) doesn't speak ${esc(L.name)}, so ${esc(L.name)} uses this voice.</div>`
        : isMain ? `<div class="note">Main language: the voice engine's own voice (<code>tts_voice</code>). Startup, announcements and unclear speech use it.</div>` : "";
      return `<div class="cfg-lang ${on ? "" : "off"}" data-lang="${esc(L.code)}">
        <label class="nm"><input type="checkbox" data-lang-on ${on ? "checked" : ""} ${isMain && st.on.length === 1 ? "disabled" : ""}>
          ${esc(L.name)} <small>${esc(L.native)} · ${esc(L.code)}</small></label>
        <label class="main-pick ${isMain ? "on" : ""}" title="The main language"><input type="radio" name="lang-main" data-lang-main ${isMain ? "checked" : ""}>MAIN</label>
        <select class="cfg-in" data-lang-voice title="${lv.usesMain ? "tts_voice" : `language_voices.${esc(L.code)}`}">${opts}</select>
        <button class="btn" data-lang-play title="Hear this voice on this PC">▶</button>
        ${note}</div>`;
    }).join("");
    return `<div class="cfg-langs"><h4>LANGUAGES</h4>
      <span class="cfg-help">The languages Jarvis listens and answers in. With more than one, each spoken request's language is detected (or fixed with the Language switch under AUDIO). Add a language with a file in src/jarvis/languages (docs/adding-a-language.md).</span>
      ${sttNote}${rows}</div>`;
  }
  function wireLangs() {
    const box = body.querySelector(".cfg-langs");
    if (!box || !langCat) return;
    const put = (on) => { ensureAt(["voice"]).languages = on; changed(); flash("Changed in the form. SAVE, then RESTART JARVIS to use it."); };
    box.querySelectorAll(".cfg-lang").forEach((row) => {
      const code = row.dataset.lang, L = langCat.languages.find((x) => x.code === code);
      row.querySelector("[data-lang-on]").onchange = (e) => {
        const st = langState();
        put(e.target.checked ? [...st.on.filter((c) => c !== code), code] : st.on.filter((c) => c !== code));
      };
      row.querySelector("[data-lang-main]").onchange = () => {
        const st = langState();
        put([code, ...st.on.filter((c) => c !== code)]);
      };
      row.querySelector("[data-lang-voice]").onchange = (e) => {
        const st = langState(), lv = langVoice(L, st), v = ensureAt(["voice"]);
        if (lv.usesMain) v.tts_voice = e.target.value;
        else {
          if (!isObj(v.language_voices)) v.language_voices = {};
          v.language_voices[code] = e.target.value;
        }
        changed();
        flash("Changed in the form. SAVE, then RESTART JARVIS to use it.");
      };
      row.querySelector("[data-lang-play]").onclick = async (e) => {
        const btn = e.currentTarget, voice = row.querySelector("[data-lang-voice]").value;
        btn.disabled = true;
        flash(`PLAYING ${voice}… (the first time loads the voice)`);
        try {
          const r = await fetch("/api/languages/sample", {
            method: "POST", headers: { "X-Jarvis-Token": J.token, "Content-Type": "application/json" },
            body: JSON.stringify({ code, voice }),
          });
          const res = await r.json();
          flash(res.ok ? `Played ${res.said}.` : `Couldn't play it: ${res.error}`, res.ok ? "good" : "bad");
        } catch (err) { flash(`Couldn't play it (${err.message}).`, "bad"); }
        btn.disabled = false;
      };
    });
  }

  // ---------------------------------------------------------------- RE-AUTHORIZE NEST (SETTINGS > home > nest)
  let nestTimer = null;
  function nestShow(st) {
    const out = $("cfg-nest-out");
    if (!out || !st) return;
    if (st.state === "waiting") {
      out.innerHTML = `WAITING FOR GOOGLE… finish the sign-in in the browser tab that opened${st.url ? ` (didn't open? <a href="${esc(st.url)}" target="_blank" rel="noopener">open it</a>)` : ""}.`;
      out.className = "cfg-help";
      return;
    }
    const just = st.state === "done" || st.state === "failed";
    const now = st.account === "ok" ? `Signed in${st.since ? ` since ${esc(st.since)}` : ""}.`
      : st.account === "noaccess" ? `⚠ ${esc(st.problem)}` : st.account === "signin" ? "Not signed in yet." : "";
    out.innerHTML = just ? `${st.ok ? "✓" : "✗"} ${esc(st.message)}` : now;
    out.className = `cfg-help ${just ? (st.ok ? "good" : "bad") : st.account === "noaccess" ? "bad" : ""}`;
  }
  async function nestPoll(url) {
    clearTimeout(nestTimer);
    let st;
    try { st = await J.api("/api/home/nest/signin"); } catch { return; }
    if (url && st.state === "waiting") st.url = url;
    nestShow(st);
    if (st.state === "waiting" && $("cfg-nest-out")) nestTimer = setTimeout(() => nestPoll(url), 2000);
  }
  function wireNest() {
    const btn = body.querySelector("[data-nest-signin]");
    nestPoll();
    btn.onclick = async () => {
      if (isDirty()) { flash("SAVE your changes first: the sign-in uses the saved settings.", "warn"); return; }
      btn.disabled = true;
      try {
        const r = await J.api("/api/home/nest/signin", {});
        if (!r.ok) { $("cfg-nest-out").textContent = `✗ ${r.error}`; $("cfg-nest-out").className = "cfg-help bad"; return; }
        nestShow({ state: "waiting", url: r.url });
        nestPoll(r.url);
      } catch (e) {
        $("cfg-nest-out").textContent = `✗ Couldn't start the sign-in (${e.message}).`;
      } finally { btn.disabled = false; }
    };
  }

  function blank(sec) {
    const o = {};
    for (const f of sec.fields) {
      if (f.key.includes(".") || f.optional) continue;
      o[f.key] = keyIsSecret(sec.parts, f.key) ? { $secret: true, set: false, $new: "" } : clone(f.default);
    }
    return o;
  }
  function create(sec) {
    if (sec.array) {
      const parent = ensureAt(sec.parts.slice(0, -1)), k = sec.parts[sec.parts.length - 1];
      if (!Array.isArray(parent[k])) parent[k] = [];
      parent[k].push(blank(sec));
    } else {
      const t = ensureAt(sec.parts);
      Object.assign(t, { ...blank(sec), ...t });
    }
    changed();
  }

  function wire(sec) {
    body.querySelectorAll("[data-f]").forEach((el) => {
      const s = slots[+el.dataset.f];
      const ev = el.type === "checkbox" ? "change" : "input";
      el.addEventListener(ev, () => {
        const old = s.container[s.key];
        const k = kindOf(old);
        if (k === "bool") { s.container[s.key] = el.checked; el.nextElementSibling.textContent = el.checked ? "ON" : "OFF"; }
        else if (k === "int" || k === "float") { const n = el.value === "" ? 0 : Number(el.value); if (!Number.isNaN(n)) s.container[s.key] = k === "int" ? Math.trunc(n) : n; }
        else if (k === "secret") { if (el.value) old.$new = el.value; else delete old.$new; }
        else if (k === "str") s.container[s.key] = el.value;
        else if (k === "list") s.container[s.key] = el.value.split("\n").map((x) => x.trim()).filter(Boolean);
        else s.container[s.key] = { $toml: el.value };
        dirty();
      });
    });
    body.querySelectorAll("[data-clear]").forEach((b) => b.onclick = () => { const s = slots[+b.dataset.clear]; s.container[s.key].$new = ""; s.container[s.key].set = false; changed(); });
    body.querySelectorAll("[data-rm]").forEach((b) => b.onclick = () => { const s = slots[+b.dataset.rm]; delete s.container[s.key]; changed(); });
    body.querySelectorAll("[data-set]").forEach((b) => b.onclick = () => {
      const s = slots[+b.dataset.set];
      s.container[s.key] = keyIsSecret(s.parts, s.key) ? { $secret: true, set: false, $new: "" } : clone(s.schemaField.default);
      changed();
    });
    body.querySelectorAll("[data-add]").forEach((row) => {
      const s = slots[+row.dataset.add];
      row.querySelector("[data-addgo]").onclick = () => {
        const k = row.querySelector("[data-addk]").value.trim();
        if (!k) return;
        if (k in s.container) { flash(`"${k}" is already here.`); return; }
        const t = row.querySelector("[data-addt]").value;
        s.container[k] = keyIsSecret(s.parts, k) ? { $secret: true, set: false, $new: "" }
          : { str: "", int: 0, bool: false, list: [] }[t];
        changed();
      };
    });
    body.querySelectorAll("[data-rmitem]").forEach((b) => b.onclick = () => {
      const arr = getAt(sec.parts); arr.splice(+b.dataset.rmitem, 1);
      if (!arr.length) { const parent = getAt(sec.parts.slice(0, -1)); delete parent[sec.parts[sec.parts.length - 1]]; }
      changed();
    });
    if (body.querySelector("[data-nest-signin]")) wireNest();
    const models = body.querySelector("[data-models]");
    if (models) {
      showModels();                                   // keep the last check across redraws
      models.onclick = async () => {
        models.disabled = true; $("cfg-models-out").innerHTML = `<div class="cfg-help">Asking…</div>`;
        try {
          modelsData = await J.api("/api/llm/models");
        } catch (e) {
          modelsData = { error: e.message || String(e) };
        }
        models.disabled = false;
        showModels();
      };
    }
    const addItem = body.querySelector("[data-additem]");
    if (addItem) addItem.onclick = () => { getAt(sec.parts).push(blank(sec)); changed(); };
    const rmSec = body.querySelector("[data-rmsec]");
    if (rmSec) rmSec.onclick = () => {
      if (!confirm(`Remove the whole ${title(sec)} section from config.toml?`)) return;
      const parent = getAt(sec.parts.slice(0, -1)); delete parent[sec.parts[sec.parts.length - 1]];
      changed();
    };
  }

  // ---------------------------------------------------------------- CHECK AI MODELS: details + suggested fixes
  const ROLE = { primary: "MAIN", fallback: "FALLBACK" };
  const valueAt = (key) => { const p = key.split("."); const c = getAt(p.slice(0, -1)); return c ? c[p[p.length - 1]] : undefined; };
  function setValue(key, value) {
    const p = key.split(".");
    ensureAt(p.slice(0, -1))[p[p.length - 1]] = value;
  }
  function showModels() {
    const out = $("cfg-models-out");
    if (!out || modelsData === null) return;
    if (modelsData.error) { out.innerHTML = `<div class="mi-warn">Couldn't ask: ${esc(modelsData.error)}</div>`; return; }
    if (!modelsData.length) { out.innerHTML = `<div class="cfg-help">No AI server is configured yet.</div>`; return; }
    out.innerHTML = modelsData.map((d, i) => `<div>${J.modelInfoHtml(d, `${ROLE[d.role] || d.role} · ${d.label || ""}`)}
      ${(d.suggest || []).map((s, j) => {
        const now = valueAt(s.key);
        const done = !s.action && now === s.value;
        const pick = s.choices ? `<select class="cfg-in mi-pick" data-pick="${i}.${j}">${s.choices.map((c) =>
          `<option ${c === s.value ? "selected" : ""}>${esc(c)}</option>`).join("")}</select>` : "";
        return `<div class="mi-fix"><div>${esc(s.reason)}</div>
          ${s.action ? "" : `<div class="mi-change"><code>${esc(s.key)}</code>: ${esc(JSON.stringify(now ?? ""))} → ${pick || `<b>${esc(JSON.stringify(s.value))}</b>`}</div>`}
          <button class="btn" data-apply="${i}.${j}" ${done ? "disabled" : ""}>${done ? "APPLIED" : s.action === "grow" ? "MAKE 16K COPY" : "APPLY"}</button></div>`;
      }).join("")}</div>`).join("");
    out.querySelectorAll("[data-apply]").forEach((b) => b.onclick = () => applyFix(b));
  }
  async function applyFix(btn) {
    const [i, j] = btn.dataset.apply.split(".").map(Number);
    const s = modelsData[i].suggest[j];
    if (s.action === "grow") {
      if (!confirm(`Create a 16k-context copy of ${s.model} on that Ollama server and switch ${s.key} to it?`)) return;
      btn.disabled = true; btn.textContent = "MAKING…";
      let r;
      try { r = await J.api("/api/llm/grow", { url: s.url, model: s.model }); } catch (e) { r = { error: e.message }; }
      if (r.error) { flash(r.error, "bad"); btn.disabled = false; btn.textContent = "MAKE 16K COPY"; return; }
      setValue(s.key, r.model);
      s.action = null; s.value = r.model;
    } else {
      const sel = $("cfg-models-out").querySelector(`[data-pick="${i}.${j}"]`);
      const value = sel ? sel.value : s.value;
      if (!confirm(`Change ${s.key}\nfrom ${JSON.stringify(valueAt(s.key) ?? "")}\nto   ${JSON.stringify(value)}?`)) return;
      setValue(s.key, value);
      s.value = value;
    }
    changed();
    flash(`Changed in the form. SAVE, then RESTART ${(J.name || "Jarvis").toUpperCase()} to use it.`);
  }

  // ---------------------------------------------------------------- state
  function isDirty() { return rawMode ? rawText !== snap.raw : JSON.stringify(work) !== orig; }
  function dirty() {
    const d = isDirty();
    const gc = body.querySelector("[data-guide-check]");
    if (gc && !gc.disabled) gc.textContent = d ? "SAVE & CHECK" : "CHECK";
    saveBtn.disabled = discardBtn.disabled = !d;
    status.textContent = readonly ? "" : d ? "UNSAVED CHANGES" : snap.exists ? "" : "No config.toml yet: showing the example. Saving creates it.";
    status.className = "cfg-status" + (d ? " warn" : "");
  }
  function changed() { renderNav(); renderBody(); dirty(); }
  function flash(msg, cls = "") { status.textContent = msg; status.className = "cfg-status " + cls; }

  function forServer(d) {
    if (isSecret(d)) return d.$new !== undefined ? d.$new : { $keep: true };
    if (Array.isArray(d)) return d.map(forServer);
    if (isObj(d)) return Object.fromEntries(Object.entries(d).map(([k, v]) => [k, forServer(v)]));
    return d;
  }

  async function load() {
    try {
      snap = await J.api(readonly ? "/api/config?linked=1" : "/api/config");
    } catch (e) { body.innerHTML = `<div class="cfg-empty">Couldn't read the settings (${esc(e.message)}).</div>`; return; }
    schema = new Map(snap.schema.sections.map((s) => [s.path, s]));
    work = snap.data;
    // array items remember their place, so a saved secret stays with its item when others are removed
    (function mark(d) {
      for (const v of Object.values(d)) {
        if (isAot(v)) v.forEach((it, n) => { it.$index = n; mark(it); });
        else if (isTable(v)) mark(v);
      }
    })(work);
    orig = JSON.stringify(work);
    rawText = snap.raw;
    restartBtn.hidden = !snap.can_restart;
    loaded = true;
    renderNav(); renderBody(); dirty();
  }

  async function save() {
    if (readonly) return;           // never: the linked Jarvis's settings are read-only here
    saveBtn.disabled = true;
    flash("SAVING…");
    try {
      const r = await fetch("/api/config", {
        method: "POST", headers: { "X-Jarvis-Token": J.token, "Content-Type": "application/json" },
        body: JSON.stringify(rawMode ? { raw: rawText } : { data: forServer(work) }),
      });
      const res = await r.json();
      if (!res.ok) { flash(res.error || "Couldn't save.", "bad"); saveBtn.disabled = false; return; }
      await load();
      flash(res.changed ? `${res.message}${res.backup ? ` Previous copy: data/config_backups/${res.backup}` : ""}` : res.message, "good");
      if (res.changed && snap.can_restart) restartBtn.classList.add("primary");
    } catch (e) { flash(`Couldn't save (${e.message}).`, "bad"); saveBtn.disabled = false; }
  }

  // ---------------------------------------------------------------- wiring
  nav.addEventListener("click", (e) => {
    const tw = e.target.closest("[data-tw]");
    if (tw) {                                                // the arrow: just open or close the group
      const k = tw.closest("[data-pages]") ? PAGES : tw.dataset.tw;   // (PAGES' key can't sit in an attribute)
      if (search.value.trim()) return;                       // a search shows everything that matches
      if (navOpen.has(k)) navOpen.delete(k); else navOpen.add(k);
      keepNavOpen(); renderNav();
      return;
    }
    const grp = e.target.closest("[data-pages],[data-key]");
    if (grp) { navOpen.add(grp.dataset.key ?? PAGES); keepNavOpen(); }   // opening a group shows what's in it
    if (e.target.closest("[data-pages]")) {
      if (rawMode) toggleRaw();
      current = PAGES;
      renderNav(); renderBody();
      body.scrollTop = 0;
      return;
    }
    const b = e.target.closest("[data-key]");
    if (!b) return;
    current = b.dataset.key;
    if (rawMode) toggleRaw();
    renderNav(); renderBody();
    body.scrollTop = 0;
  });
  search.addEventListener("input", renderNav);
  saveBtn.onclick = save;
  discardBtn.onclick = () => { if (confirm("Throw away the changes you haven't saved?")) load(); };
  function toggleRaw() {
    if (!rawMode && JSON.stringify(work) !== orig) { flash("Save or discard your form changes before editing the file.", "warn"); return; }
    if (rawMode && rawText !== snap.raw) { flash("Save or discard your edits to the file first.", "warn"); return; }
    rawMode = !rawMode;
    rawBtn.classList.toggle("active", rawMode);
    rawBtn.textContent = rawMode ? "FORM" : "EDIT FILE";
    renderBody(); dirty();
  }
  rawBtn.onclick = toggleRaw;
  restartBtn.onclick = async () => {
    if (isDirty() && !confirm("You have unsaved changes. Restart anyway (they'll be lost)?")) return;
    if (!confirm(`Restart ${J.name || "Jarvis"} now? It'll be back in about half a minute, and this page reloads by itself.`)) return;
    try { await J.api("/api/restart", {}); flash(`RESTARTING… this page reloads when ${J.name || "Jarvis"} is back.`, "good"); }
    catch (e) { flash(`Couldn't restart (${e.message}).`, "bad"); }
  };
  $("cfg-quit").onclick = async () => {
    const name = J.name || "Jarvis";
    const launcher = J.launcher || "Start-Jarvis.cmd";
    if (isDirty() && !confirm("You have unsaved changes. Quit anyway (they'll be lost)?")) return;
    if (!confirm(`Quit ${name}? Voice, announcements and this HUD stop until you start it again (${launcher}).`)) return;
    try { await J.api("/api/quit", {}); } catch (e) { flash(`Couldn't quit (${e.message}).`, "bad"); return; }
    loaded = false;                                  // no "unsaved changes" prompt on the way out
    const veil = document.createElement("div");      // over the page, so the HUD's own timers keep their elements
    veil.className = "quit-msg";
    veil.innerHTML = `<h2>${esc(name.toUpperCase())} HAS SHUT DOWN</h2>
      <p>You can close this window. Start ${esc(name)} again with ${esc(launcher)}; this page reloads by itself when it's back.</p>`;
    document.body.appendChild(veil);
    setTimeout(() => window.close(), 1500);          // works for the app window Jarvis opened; harmless otherwise
  };
  window.addEventListener("beforeunload", (e) => { if (loaded && isDirty()) { e.preventDefault(); e.returnValue = ""; } });
  function ensureLoaded() {
    if (loaded) return Promise.resolve();
    if (!loading) loading = load().finally(() => { loading = null; });
    return loading;
  }
  window.addEventListener("jarvis:view", (e) => { if (e.detail === "settings") ensureLoaded(); });

  // ---------------------------------------------------------------- guided set-up (HOME > + ADD DEVICES links here)
  function guideHtml() {
    const g = guide, r = g.result;
    const here = current === g.section;
    const steps = [
      here ? (g.field ? `Fill in <b>${esc(g.field)}</b> (highlighted below)${g.how && g.how !== g.command ? `: ${link(g.how)}` : ""}.`
                      : `Its section, <b>${esc(g.section)}</b>, is below: nothing has to be filled in there.`)
           : `Go back to <button class="cfg-link" data-guide-go>${esc(g.section)}</button>.`,
      "SAVE (the button below does it for you).",
      ...(g.command ? [`Sign in: in a terminal in the Jarvis folder, run <code>${esc(g.command)}</code>
        (<button class="cfg-link" data-guide-copy>copy</button>) and follow its questions.`] : []),
      `CHECK that it works, then go back to your devices.`,
    ];
    return `<div class="cfg-guide" role="region" aria-label="Setting up ${esc(g.title)}">
      <div class="cfg-guide-head"><b>SETTING UP ${esc(g.title.toUpperCase())}</b>
        <button class="cfg-x" data-guide-x title="Close this guide">×</button></div>
      <ol class="cfg-guide-steps">${steps.map((s) => `<li>${s}</li>`).join("")}</ol>
      <div class="cfg-guide-foot">
        <button class="btn primary" data-guide-check ${r && r.busy ? "disabled" : ""}>${r && r.busy ? "CHECKING…" : isDirty() ? "SAVE & CHECK" : "CHECK"}</button>
        <button class="btn" data-guide-back>← BACK TO DEVICES</button>
        ${r && !r.busy ? `<span class="cfg-guide-res ${r.ok ? "good" : "bad"}">${r.ok ? "✓ " : "✗ "}${esc(r.message)}</span>` : ""}</div></div>`;
  }

  function wireGuide() {
    const q = (sel) => body.querySelector(sel);
    q("[data-guide-x]").onclick = () => { guide = null; renderBody(); };
    q("[data-guide-check]").onclick = guideCheck;
    q("[data-guide-back]").onclick = guideBack;
    const go = q("[data-guide-go]");
    if (go) go.onclick = () => { current = guide.section; renderNav(); renderBody(); };
    const copy = q("[data-guide-copy]");
    if (copy) copy.onclick = async () => {
      try { await navigator.clipboard.writeText(guide.command); copy.textContent = "copied"; } catch { copy.textContent = "select and copy it"; }
    };
    if (guide.focus && current === guide.section) {        // bring the setting to fill in into view, once
      guide.focus = false;
      const s = guide.field ? slots.findIndex((x) => x.key === guide.field && x.parts.join(".") === guide.section) : -1;
      const el = s >= 0 && (body.querySelector(`[data-f="${s}"]`) || body.querySelector(`[data-set="${s}"]`));
      const row = el && el.closest(".cfg-field");
      if (row) {
        row.classList.add("cfg-hl");
        row.scrollIntoView({ block: "center" });
        if (el.matches("input, textarea")) el.focus();
      } else body.scrollTop = 0;
    }
  }

  async function guideCheck() {
    if (isDirty()) {
      await save();
      if (isDirty()) return;                            // the save failed: its message is in the bar
    }
    guide.result = { busy: true };
    renderBody();
    let r;
    try { r = await J.api("/api/home/check", { key: guide.key }); } catch (e) { r = { ok: false, message: e.message }; }
    if (!guide) return;
    guide.result = r;
    renderBody();
  }

  function guideBack() {
    if (isDirty() && !confirm("You have unsaved changes here. Go back without saving them?")) return;
    const r = guide.result, title = guide.title;
    guide = null;
    renderBody();
    document.querySelector('.tab[data-view="home"]')?.click();
    if (J.openHomeAdd) J.openHomeAdd({ refresh: true, note: r && !r.busy ? { text: `${title}: ${r.message}`, bad: !r.ok } : null });
  }

  // SETTINGS > PAGES > HOME: its sections (the [home] tables), for the builder's links
  J.homeSections = () => (loaded ? sections() : []).filter((s) => s.key === "home" || s.key.startsWith("home."))
    .map((s) => ({ key: s.key, label: s.parts.slice(1).join(" › ") || "home", present: s.present }));
  J.openSettingsSection = (key) => {
    if (rawMode) toggleRaw();
    current = key;
    renderNav(); renderBody();
    body.scrollTop = 0;
    nav.querySelector(".cfg-nav-item.active")?.scrollIntoView({ block: "nearest" });
  };

  // HOME > + ADD DEVICES: open SETTINGS at an account's section, with the setting to fill in ready
  J.openSettings = async (o) => {
    document.querySelector('.tab[data-view="settings"]')?.click();
    await ensureLoaded();
    if (!loaded) return;
    if (rawMode) toggleRaw();
    guide = { ...o, result: null, focus: true };
    current = o.section;
    const sec = sections().find((s) => s.key === o.section);
    if (sec && getAt(sec.parts) === undefined) {            // not in config.toml yet: add it (saved with SAVE)
      const t = ensureAt(sec.parts);
      Object.assign(t, blank(sec));
    }
    const t = sec && getAt(sec.parts);
    if (t && o.field && !(o.field in t)) {
      const f = sec.fields.find((x) => x.key === o.field);
      t[o.field] = keyIsSecret(sec.parts, o.field) ? { $secret: true, set: false, $new: "" } : clone(f ? f.default : "");
    }
    changed();
    nav.querySelector(".cfg-nav-item.active")?.scrollIntoView({ block: "nearest" });   // the section in the list too
  };
})();
