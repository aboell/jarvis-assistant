// SETUP window: the first-run questions (opens by itself when there's no config.toml yet; also from SETTINGS).
// Answers go to config.toml; everything else in it is left as it is.
(() => {
  const J = window.JARVIS;
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const veil = $("setup"), box = $("setup-body"), stepLbl = $("setup-step");
  const back = $("setup-back"), next = $("setup-next"), msg = $("setup-msg");

  let info = null, step = 0, saved = null;
  const A = { name: J.name || "Jarvis", address: "", location: "", units: "imperial", ai: "local", server: "lmstudio",
    url: "http://localhost:1234/v1", model: "", ssh_host: "", local_port: 11435, remote_port: 11434, claude: false,
    vpn: false, vpn_host: "", vpn_restart: "",
    input_device: "", output_device: "", texts_show: false, texts_announce: false, texts_span: "24h" };
  const SPANS = [["12h", "12 hours"], ["24h", "24 hours"], ["2d", "2 days"], ["3d", "3 days"], ["7d", "a week"],
    ["14d", "2 weeks"], ["30d", "30 days"]];
  let models = [], tested = null;

  const STEPS = [
    { title: "YOU", render: you },
    { title: "AI", render: ai, check: checkAi },
    { title: "VOICE", render: voice },
    { title: "PRIVACY", render: privacy },
    { title: "DONE", render: done },
  ];

  function field(label, html, help = "") {
    return `<label class="su-field"><span>${esc(label)}</span>${html}${help ? `<small>${esc(help)}</small>` : ""}</label>`;
  }
  const text = (k, ph = "") => `<input class="cfg-in" data-k="${k}" value="${esc(A[k])}" placeholder="${esc(ph)}" spellcheck="false">`;
  const radio = (k, v, label, help = "") => `<label class="su-choice"><input type="radio" name="${k}" data-k="${k}" value="${esc(v)}" ${A[k] === v ? "checked" : ""}>
      <span><b>${esc(label)}</b>${help ? `<small>${esc(help)}</small>` : ""}</span></label>`;
  const check = (k, label, help = "", disabled = false) => `<label class="su-choice"><input type="checkbox" data-k="${k}" ${A[k] ? "checked" : ""} ${disabled ? "disabled" : ""}>
      <span><b>${esc(label)}</b>${help ? `<small>${esc(help)}</small>` : ""}</span></label>`;

  function you() {
    const named = A.address && !["sir", "ma'am"].includes(A.address);
    return `<p class="su-lead">A few questions to get started. You can change any answer later in SETTINGS.</p>
      ${field("Assistant's name", text("name", "Jarvis"), `The wake word stays "${J.wake || "Hey Jarvis"}" unless you add a custom wake-word model (see docs/wake-word.md).`)}
      <div class="su-field"><span>How should it address you?</span>
        <div class="su-row">
          <label class="su-pill"><input type="radio" name="addr" value="" ${!A.address ? "checked" : ""}> No title</label>
          <label class="su-pill"><input type="radio" name="addr" value="sir" ${A.address === "sir" ? "checked" : ""}> Sir</label>
          <label class="su-pill"><input type="radio" name="addr" value="ma'am" ${A.address === "ma'am" ? "checked" : ""}> Ma'am</label>
          <label class="su-pill"><input type="radio" name="addr" value="name" ${named ? "checked" : ""}> By name</label>
          <input class="cfg-in su-name" id="su-name" value="${esc(named ? A.address : "")}" placeholder="your first name" ${named ? "" : "hidden"}>
        </div></div>
      ${field("Your town, for weather and travel times", text("location", "e.g. Springfield, Illinois"), "Leave it empty and it will ask when it needs to.")}
      <div class="su-field"><span>Units</span><div class="su-row">${radio("units", "imperial", "Imperial (°F, miles)")}${radio("units", "metric", "Metric (°C, km)")}</div></div>`;
  }

  function ai() {
    const s = info.servers || {};
    const found = Object.entries(s).filter(([, v]) => v).map(([k]) => k === "lmstudio" ? "LM Studio" : "Ollama");
    return `<p class="su-lead">The AI that understands you. It runs on your own hardware: this PC or another computer you own.
        ${found.length ? `Found running here: <b>${esc(found.join(" and "))}</b>.` : "No AI server is running on this PC right now."}</p>
      ${radio("ai", "local", "On this PC", "LM Studio or Ollama, running here.")}
      ${radio("ai", "network", "Another computer on my network", "A model server elsewhere on your home or office network.")}
      ${radio("ai", "ssh", "Another computer, over SSH", "For a server that only listens on its own localhost.")}
      ${radio("ai", "claude", "Claude, with my Claude subscription", info.claude_cli ? "Claude Code is installed. Sign in once with: claude" : "Needs Claude Code installed and signed in (Pro or Max plan).")}
      ${radio("ai", "chatgpt", "ChatGPT, with my ChatGPT plan", info.codex_cli ? "OpenAI's Codex CLI is installed. Sign in once with: codex login" : "Needs OpenAI's Codex CLI (npm install -g @openai/codex), signed in with: codex login (Plus, Pro or Business plan).")}
      <div class="su-sub" id="su-ai-detail">${aiDetail()}</div>`;
  }
  function aiDetail() {
    if (A.ai === "claude") return `<p class="su-note">${esc(A.name || "Jarvis")} will ask Claude first. Add a local server later in SETTINGS for speed and for when you're offline.</p>`;
    if (A.ai === "chatgpt") return `<p class="su-note">${esc(A.name || "Jarvis")} will ask ChatGPT first (through Codex, on your plan's usage; never an API key). Add a local server later in SETTINGS for speed and for when you're offline.</p>`;
    let where = "";
    if (A.ai === "local") where = `<div class="su-row">${radio("server", "lmstudio", "LM Studio")}${radio("server", "ollama", "Ollama")}${radio("server", "other", "Other")}</div>`
      + (A.server === "other" ? field("Address", text("url", "http://localhost:1234/v1"),
        "Ollama is http://localhost:11434/v1, LM Studio http://localhost:1234/v1; another program: its OpenAI-compatible address.") : "");
    if (A.ai === "network") where = field("Address", text("url", "http://192.168.1.20:11434/v1"), "Ollama is …:11434/v1, LM Studio …:1234/v1.");
    if (A.ai === "ssh") where = field("SSH host", text("ssh_host", "a name from your ~/.ssh/config"),
        "A Host entry in C:\\Users\\<you>\\.ssh\\config. Test it first: ssh <host> hostname should answer without a password.")
      + `<div class="su-row">${field("Port on that computer", text("remote_port"), "Ollama 11434, LM Studio 1234.")}${field("Port here", text("local_port"), "Any free port, e.g. 11435.")}</div>`;
    if (A.ai === "network" || A.ai === "ssh") where += vpnBlock();
    const canTest = A.ai !== "ssh";
    const opts = models.map((m) => `<option ${m === A.model ? "selected" : ""}>${esc(m)}</option>`).join("");
    return where + (canTest ? `<div class="su-row"><button class="btn" id="su-find">FIND MODELS</button>
        ${models.length ? `<select class="cfg-in" data-k="model">${opts}</select><button class="btn" id="su-test">TEST</button>` : ""}</div>
        <div class="su-note" id="su-ai-result">${tested ? esc(tested) : ""}</div>
        ${models.length && A.model ? `<div id="su-model-info">${J.modelInfoHtml(details[A.url + "|" + A.model])}</div>` : ""}`
      : field("Model name", text("model", "e.g. qwen3:8b"), "Exactly as that computer lists it: Ollama as `ollama list` shows (e.g. qwen3:8b), LM Studio its model identifier. Give it a 16k context there. It's checked after the restart, once the SSH link is up."));
  }
  // [llm.vpn]: that computer is reached over a VPN; checked every 30 s, restarted when it drops
  function vpnBlock() {
    return `<div class="su-group">${check("vpn", "It's reached over a VPN", `WireGuard, Tailscale… ${A.name || "Jarvis"} checks the way to it every 30 s and can restart the VPN when it drops.`)}
      ${A.vpn ? field("VPN check host", text("vpn_host", "e.g. jump.vpn.example"),
          "A computer only reachable over the VPN: \"host\" or \"host:port\" (port 22 if none). Its VPN name or address.")
        + field("Restart command (optional)", text("vpn_restart", 'schtasks /run /tn "\\Jarvis Restart VPN"'),
          "Restarting a VPN needs admin rights. On Windows, make the scheduled task in the README (\"When the VPN drops\") once, then give the command that starts it. Left empty, it only tells you the VPN is down.")
        : ""}</div>`;
  }
  function checkAi() {
    if (A.ai === "claude" || A.ai === "chatgpt") return "";
    if (A.ai === "ssh" && !A.ssh_host.trim()) return "Give the SSH host.";
    if (!A.model) return A.ai === "ssh" ? "Give the model name." : "Click FIND MODELS and pick one.";
    if (A.vpn && (A.ai === "network" || A.ai === "ssh") && !A.vpn_host.trim()) return "Give the VPN check host.";
    return "";
  }

  function voice() {
    const sel = (k, list) => `<select class="cfg-in" data-k="${k}"><option value="">Windows default</option>${list.map((n) =>
      `<option ${n === A[k] ? "selected" : ""}>${esc(n)}</option>`).join("")}</select>`;
    return `<p class="su-lead">Which microphone and speaker to use. The Windows default is fine for most people.</p>
      ${field("Microphone", sel("input_device", info.inputs || []))}
      ${field("Speaker", sel("output_device", info.outputs || []))}`;
  }

  function privacy() {
    return `<p class="su-lead">Private things stay off unless you turn them on.</p>
      <div class="su-group"><b>Text messages</b>
        <p class="su-note">${info.phone_link ? `Microsoft Phone Link is set up on this PC, so ${esc(A.name || "Jarvis")} could read your phone's texts (it can't send any).`
          : "Phone Link isn't set up on this PC. You can turn this on later in SETTINGS once it is."}</p>
        ${check("texts_show", "Show my texts", "On the HUD, and when you ask \"any new texts?\".")}
        ${check("texts_announce", "Say new texts out loud", "Anyone nearby will hear them. Speak off, quiet hours and focus mode still apply.", !A.texts_show)}
        ${A.texts_show ? field("How far back to show", `<select class="cfg-in" data-k="texts_span">${
          (SPANS.some(([v]) => v === A.texts_span) ? SPANS : [[A.texts_span, A.texts_span], ...SPANS]).map(([v, l]) =>
            `<option value="${esc(v)}" ${v === A.texts_span ? "selected" : ""}>${esc(l)}</option>`).join("")}</select>`,
          "The HUD's TEXT MESSAGES panel and \"any new texts?\". Texts are kept 30 days at most.") : ""}
      </div>`;
  }

  function done() {
    if (saved) return `<p class="su-lead">Saved.</p>
      <p class="su-note">Restart ${esc(A.name)} to start using these settings.${saved.can_restart ? "" : " (Close it and start it again.)"}</p>`;
    const aiText = { local: "this PC", network: "a computer on your network", ssh: `SSH to ${A.ssh_host}`, claude: "Claude (your subscription)", chatgpt: "ChatGPT (your plan, via Codex)" }[A.ai];
    return `<p class="su-lead">Ready to save:</p><ul class="su-sum">
      <li><b>${esc(A.name)}</b>${A.address ? `, calling you <b>${esc(A.address)}</b>` : ""}${A.location ? `, in ${esc(A.location)}` : ""} (${esc(A.units)})</li>
      <li>AI: ${esc(aiText)}${A.model && A.ai !== "claude" && A.ai !== "chatgpt" ? `, model <b>${esc(A.model)}</b>` : ""}</li>
      ${A.vpn && (A.ai === "network" || A.ai === "ssh") ? `<li>VPN: checked through <b>${esc(A.vpn_host)}</b>; ${A.vpn_restart ? "restarted when it drops" : "reported when it drops (no restart command)"}</li>` : ""}
      <li>Microphone: ${esc(A.input_device || "Windows default")}; speaker: ${esc(A.output_device || "Windows default")}</li>
      <li>Texts: ${A.texts_show ? (A.texts_announce ? "shown and read out" : "shown, not read out") +
        `, the last ${esc((SPANS.find(([v]) => v === A.texts_span) || [0, A.texts_span])[1])}` : "off"}</li></ul>`;
  }

  // ---------------------------------------------------------------- flow
  function render() {
    const s = STEPS[step];
    stepLbl.textContent = `${step + 1} / ${STEPS.length} · ${s.title}`;
    box.innerHTML = s.render();
    back.disabled = step === 0 || !!saved;
    next.textContent = saved ? (saved.can_restart ? "RESTART NOW" : "CLOSE") : step === STEPS.length - 1 ? "SAVE" : "NEXT";
    msg.textContent = "";
    wire();
  }

  function wire() {
    box.querySelectorAll("[data-k]").forEach((el) => {
      const k = el.dataset.k, ev = el.tagName === "SELECT" || el.type === "radio" || el.type === "checkbox" ? "change" : "input";
      el.addEventListener(ev, () => {
        A[k] = el.type === "checkbox" ? el.checked : el.value;
        if (k === "server") { A.url = { lmstudio: "http://localhost:1234/v1", ollama: "http://localhost:11434/v1" }[A.server] || A.url; models = []; A.model = ""; tested = null; }
        if (k === "url") { models = []; A.model = ""; tested = null; }
        if (k === "ai") {
          models = []; A.model = ""; tested = null;
          if (A.ai === "local") A.url = { lmstudio: "http://localhost:1234/v1", ollama: "http://localhost:11434/v1" }[A.server] || A.url;
          if (A.ai === "network") A.url = "";
        }
        if (k === "texts_show" && !A.texts_show) A.texts_announce = false;
        if (["ai", "server", "texts_show", "vpn"].includes(k) || (k === "model" && tested)) { if (k === "model") tested = null; render(); }
      });
    });
    box.querySelectorAll('input[name="addr"]').forEach((r) => r.addEventListener("change", () => {
      const nm = $("su-name");
      nm.hidden = r.value !== "name";
      A.address = r.value === "name" ? nm.value.trim() : r.value;
      if (r.value === "name") nm.focus();
    }));
    const nm = $("su-name");
    if (nm) nm.addEventListener("input", () => { A.address = nm.value.trim(); });
    const find = $("su-find");
    if (find) find.onclick = async () => {
      $("su-ai-result").textContent = "Looking…";
      const r = await post("/api/setup/probe", { url: A.url });
      if (r.error) { $("su-ai-result").textContent = r.error; return; }
      models = r.models || [];
      A.model = models.includes(A.model) ? A.model : models[0] || "";
      tested = models.length ? `${models.length} model${models.length === 1 ? "" : "s"} found. Pick one, then TEST.` : "The server answered but has no models loaded.";
      render();
    };
    const test = $("su-test");
    if (test) test.onclick = async () => {
      $("su-ai-result").textContent = `Asking ${A.model}… (the first answer can take a while while it loads)`;
      const r = await post("/api/setup/probe", { url: A.url, model: A.model }, 90);   // loading a model can take a while
      tested = r.ok ? `It answered in ${r.seconds} s ("${r.reply}"). Good to go.` : (r.error || "No answer.");
      if (r.ok && r.model && r.model !== A.model) {     // Ollama: switched to a copy with a bigger context
        models = [...new Set([...models, r.model])];
        A.model = r.model;
        tested = `${r.adjusted} ${tested}`;
        render();
        return;
      }
      $("su-ai-result").textContent = tested;
      delete details[A.url + "|" + A.model];          // it's loaded now: ask again
      showInfo();
    };
    const pick = box.querySelector('select[data-k="model"]');
    if (pick) pick.addEventListener("change", showInfo);
    showInfo();
  }

  // the picked model's details (size, context, tools…), asked once per model; read-only
  const details = {};
  async function showInfo() {
    const el = $("su-model-info");
    if (!el || !A.model) return;
    const key = A.url + "|" + A.model;
    if (!details[key]) {
      el.innerHTML = `<div class="su-note">Reading ${esc(A.model)}'s details…</div>`;
      details[key] = await post("/api/setup/model-info", { url: A.url, model: A.model });
    }
    if ($("su-model-info") && A.url + "|" + A.model === key) $("su-model-info").innerHTML = J.modelInfoHtml(details[key]);
  }

  // Never leaves the window waiting forever: a timeout, a dropped connection or a non-JSON reply
  // comes back as {error} so the step shows what went wrong.
  async function post(path, body, seconds = 30) {
    const ctl = new AbortController(), timer = setTimeout(() => ctl.abort(), seconds * 1000);
    try {
      const r = await fetch(path, { method: "POST", signal: ctl.signal, body: JSON.stringify(body),
        headers: { "X-Jarvis-Token": J.token, "Content-Type": "application/json" } });
      const text = await r.text();
      try { return JSON.parse(text); } catch { return { error: `${J.name || "Jarvis"} answered ${r.status}: ${text.slice(0, 120) || "(empty)"}` }; }
    } catch (e) {
      return { error: e.name === "AbortError" ? `No answer after ${seconds} s. See the ${J.name || "Jarvis"} window or jarvis.log.`
        : `Couldn't reach ${J.name || "Jarvis"} (${e.message}). Is it still running?` };
    } finally { clearTimeout(timer); }
  }

  next.onclick = async () => {
    if (saved) {
      if (saved.can_restart) { await post("/api/restart", {}); msg.textContent = "Restarting… this page reloads by itself."; next.disabled = true; }
      else close();
      return;
    }
    const problem = STEPS[step].check ? STEPS[step].check() : "";
    if (problem) { msg.textContent = problem; return; }
    if (step < STEPS.length - 1) { step++; render(); return; }
    next.disabled = true; msg.textContent = "Saving…";
    const res = await post("/api/setup", A);
    next.disabled = false;
    if (!res.ok) { msg.textContent = res.error || "Couldn't save."; return; }
    saved = res; render();
  };
  back.onclick = () => { if (step > 0) { step--; render(); } };
  $("setup-close").onclick = close;
  function close() { veil.hidden = true; }

  async function open() {
    try { info = await J.api("/api/setup"); } catch (e) { return; }
    step = 0; saved = null; tested = null; models = [];
    if (info.servers?.ollama && !info.servers?.lmstudio) { A.server = "ollama"; A.url = "http://localhost:11434/v1"; }
    if (info.texts_span) A.texts_span = info.texts_span;
    if (info.vpn?.check_host) { A.vpn = true; A.vpn_host = info.vpn.check_host; A.vpn_restart = info.vpn.restart_command || ""; }
    veil.hidden = false; render();
  }
  J.openSetup = open;
  const btn = $("cfg-setup");
  if (btn) btn.onclick = open;
  // first run: no config.toml yet
  J.api("/api/setup").then((s) => { if (!s.configured) open(); }).catch(() => {});
})();
