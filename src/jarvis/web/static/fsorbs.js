/* Jarvis HUD — filesystem as a 3D constellation of orbs.
   The focused folder is a small Jarvis energy orb at the centre; its contents
   float around it as glowing spheres (size = disk usage) joined by light beams,
   1-8 levels deep (setLevels; largest items first, fewer per folder further out). Drag to rotate, wheel to zoom,
   click a folder to fly into it. Plain canvas 2D with a simple 3D projection. */
(() => {
  "use strict";
  const GOLDEN = Math.PI * (3 - Math.sqrt(5));
  // distance from the centre per relative depth: 1, 1.82, 2.49, 3.04 ... (each ring a bit closer than the last)
  const SHELL = (d) => { let r = 0; for (let i = 0; i < d; i++) r += Math.pow(0.82, i); return r; };
  const MAX_LEVELS = 8, MAX_NODES = 900;
  const KIDS = [14, 7, 5, 4, 3, 3, 2, 2];       // children shown per level (largest first)
  const lerp = (a, b, t) => a + (b - a) * t;
  const ease = (t) => 1 - Math.pow(1 - t, 3);
  const norm = (v) => { const n = Math.hypot(v[0], v[1], v[2]) || 1; return [v[0] / n, v[1] / n, v[2] / n]; };
  const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];

  class FsOrbGraph {
    /**
     * @param {HTMLElement} container
     * @param {{colorFor:(n)=>string, onHover?:(n,e)=>void, onLeave?:()=>void,
     *          onFocus?:(n)=>void, onOpenCollapsed?:(n)=>void, reduced?:boolean}} opts
     */
    constructor(container, opts) {
      this.box = container;
      this.opts = opts;
      this.cv = document.createElement("canvas");
      this.cv.className = "fs-orbs";
      this.cv.style.cssText = "display:block;width:100%;height:100%;touch-action:none;cursor:grab";
      this.cv.setAttribute("aria-label", "3D map of folders and files");
      container.appendChild(this.cv);
      this.ctx = this.cv.getContext("2d");
      this.core = window.JarvisOrb ? new window.JarvisOrb(26) : null;
      this.yaw = 0.6; this.pitch = -0.32; this.zoom = 1; this.auto = true;
      this.nodes = []; this.hover = null; this.t0 = 0; this.alive = true;
      this.levels = Math.max(1, Math.min(MAX_LEVELS, opts.levels || 2));
      this._bind();
      this._resize();
      new ResizeObserver(() => this._resize()).observe(container);
      requestAnimationFrame((ts) => this._frame(ts));
    }

    destroy() { this.alive = false; this.cv.remove(); }

    /** How many levels of orbs to show below the focused folder (1-8). */
    setLevels(n) {
      this.levels = Math.max(1, Math.min(MAX_LEVELS, n | 0));
      if (!this.focus) return;
      this.nodes = this._layout(this.focus);
      this.hover = null;
      this.t0 = performance.now() - 450;    // a short ease into the new layout
    }

    // ------------------------------------------------------------ data + layout
    setFocus(node) {
      this.focus = node;
      this.nodes = this._layout(node);
      this.t0 = performance.now();          // burst-out transition
      this.hover = null;
      if (this.opts.onFocus) this.opts.onFocus(node);
    }

    _layout(root) {
      // deeper maps are drawn smaller so the outer ring always fits where ring 2 used to be
      const fit = SHELL(2) / Math.max(SHELL(2), SHELL(this.levels));
      const out = [{ n: root, d: 0, pos: [0, 0, 0], dir: [0, 0, 1], parent: null }];
      const queue = [out[0]];
      while (queue.length && out.length < MAX_NODES) {
        const p = queue.shift();
        if (p.d >= this.levels || !p.n.children) continue;
        const kids = p.n.children.slice().sort((a, b) => b.value - a.value).slice(0, KIDS[p.d]);
        const m = kids.length;
        // directions: whole sphere for the first ring, a cap around the parent beyond it
        let basisU, basisV;
        if (p.d > 0) { basisU = norm(cross(p.dir, Math.abs(p.dir[1]) < 0.9 ? [0, 1, 0] : [1, 0, 0])); basisV = cross(p.dir, basisU); }
        const cap = p.d === 0 ? Math.PI : Math.min(1.05, 0.28 + 0.11 * Math.sqrt(m)) / p.d;
        kids.forEach((k, i) => {
          let dir;
          if (p.d === 0) {
            const y = m === 1 ? 0 : 1 - (2 * (i + 0.5)) / m, r = Math.sqrt(1 - y * y), ph = i * GOLDEN;
            dir = [Math.cos(ph) * r, y, Math.sin(ph) * r];
          } else {
            const ct = 1 - (1 - Math.cos(cap)) * (i + 0.5) / m, st = Math.sqrt(1 - ct * ct), ph = i * GOLDEN + p.d;
            dir = norm([
              p.dir[0] * ct + (basisU[0] * Math.cos(ph) + basisV[0] * Math.sin(ph)) * st,
              p.dir[1] * ct + (basisU[1] * Math.cos(ph) + basisV[1] * Math.sin(ph)) * st,
              p.dir[2] * ct + (basisU[2] * Math.cos(ph) + basisV[2] * Math.sin(ph)) * st,
            ]);
          }
          const node = { n: k, d: p.d + 1, dir, pos: dir.map((v) => v * SHELL(p.d + 1) * fit), parent: p };
          out.push(node);
          queue.push(node);
        });
      }
      const total = root.value || 1;
      for (const o of out) {
        if (o.d === 0) { o.r = 0; }
        else if (o.d === 1) {   // share of the whole view
          o.r = 5 + (o.n.data.file ? 16 : 26) * Math.sqrt((o.n.value || 0) / total);
        } else {                // share of its parent folder, a little smaller each level out
          o.r = (2.5 + 10 * Math.sqrt((o.n.value || 0) / (o.parent.n.value || 1))) * Math.pow(0.84, o.d - 2);
        }
        if (this.levels > 2 && o.d === 1) o.r *= 0.85 + 0.15 * fit;
        o.color = this.opts.colorFor(o.n);
        o.mark = this.opts.markOf ? this.opts.markOf(o.n) : 0;    // the file the search box mapped, and the way to it
        o.rgb = this._rgb(o.color);
      }
      return out;
    }

    _rgb(c) {
      const m = /rgba?\(([^)]+)\)/.exec(c);
      if (m) return m[1].split(",").slice(0, 3).map((v) => parseFloat(v));
      if (c[0] === "#") { const h = c.length === 4 ? c.replace(/(\w)/g, "$1$1").slice(1) : c.slice(1); return [0, 2, 4].map((i) => parseInt(h.substr(i, 2), 16)); }
      return [53, 227, 255];
    }

    // ------------------------------------------------------------ interaction
    _bind() {
      const cv = this.cv;
      let drag = null;
      cv.addEventListener("pointerdown", (e) => {
        drag = { x: e.clientX, y: e.clientY, yaw: this.yaw, pitch: this.pitch, moved: false };
        cv.setPointerCapture(e.pointerId); cv.style.cursor = "grabbing";
      });
      cv.addEventListener("pointermove", (e) => {
        if (drag) {
          const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
          if (Math.abs(dx) + Math.abs(dy) > 3) drag.moved = true;
          this.yaw = drag.yaw + dx * 0.008;
          this.pitch = Math.max(-1.35, Math.min(1.35, drag.pitch + dy * 0.008));
          this.auto = false; clearTimeout(this._resume);
          this._resume = setTimeout(() => (this.auto = true), 6000);
          return;
        }
        this._pick(e);
      });
      cv.addEventListener("pointerup", (e) => {
        const wasDrag = drag && drag.moved; drag = null; cv.style.cursor = "grab";
        if (!wasDrag) { this._pick(e); this._click(); }
      });
      cv.addEventListener("dblclick", (e) => {                               // a file: open it in its usual program
        this._pick(e);
        const h = this.hover;
        if (h && h.d !== 0 && h.n.data.file && !h.n.data.other && this.opts.onOpenFile) this.opts.onOpenFile(h.n);
      });
      cv.addEventListener("pointerleave", () => { this.hover = null; if (this.opts.onLeave) this.opts.onLeave(); });
      cv.addEventListener("wheel", (e) => {
        e.preventDefault();
        this.zoom = Math.max(0.45, Math.min(2.6, this.zoom * Math.exp(-e.deltaY * 0.0012)));
      }, { passive: false });
    }

    _pick(e) {
      const r = this.cv.getBoundingClientRect(), x = e.clientX - r.left, y = e.clientY - r.top;
      let best = null, bestD = 1e9;
      // the centre core always wins inside most of its disc, even with an orb passing in front of it
      const core = this.nodes[0];
      if (core && core.sx != null && Math.hypot(core.sx - x, core.sy - y) < Math.max(14, core.sr * 0.85)) {
        this.hover = core;
        this.cv.style.cursor = this._canUp(core) ? "pointer" : "grab";
        if (this.opts.onHover) this.opts.onHover(core.n, e);
        return;
      }
      for (const o of this.nodes) {
        if (o.d === 0) continue;
        if (!o.sx) continue;
        const rad = Math.max(7, o.sr + 4), d = Math.hypot(o.sx - x, o.sy - y);
        if (d < rad && (o.sz > (best ? best.sz : -9) || d < bestD * 0.5)) { best = o; bestD = d; }
      }
      this.hover = best;
      this.cv.style.cursor = best && (best.n.children || best.n.data.collapsed || best.d === 0 ||
        best.n.data.file) ? "pointer" : "grab";
      if (best && this.opts.onHover) this.opts.onHover(best.n, e);
      else if (!best && this.opts.onLeave) this.opts.onLeave();
    }

    _click() {
      const h = this.hover;
      if (!h) return;
      if (h.d === 0) {                                                       // centre = up one level
        if (h.n.parent) this.setFocus(h.n.parent);
        else if (this.opts.onUp) this.opts.onUp(h.n);                        // top of this map: load the folder above
        return;
      }
      if (h.n.children) this.setFocus(h.n);
      else if (h.n.data.collapsed && this.opts.onOpenCollapsed) this.opts.onOpenCollapsed(h.n);
      else if (h.n.data.other && this.opts.onOther) this.opts.onOther(h.n);       // "N smaller items": list them
      else if (h.n.data.file && !h.n.data.other && this.opts.onFile) this.opts.onFile(h.n);
    }

    // ------------------------------------------------------------ render
    _resize() {
      const d = Math.min(window.devicePixelRatio || 1, 2), r = this.box.getBoundingClientRect();
      this.W = r.width; this.H = r.height;
      this.cv.width = Math.round(this.W * d); this.cv.height = Math.round(this.H * d);
      this.ctx.setTransform(d, 0, 0, d, 0, 0);
    }

    _project(p, k) {
      const cy = Math.cos(this.yaw), sy = Math.sin(this.yaw), cp = Math.cos(this.pitch), sp = Math.sin(this.pitch);
      const x1 = p[0] * cy - p[2] * sy, z1 = p[0] * sy + p[2] * cy;          // yaw
      const y2 = p[1] * cp - z1 * sp, z2 = p[1] * sp + z1 * cp;             // pitch
      const D = 6, persp = D / (D - z2 * k);
      return [this.W / 2 + x1 * k * persp * this.scale, this.H / 2 + y2 * k * persp * this.scale, z2, persp];
    }

    _frame(ts) {
      if (!this.alive) return;
      requestAnimationFrame((t) => this._frame(t));
      if (this.box.offsetParent === null || !this.nodes.length) return;   // hidden view
      // never lay out in a zero-size box (everything would collapse onto the centre)
      if (!this.W || !this.H || Math.abs(this.box.clientHeight - this.H) > 2) this._resize();
      if (!this.W || !this.H) return;
      const ctx = this.ctx, reduced = !!this.opts.reduced;
      if (this.auto && !reduced) this.yaw += 0.0016;
      this.scale = Math.min(this.W, this.H) * 0.235 * this.zoom;
      const k = this.t0 ? ease(Math.min(1, (performance.now() - this.t0) / 750)) : 1;   // burst-out

      for (const o of this.nodes) {
        const [sx, sy, sz, persp] = this._project(o.pos, k);
        o.sx = sx; o.sy = sy; o.sz = sz; o.sr = o.r * persp * Math.sqrt(this.zoom);
      }
      ctx.clearRect(0, 0, this.W, this.H);

      // highlighted branch: hovered node and its ancestors
      const lit = new Set();
      for (let h = this.hover; h; h = h.parent) lit.add(h);

      // beams
      ctx.save();
      ctx.globalCompositeOperation = "lighter";
      for (const o of this.nodes) {
        if (!o.parent) continue;
        const p = o.parent, depthFade = 0.3 + 0.7 * ((o.sz + 2.5) / 5);
        const on = lit.has(o);
        if (o.mark) {                     // the way to the marked file
          ctx.strokeStyle = this._markRgba(0.85 * depthFade);
          ctx.lineWidth = 2.2;
          ctx.beginPath(); ctx.moveTo(p.sx, p.sy); ctx.lineTo(o.sx, o.sy); ctx.stroke();
          continue;
        }
        const g = ctx.createLinearGradient(p.sx, p.sy, o.sx, o.sy);
        g.addColorStop(0, `rgba(${p.d === 0 ? "140,220,255" : p.rgb.join(",")},${(on ? 0.75 : 0.22) * depthFade})`);
        g.addColorStop(1, `rgba(${o.rgb.join(",")},${(on ? 0.9 : 0.32) * depthFade})`);
        ctx.strokeStyle = g;
        ctx.lineWidth = on ? 2 : Math.max(0.6, 1.4 - o.d * 0.25);
        ctx.beginPath(); ctx.moveTo(p.sx, p.sy); ctx.lineTo(o.sx, o.sy); ctx.stroke();
      }
      ctx.restore();

      // orbs, back to front
      const order = this.nodes.slice().sort((a, b) => a.sz - b.sz);
      for (const o of order) {
        if (o.d === 0) { this._drawCore(o, ts); continue; }
        const [r, g, b] = o.rgb, rr = Math.max(1.6, o.sr), fade = 0.35 + 0.65 * ((o.sz + 2.5) / 5);
        const on = lit.has(o);
        // glow (skipped for the small far-out orbs: hundreds of them would slow the animation)
        if (o.d <= 3 || on) {
        ctx.save(); ctx.globalCompositeOperation = "lighter";
        const glow = ctx.createRadialGradient(o.sx, o.sy, 0, o.sx, o.sy, rr * 3.2);
        glow.addColorStop(0, `rgba(${r},${g},${b},${(on ? 0.5 : 0.28) * fade})`);
        glow.addColorStop(1, `rgba(${r},${g},${b},0)`);
        ctx.fillStyle = glow; ctx.beginPath(); ctx.arc(o.sx, o.sy, rr * 3.2, 0, Math.PI * 2); ctx.fill();
        ctx.restore();
        }
        // shaded sphere: highlight up-left, darker rim
        const sph = ctx.createRadialGradient(o.sx - rr * 0.35, o.sy - rr * 0.4, rr * 0.08, o.sx, o.sy, rr);
        sph.addColorStop(0, `rgba(255,255,255,${0.95 * fade})`);
        sph.addColorStop(0.28, `rgba(${Math.min(255, r + 70)},${Math.min(255, g + 70)},${Math.min(255, b + 70)},${0.95 * fade})`);
        sph.addColorStop(0.75, `rgba(${r},${g},${b},${0.85 * fade})`);
        sph.addColorStop(1, `rgba(${r * 0.3 | 0},${g * 0.3 | 0},${b * 0.4 | 0},${0.9 * fade})`);
        ctx.fillStyle = sph; ctx.beginPath(); ctx.arc(o.sx, o.sy, rr, 0, Math.PI * 2); ctx.fill();
        // folders get an orbit ring; folders mapped only by size get a dashed one
        if (o.n.children || o.n.data.collapsed) {
          ctx.strokeStyle = `rgba(190,235,255,${(on ? 0.9 : 0.4) * fade})`;
          ctx.lineWidth = 1;
          ctx.setLineDash(o.n.data.collapsed ? [2, 3] : []);
          ctx.beginPath(); ctx.ellipse(o.sx, o.sy, rr * 1.55, rr * 0.5, this.yaw * 0.6 + o.d, 0, Math.PI * 2); ctx.stroke();
          ctx.setLineDash([]);
        }
        if (o.mark === 1 || o.mark === 2) {    // the marked file: a pulsing ring
          ctx.strokeStyle = this._markRgba(0.95);
          ctx.lineWidth = 2.2;
          ctx.beginPath(); ctx.arc(o.sx, o.sy, rr + 6 + (reduced ? 0 : 2.5 * Math.sin(ts / 260)), 0, Math.PI * 2); ctx.stroke();
        }
        if (on) {
          ctx.strokeStyle = "rgba(255,255,255,0.9)"; ctx.lineWidth = 1.2;
          ctx.beginPath(); ctx.arc(o.sx, o.sy, rr + 4, 0, Math.PI * 2); ctx.stroke();
        }
      }

      // labels for the bigger, nearer orbs
      ctx.font = "10.5px 'Cascadia Mono', Consolas, monospace";
      ctx.textAlign = "center";
      for (const o of order) {
        if (o.d === 0) continue;
        const marked = o.mark === 1 || o.mark === 2;
        const show = lit.has(o) || marked || (o.d === 1 && o.sz > -0.6);
        if (!show) continue;
        const name = o.n.data.name.length > 18 ? o.n.data.name.slice(0, 17) + "…" : o.n.data.name;
        const a = lit.has(o) || marked ? 1 : 0.35 + 0.55 * ((o.sz + 2.5) / 5);
        ctx.fillStyle = `rgba(2,6,11,${0.55 * a})`;
        const w = ctx.measureText(name).width;
        ctx.fillRect(o.sx - w / 2 - 3, o.sy + o.sr + 5, w + 6, 14);
        ctx.fillStyle = marked ? this._markRgba(1) : `rgba(214,243,255,${a})`;
        ctx.fillText(name, o.sx, o.sy + o.sr + 16);
      }
    }

    _markRgba(a) { return `rgba(${this._rgb(this.opts.mark || "#ff2bd6").join(",")},${a})`; }

    _canUp(o) { return !!(o.n.parent || (this.opts.canUp && this.opts.canUp(o.n))); }

    _drawCore(o, ts) {
      const ctx = this.ctx, R = Math.max(20, Math.min(this.W, this.H) * 0.055 * Math.sqrt(this.zoom));
      if (this.core) this.core.draw(ctx, o.sx, o.sy, R, this.hover === o ? "listening" : "idle", 0.1, ts, !!this.opts.reduced);
      else { ctx.fillStyle = "#e8f6ff"; ctx.beginPath(); ctx.arc(o.sx, o.sy, R * 0.5, 0, Math.PI * 2); ctx.fill(); }
      o.sr = R * 0.9;
      const name = o.n.data.name;
      ctx.font = "600 12px 'Cascadia Mono', Consolas, monospace"; ctx.textAlign = "center";
      ctx.fillStyle = "rgba(232,246,255,0.95)";
      ctx.fillText(name.length > 24 ? name.slice(0, 23) + "…" : name, o.sx, o.sy + R * 1.1 + 34);
      if (this._canUp(o)) {
        ctx.font = "9.5px 'Cascadia Mono', Consolas, monospace"; ctx.fillStyle = "rgba(117,147,169,0.9)";
        ctx.fillText("▲ CLICK CORE TO GO UP", o.sx, o.sy + R * 1.1 + 49);
      }
    }
  }

  window.FsOrbGraph = FsOrbGraph;
})();
