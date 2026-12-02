// HOME history panel: a device's (or the network's) recorded history - line charts, an on/off timeline, time on
// per day, recent sessions and events. Opened from a card's 📈 button or the network row.
(() => {
  const J = window.JARVIS;
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  // categorical order, validated (CVD + contrast) against the HUD's dark surface; never cycled past six
  const PAL = ["#1a9fbd", "#d95926", "#9085e9", "#c98500", "#d55181", "#0ca30c"];
  const OUTSIDE = "#6f8ea5";
  const ACTIVE_FILL = { on: "#1a9fbd", heating: "#d95926", cooling: "#3987e5", fan: "#9085e9", watering: "#1a9fbd",
    charging: "#0ca30c", home: "#0ca30c", up: "rgba(26,159,189,.35)", "plugged in": "rgba(26,159,189,.35)",
    alert: "#c98500", offline: "#ff5468", down: "#ff5468", away: "rgba(111,142,165,.25)" };
  const RANGES = [["24h", "24 H"], ["7d", "7 D"], ["30d", "30 D"], ["1y", "1 Y"]];

  const el = document.createElement("div");
  el.className = "hh-overlay hidden";
  el.innerHTML = `<div class="panel hh-panel" role="dialog" aria-modal="true" aria-labelledby="hh-title">
      <div class="hh-head"><h2 id="hh-title">HISTORY</h2><div class="hh-ranges"></div>
        <button class="btn hh-close" title="Close (Esc)">✕</button></div>
      <div class="hh-body"></div></div><div class="hh-tip hidden"></div>`;
  document.body.appendChild(el);
  const body = el.querySelector(".hh-body"), title = el.querySelector("#hh-title"), tip = el.querySelector(".hh-tip");
  const ranges = el.querySelector(".hh-ranges");
  let cur = { name: "", range: "24h", label: "" }, data = null;

  const fmtT = (t, span) => {
    const d = new Date(t * 1000);
    if (span <= 2 * 86400) return d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
    if (span <= 40 * 86400) return d.toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" });
    return d.toLocaleDateString([], { month: "short", day: "numeric", year: "2-digit" });
  };
  const when = (t) => new Date(t * 1000).toLocaleString([], { weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
  const dur = (s) => { const m = Math.round(s / 60); return m < 60 ? `${m} min` : `${Math.floor(m / 60)} h ${m % 60 ? (m % 60) + " min" : ""}`.trim(); };
  const num = (v, unit) => (v == null ? "—" : `${Math.abs(v) >= 100 || unit === "%" || unit === "" ? Math.round(v) : Math.round(v * 10) / 10}${unit === "°" ? "°" : unit ? " " + unit : ""}`.replace(" %", "%"));

  function showTip(html, x, y) {
    tip.innerHTML = html;
    tip.classList.remove("hidden");
    const r = tip.getBoundingClientRect();
    tip.style.left = `${Math.min(window.innerWidth - r.width - 8, x + 14)}px`;
    tip.style.top = `${Math.max(8, y - r.height - 10)}px`;
  }
  const hideTip = () => tip.classList.add("hidden");

  // ---------------------------------------------------------------- line chart (one unit per chart, one y-axis)
  function lineChart(c, x0, x1) {
    const W = Math.max(320, body.clientWidth - 24), H = 170, L = 46, R = 10, T = 8, B = 22;
    const all = c.series.flatMap((s) => s.points.map((p) => [p[2], p[3]])).flat();
    let lo = Math.min(...all), hi = Math.max(...all);
    const minSpan = c.unit === "°" ? 4 : c.unit === "%" ? 10 : 2;          // a steady reading stays a flat line, not noise
    if (hi - lo < minSpan) { const m = (hi + lo) / 2; lo = m - minSpan / 2; hi = m + minSpan / 2; }
    if (lo < 0 && Math.min(...all) >= 0) { hi -= lo; lo = 0; }
    if (c.unit === "%" && hi > 100 && Math.max(...all) <= 100) { lo -= hi - 100; hi = 100; }
    // round steps: 1, 2, 2.5, 5 x 10^n, about four of them
    const raw = (hi - lo) / 4, mag = Math.pow(10, Math.floor(Math.log10(raw)));
    const step = (c.unit === "°" || c.unit === "kWh" ? [1, 2, 2.5, 5, 10] : [1, 2, 5, 10]).map((f) => f * mag)
      .find((s) => s >= raw && (s >= 1 || c.unit === "kWh"));
    lo = Math.floor(lo / step) * step; hi = Math.ceil(hi / step) * step;
    const X = (t) => L + ((t - x0) / (x1 - x0)) * (W - L - R), Y = (v) => T + (1 - (v - lo) / (hi - lo)) * (H - T - B);
    const ticksY = [];
    for (let v = lo; v <= hi + step / 2; v += step) ticksY.push(Math.round(v * 1000) / 1000);
    const ticksX = Array.from({ length: 5 }, (_, i) => x0 + ((x1 - x0) * i) / 4);
    const grid = ticksY.map((v) => `<line class="hh-grid" x1="${L}" x2="${W - R}" y1="${Y(v)}" y2="${Y(v)}"/>
        <text class="hh-ax" x="${L - 6}" y="${Y(v) + 4}" text-anchor="end">${num(v, c.unit === "°" ? "°" : "")}</text>`).join("")
      + ticksX.map((t, i) => `<text class="hh-ax" x="${X(t)}" y="${H - 6}" text-anchor="${i === 0 ? "start" : i === 4 ? "end" : "middle"}">${esc(fmtT(t, x1 - x0))}</text>`).join("");
    let ci = 0;
    const lines = c.series.map((s) => {
      const color = s.outside ? OUTSIDE : PAL[ci++ % PAL.length];
      s.color = color;
      // break the line where readings stop for a while (Jarvis was off)
      const gap = Math.max(900, ((x1 - x0) / 400) * 6, (s.points.length > 1 ? (s.points[s.points.length - 1][0] - s.points[0][0]) / s.points.length : 0) * 4);
      let d = "", prev = null;
      for (const p of s.points) { d += `${prev == null || p[0] - prev > gap ? "M" : "L"}${X(p[0]).toFixed(1)},${Y(p[1]).toFixed(1)}`; prev = p[0]; }
      const band = c.series.length === 1 && s.points.some((p) => p[3] - p[2] > 0.01)
        ? `<path class="hh-band" fill="${color}" d="M${s.points.map((p) => `${X(p[0]).toFixed(1)},${Y(p[3]).toFixed(1)}`).join("L")}L${s.points.slice().reverse().map((p) => `${X(p[0]).toFixed(1)},${Y(p[2]).toFixed(1)}`).join("L")}Z"/>` : "";
      return `${band}<path class="hh-line${s.outside ? " dashed" : ""}" stroke="${color}" d="${d}"/>`;
    }).join("");
    const s0 = c.series[0];
    const stat = `NOW ${num(s0.points[s0.points.length - 1][1], c.unit)} · LOW ${num(Math.min(...s0.points.map((p) => p[2])), c.unit)} · HIGH ${num(Math.max(...s0.points.map((p) => p[3])), c.unit)}`;
    const legend = c.series.length > 1
      ? `<div class="hh-legend">${c.series.map((s) => `<span><i class="${s.outside ? "dash" : ""}" style="background:${s.color}"></i>${esc(s.label)}</span>`).join("")}</div>` : "";
    const id = `c${Math.random().toString(36).slice(2, 8)}`;
    setTimeout(() => hover(id, c, X, Y, x0, x1, L, W - R), 0);
    return `<div class="hh-chart"><div class="hh-ctitle">${esc(c.series.length === 1 ? `${c.title}${c.series[0].label !== c.title ? " — " + c.series[0].label : ""}` : c.title)}<span>${c.series.length === 1 ? stat : ""}</span></div>${legend}
      <svg id="${id}" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(c.title)} over time">${grid}${lines}
        <line class="hh-cross hidden" y1="${T}" y2="${H - B}"/><g class="hh-dots"></g>
        <rect class="hh-hit" x="${L}" y="${T}" width="${W - L - R}" height="${H - T - B}"/></svg></div>`;
  }

  function hover(id, c, X, Y, x0, x1, L, Rx) {
    const svg = document.getElementById(id);
    if (!svg) return;
    const hit = svg.querySelector(".hh-hit"), cross = svg.querySelector(".hh-cross"), dots = svg.querySelector(".hh-dots");
    hit.addEventListener("mousemove", (e) => {
      const r = svg.getBoundingClientRect();
      const t = x0 + ((e.clientX - r.left - L) / (Rx - L)) * (x1 - x0);
      const rows = [];
      let dd = "";
      for (const s of c.series) {
        let best = null;
        for (const p of s.points) if (best == null || Math.abs(p[0] - t) < Math.abs(best[0] - t)) best = p;
        if (!best || Math.abs(best[0] - t) > (x1 - x0) / 20) continue;
        dd += `<circle cx="${X(best[0])}" cy="${Y(best[1])}" r="4" fill="${s.color}" stroke="#050d17" stroke-width="2"/>`;
        const range = best[3] - best[2] > 0.01 ? ` <em>(${num(best[2], c.unit)} – ${num(best[3], c.unit)})</em>` : "";
        rows.push(`<div><i style="background:${s.color}"></i>${esc(s.label)} <b>${num(best[1], c.unit)}</b>${range}</div>`);
      }
      cross.setAttribute("x1", X(t)); cross.setAttribute("x2", X(t)); cross.classList.remove("hidden");
      dots.innerHTML = dd;
      if (rows.length) showTip(`<div class="hh-tt">${esc(when(t))}</div>${rows.join("")}`, e.clientX, e.clientY); else hideTip();
    });
    hit.addEventListener("mouseleave", () => { cross.classList.add("hidden"); dots.innerHTML = ""; hideTip(); });
  }

  // ---------------------------------------------------------------- state timeline (one row per subject)
  function timeline(tls, x0, x1) {
    const W = Math.max(320, body.clientWidth - 24), L = 120, R = 10, rowH = 18, gap = 6;
    const H = tls.length * (rowH + gap) + 20;
    const X = (t) => L + ((t - x0) / (x1 - x0)) * (W - L - R);
    const rows = tls.map((tl, i) => {
      const y = i * (rowH + gap);
      const bars = tl.spans.filter((s) => ACTIVE_FILL[s.state]).map((s) => {
        const x = X(s.start), w = Math.max(1.5, X(s.end) - x);
        return `<rect class="hh-span" x="${x.toFixed(1)}" y="${y}" width="${w.toFixed(1)}" height="${rowH}" rx="2" fill="${ACTIVE_FILL[s.state]}"
          data-tip="${esc(`<div class="hh-tt">${tl.subject}</div><div><b>${s.state.toUpperCase()}</b> ${when(s.start)} → ${new Date(s.end * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })} (${dur(s.end - s.start)})</div>${s.detail ? `<div><em>${esc(s.detail)}</em></div>` : ""}`)}"/>`;
      }).join("");
      const known = tl.spans.map((s) => `<rect class="hh-known" x="${X(s.start).toFixed(1)}" y="${y + rowH - 2}" width="${Math.max(1, X(s.end) - X(s.start)).toFixed(1)}" height="2"/>`).join("");
      return `<text class="hh-ax hh-rowlbl" x="${L - 8}" y="${y + 13}" text-anchor="end">${esc(tl.subject.length > 16 ? tl.subject.slice(0, 15) + "…" : tl.subject)}</text>
        <rect class="hh-track" x="${L}" y="${y}" width="${W - L - R}" height="${rowH}" rx="2"/>${known}${bars}`;
    }).join("");
    const ticks = Array.from({ length: 5 }, (_, i) => x0 + ((x1 - x0) * i) / 4).map((t, i) =>
      `<text class="hh-ax" x="${X(t)}" y="${H - 4}" text-anchor="${i === 0 ? "start" : i === 4 ? "end" : "middle"}">${esc(fmtT(t, x1 - x0))}</text>`).join("");
    const states = [...new Set(tls.flatMap((t) => t.spans.map((s) => s.state)))].filter((s) => ACTIVE_FILL[s]);
    return `<div class="hh-chart"><div class="hh-ctitle">ACTIVITY</div>
      <div class="hh-legend">${states.map((s) => `<span><i style="background:${ACTIVE_FILL[s]}"></i>${esc(s.toUpperCase())}</span>`).join("")}<span><i class="known"></i>RECORDED</span></div>
      <svg class="hh-tl" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" role="img" aria-label="On and off over time">${rows}${ticks}</svg></div>`;
  }

  // ---------------------------------------------------------------- time on per day (single subject)
  function daily(days) {
    if (days.length < 2) return "";
    const W = Math.max(320, body.clientWidth - 24), H = 130, L = 46, R = 10, T = 8, B = 22;
    const tot = days.map((d) => Object.values(d.on).reduce((a, b) => a + b, 0) / 3600);
    const hi = Math.max(1, ...tot) * 1.1;
    const bw = (W - L - R) / days.length;
    const bars = days.map((d, i) => {
      const h = (tot[i] / hi) * (H - T - B), x = L + i * bw + 1, w = Math.max(2, bw - 2);
      return `<path class="hh-bar" d="M${x},${H - B}V${H - B - h + Math.min(4, h)}q0,-${Math.min(4, h)} ${Math.min(4, w / 2)},-${Math.min(4, h)}H${x + w - Math.min(4, w / 2)}q${Math.min(4, w / 2)},0 ${Math.min(4, w / 2)},${Math.min(4, h)}V${H - B}Z"
        fill="${PAL[0]}" data-tip="${esc(`<div class="hh-tt">${new Date(d.day + "T12:00").toLocaleDateString([], { weekday: "long", month: "short", day: "numeric" })}</div><div><b>${dur(tot[i] * 3600)}</b> on</div>`)}"/>
        <rect class="hh-bhit" x="${L + i * bw}" y="${T}" width="${bw}" height="${H - T - B}" data-tip="${esc(`<div class="hh-tt">${new Date(d.day + "T12:00").toLocaleDateString([], { weekday: "long", month: "short", day: "numeric" })}</div><div><b>${dur(tot[i] * 3600)}</b> on</div>`)}"/>`;
    }).join("");
    const ticks = [0, 0.5, 1].map((f) => `<line class="hh-grid" x1="${L}" x2="${W - R}" y1="${T + (1 - f) * (H - T - B)}" y2="${T + (1 - f) * (H - T - B)}"/>
      <text class="hh-ax" x="${L - 6}" y="${T + (1 - f) * (H - T - B) + 4}" text-anchor="end">${Math.round(hi * f * 10) / 10} h</text>`).join("");
    const step = Math.ceil(days.length / 8);
    const xl = days.map((d, i) => (i % step ? "" : `<text class="hh-ax" x="${L + i * bw + bw / 2}" y="${H - 6}" text-anchor="middle">${esc(new Date(d.day + "T12:00").toLocaleDateString([], { month: "short", day: "numeric" }))}</text>`)).join("");
    return `<div class="hh-chart"><div class="hh-ctitle">TIME ON PER DAY<span>TOTAL ${dur(tot.reduce((a, b) => a + b, 0) * 3600)}</span></div>
      <svg width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" role="img" aria-label="Hours on per day">${ticks}${bars}${xl}</svg></div>`;
  }

  function lists(d) {
    const ses = d.sessions.slice(0, 15).map((s) => `<tr><td>${esc(when(s.start))}</td><td>${dur(s.end - s.start)}</td>
      <td>${esc(d.timelines.length > 1 ? s.subject + " · " : "")}${esc(s.state)}${s.detail ? ` <em>${esc(s.detail)}</em>` : ""}</td></tr>`).join("");
    const ev = d.events.slice(0, 25).map((e) => {
      const what = e.kind === "watered" ? `watered ${esc(e.detail)} · ${Math.round((e.dur || 0) / 60)} min${e.value ? ` · ${Math.round(e.value)} gal` : ""}`
        : e.kind === "motion" ? "motion" : e.kind === "playing" ? `played <em>${esc(e.detail)}</em>` : `${esc(e.kind)}${e.detail ? ` <em>${esc(e.detail)}</em>` : ""}`;
      return `<tr><td>${esc(when(e.t))}</td><td>${what}</td></tr>`;
    }).join("");
    return (ses ? `<div class="hh-chart"><div class="hh-ctitle">SESSIONS<span>${d.sessions.length}</span></div><table class="hh-table hh-ses">${ses}</table></div>` : "")
      + (ev ? `<div class="hh-chart"><div class="hh-ctitle">EVENTS<span>${d.events.length}${d.events.length >= 60 ? "+" : ""}</span></div><table class="hh-table">${ev}</table></div>` : "");
  }

  function render() {
    const d = data;
    cur.range = d.range || cur.range;
    title.textContent = `${(cur.label || d.title || "").toUpperCase()} · HISTORY`;
    ranges.innerHTML = RANGES.map(([k, l]) => `<button class="btn hh-r${k === cur.range ? " on" : ""}" data-r="${k}">${l}</button>`).join("");
    const x0 = d.start, x1 = d.end;
    const parts = [];
    if (d.timelines.length) parts.push(timeline(d.timelines, x0, x1));
    if (d.timelines.length === 1 && cur.range !== "24h") parts.push(daily(d.daily));
    for (const c of d.charts) parts.push(lineChart(c, x0, x1));
    parts.push(lists(d));
    body.innerHTML = parts.join("") || `<div class="home-wait">${d.empty ? `No history yet: ${J.name || "Jarvis"} starts recording when the HUD runs.` : "Nothing recorded in this period yet."}</div>`;
  }

  async function load() {
    body.innerHTML = `<div class="home-wait">LOADING…</div>`;
    try {
      data = await J.api(`/api/home/history?name=${encodeURIComponent(cur.name)}&range=${cur.range}`);
      render();
    } catch (e) { body.innerHTML = `<div class="home-wait">Couldn't load the history.</div>`; }
  }

  J.homeHistory = (name, label) => {
    cur = { name, range: cur.range || "24h", label: label || name };
    el.classList.remove("hidden");
    load();
  };
  const close = () => { el.classList.add("hidden"); hideTip(); };
  el.addEventListener("click", (e) => {
    if (e.target === el || e.target.closest(".hh-close")) return close();
    const r = e.target.closest(".hh-r");
    if (r) { cur.range = r.dataset.r; load(); }
  });
  body.addEventListener("mousemove", (e) => {
    const t = e.target.closest("[data-tip]");
    if (t) showTip(t.dataset.tip, e.clientX, e.clientY);
    else if (!e.target.closest(".hh-hit")) hideTip();
  });
  body.addEventListener("mouseleave", hideTip);
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !el.classList.contains("hidden")) close(); });
  window.addEventListener("resize", () => { if (data && !el.classList.contains("hidden")) render(); });
})();
