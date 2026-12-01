// What a model server says about a model (llm_info.describe), as a small panel. Used by SETUP and SETTINGS.
(() => {
  const J = window.JARVIS;
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const k = (n) => (n ? (n >= 1024 ? `${Math.round(n / 1024)}k` : String(n)) : "");
  const yes = (v) => (v === true ? "yes" : v === false ? "no" : "");

  J.modelInfoHtml = (d, title = "") => {
    if (!d) return "";
    const rows = [];
    const row = (label, value, cls = "") => { if (value !== "" && value != null) rows.push(`<div class="mi-row ${cls}"><span>${esc(label)}</span><b>${esc(value)}</b></div>`); };
    if (d.error) return `<div class="mi"><div class="mi-title">${esc(title || d.model)}</div><div class="mi-warn">${esc(d.error)}</div></div>`;
    row("Server", d.server);
    row("Model", d.model + (d.found === false ? " (not on this server)" : ""), d.found === false ? "bad" : "");
    row("Size", [d.parameters, d.quantization, d.disk_gb ? `${d.disk_gb} GB on disk` : ""].filter(Boolean).join(" · "));
    row("Family", d.family);
    row("Tools", yes(d.tools), d.tools === false ? "bad" : "");
    row("Thinking", yes(d.thinking));
    row("Context it was trained for", k(d.trained_context));
    row("Context set on the model", d.set_context ? k(d.set_context) : (d.server || "").startsWith("Ollama") ? "server default" : "");
    const L = d.loaded;
    row("Loaded now", L ? [L.context ? `${k(L.context)} context` : "", L.memory_gb ? `${L.memory_gb} GB` : "",
      L.on_gpu_pct != null ? `${L.on_gpu_pct}% on GPU` : ""].filter(Boolean).join(" · ") || "yes" : d.found ? "no" : "",
      L && L.context && L.context < 8192 ? "bad" : "");
    const advice = (d.advice || []).map((a) => `<div class="mi-warn">${esc(a)}</div>`).join("");
    return `<div class="mi">${title ? `<div class="mi-title">${esc(title)}</div>` : ""}${rows.join("")}${advice}</div>`;
  };
})();
