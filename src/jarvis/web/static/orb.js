/* Jarvis HUD — "energy orb" core renderer (canvas 2D, additive light).
   A glowing sphere of luminous filaments orbiting in 3D around a white-hot
   core, inside a fine tick-mark bezel. Reacts to state and audio energy. */
(() => {
  "use strict";

  // Palettes per state: filament colours (RGB). Additive blending turns
  // overlaps toward white, which gives the "plasma" look.
  const PALETTES = {
    idle:      [[70, 170, 255], [60, 230, 255], [150, 120, 255], [110, 255, 210], [255, 200, 110], [210, 120, 255]],
    listening: [[120, 230, 255], [90, 255, 255], [170, 200, 255], [120, 255, 230], [200, 240, 255], [140, 170, 255]],
    thinking:  [[255, 190, 90], [255, 150, 60], [255, 220, 140], [120, 200, 255], [255, 120, 160], [255, 240, 180]],
    speaking:  [[80, 255, 200], [70, 210, 255], [150, 255, 160], [190, 140, 255], [255, 210, 120], [100, 240, 255]],
    error:     [[255, 80, 100], [255, 120, 90], [255, 60, 140], [255, 170, 120], [200, 80, 255], [255, 100, 100]],
    offline:   [[90, 110, 140], [80, 100, 130], [110, 120, 150], [90, 120, 140], [120, 120, 130], [100, 110, 140]],
  };
  const SPEED = { idle: 1, listening: 1.6, thinking: 3.0, speaking: 1.8, error: 0.6, offline: 0.25 };

  const rand = (a, b) => a + Math.random() * (b - a);
  const lerp = (a, b, t) => a + (b - a) * t;

  function unit(v) { const n = Math.hypot(v[0], v[1], v[2]) || 1; return [v[0] / n, v[1] / n, v[2] / n]; }
  function cross(a, b) { return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]; }

  class Orb {
    constructor(count = 44) {
      this.fil = Array.from({ length: count }, (_, i) => this._filament(i));
      this.sparks = Array.from({ length: 70 }, () => ({
        a: rand(0, Math.PI * 2), b: rand(-1, 1), r: rand(0.25, 1.02), s: rand(0.2, 1.2), z: rand(0.5, 1.6),
      }));
      this.col = PALETTES.offline.map((c) => c.slice());
      this.energy = 0;
      this.spin = 0;
      this.last = 0;
    }

    _filament(i) {
      const n = unit([rand(-1, 1), rand(-1, 1), rand(-1, 1)]);   // orbit plane normal
      const u = unit(cross(n, Math.abs(n[0]) < 0.9 ? [1, 0, 0] : [0, 1, 0]));
      const v = cross(n, u);
      return {
        u, v,
        r: Math.pow(rand(0.12, 1), 0.6) * 0.95,  // biased outward but filling the sphere
        ecc: rand(0.55, 1.0),               // elliptical ribbons
        k: Math.floor(rand(2, 6)),          // wobble lobes
        amp: rand(0.04, 0.16),
        ph: rand(0, Math.PI * 2),
        w: rand(0.25, 1.1) * (Math.random() < 0.5 ? -1 : 1), // precession speed
        axis: unit([rand(-1, 1), rand(-1, 1), rand(-1, 1)]),
        width: rand(0.9, 2.8),
        ci: Math.random() < 0.6 ? Math.floor(rand(0, 2)) : Math.floor(rand(2, 6)), // mostly cyan/blue
        bright: rand(0.5, 1),
        arc: rand(0.35, 0.95) * Math.PI * 2,  // partial arcs: flowing ribbons, not full loops
        start: rand(0, Math.PI * 2),
        drift: rand(0.2, 0.8) * (Math.random() < 0.5 ? -1 : 1), // ribbon slides along its orbit
      };
    }

    // rotate vector p around unit axis a by angle t (Rodrigues)
    static rot(p, a, t) {
      const c = Math.cos(t), s = Math.sin(t), d = p[0] * a[0] + p[1] * a[1] + p[2] * a[2];
      const x = cross(a, p);
      return [p[0] * c + x[0] * s + a[0] * d * (1 - c), p[1] * c + x[1] * s + a[1] * d * (1 - c),
              p[2] * c + x[2] * s + a[2] * d * (1 - c)];
    }

    draw(ctx, cx, cy, R, status, level, tms, reduced = false) {
      const t = tms / 1000;
      const dt = this.last ? Math.min(0.05, t - this.last) : 0.016;
      this.last = t;
      const pal = PALETTES[status] || PALETTES.idle;
      this.col = this.col.map((c, i) => c.map((v, j) => lerp(v, pal[i][j], 0.06)));
      this.energy = lerp(this.energy, level, 0.22);
      const E = this.energy;
      const sp = (SPEED[status] || 1) * (1 + E * 1.5);
      if (!reduced) this.spin += dt * sp;
      const S = this.spin;
      const dim = status === "offline" ? 0.45 : 1;

      ctx.save();
      // ---- ambient halo
      const halo = ctx.createRadialGradient(cx, cy, R * 0.2, cx, cy, R * 2.6);
      const hc = this.col[0];
      halo.addColorStop(0, `rgba(${hc[0] | 0},${hc[1] | 0},${hc[2] | 0},${0.16 * dim + E * 0.12})`);
      halo.addColorStop(0.45, `rgba(${hc[0] | 0},${hc[1] | 0},${hc[2] | 0},0.035)`);
      halo.addColorStop(1, "rgba(0,0,0,0)");
      ctx.fillStyle = halo;
      ctx.fillRect(cx - R * 2.7, cy - R * 2.7, R * 5.4, R * 5.4);

      // ---- sphere body (glassy blue shell)
      const body = ctx.createRadialGradient(cx - R * 0.2, cy - R * 0.25, R * 0.05, cx, cy, R);
      body.addColorStop(0, "rgba(120,190,255,0.10)");
      body.addColorStop(0.7, "rgba(30,90,180,0.10)");
      body.addColorStop(0.93, `rgba(${hc[0] | 0},${hc[1] | 0},${hc[2] | 0},0.22)`);
      body.addColorStop(1, "rgba(0,0,0,0)");
      ctx.fillStyle = body;
      ctx.beginPath(); ctx.arc(cx, cy, R, 0, Math.PI * 2); ctx.fill();

      ctx.globalCompositeOperation = "lighter";
      ctx.lineCap = "round"; ctx.lineJoin = "round";

      // ---- inner energy glow (fills the sphere so it reads as volumetric light)
      const fill = ctx.createRadialGradient(cx, cy, 0, cx, cy, R * 0.95);
      fill.addColorStop(0, `rgba(170,220,255,${0.32 * dim + E * 0.15})`);
      fill.addColorStop(0.35, `rgba(${hc[0] | 0},${hc[1] | 0},${hc[2] | 0},${0.16 * dim})`);
      fill.addColorStop(1, "rgba(0,0,0,0)");
      ctx.fillStyle = fill;
      ctx.beginPath(); ctx.arc(cx, cy, R, 0, Math.PI * 2); ctx.fill();

      // ---- luminous ribbons orbiting in 3D (partial arcs, tapered ends)
      const STEPS = 54;
      const persp = 2.8;
      for (const f of this.fil) {
        const ang = S * f.w;
        const u = Orb.rot(f.u, f.axis, ang), v = Orb.rot(f.v, f.axis, ang);
        const c = this.col[f.ci];
        const th0 = f.start + S * f.drift;
        const pts = [];
        for (let i = 0; i <= STEPS; i++) {
          const th = th0 + (i / STEPS) * f.arc;
          const wob = 1 + (f.amp + E * 0.14) * Math.sin(f.k * th + f.ph + S * 1.7);
          const rr = f.r * wob;
          const x = (u[0] * Math.cos(th) * f.ecc + v[0] * Math.sin(th)) * rr;
          const y = (u[1] * Math.cos(th) * f.ecc + v[1] * Math.sin(th)) * rr;
          const z = (u[2] * Math.cos(th) * f.ecc + v[2] * Math.sin(th)) * rr;
          const p = persp / (persp - z);                 // simple perspective
          pts.push([cx + x * R * p, cy + y * R * p, z]);
        }
        // three passes: soft bloom, glow, bright core line. Short segments so
        // the far side is dimmer and the ends taper.
        for (let pass = 0; pass < 3; pass++) {
          const lw = [f.width * 9, f.width * 3.2, f.width][pass];
          const base = [0.022, 0.07, 0.62][pass];
          ctx.lineWidth = lw;
          for (let i = 0; i < STEPS; i += 2) {
            const a = pts[i];
            const depth = (a[2] + 1) / 2;                 // 0 back .. 1 front
            const taper = Math.sin(Math.PI * (i / STEPS)); // fade in/out along the ribbon
            const alpha = base * f.bright * dim * taper * (0.3 + 0.7 * depth) * (0.8 + E * 0.7);
            if (alpha < 0.004) continue;
            ctx.strokeStyle = `rgba(${c[0] | 0},${c[1] | 0},${c[2] | 0},${alpha.toFixed(3)})`;
            ctx.beginPath(); ctx.moveTo(a[0], a[1]);
            for (let j = i + 1; j <= Math.min(STEPS, i + 2); j++) ctx.lineTo(pts[j][0], pts[j][1]);
            ctx.stroke();
          }
        }
      }

      // ---- iridescent rim
      for (let k = 0; k < 3; k++) {
        const c = this.col[[1, 2, 4][k]];
        ctx.strokeStyle = `rgba(${c[0] | 0},${c[1] | 0},${c[2] | 0},${(0.16 - k * 0.04) * dim})`;
        ctx.lineWidth = 6 - k * 2;
        ctx.beginPath(); ctx.arc(cx, cy, R * (0.985 - k * 0.012), 0, Math.PI * 2); ctx.stroke();
      }

      // ---- sparks drifting inside the sphere
      for (const s of this.sparks) {
        const a = s.a + S * s.s * 0.6, y = s.b;
        const rr = Math.sqrt(1 - y * y) * s.r;
        const x = Math.cos(a) * rr, z = Math.sin(a) * rr;
        const p = persp / (persp - z);
        const px = cx + x * R * p, py = cy + y * s.r * R * p;
        const al = (0.15 + 0.6 * ((z + 1) / 2)) * dim * (0.6 + E);
        ctx.fillStyle = `rgba(220,240,255,${al.toFixed(3)})`;
        ctx.beginPath(); ctx.arc(px, py, 0.7 * s.z * (0.8 + E), 0, Math.PI * 2); ctx.fill();
      }

      // ---- white-hot core
      const pulse = reduced ? 0.5 : 0.5 + 0.5 * Math.sin(t * (status === "idle" ? 1.3 : 3.2));
      const coreR = R * (0.62 + E * 0.25 + pulse * 0.04);
      const core = ctx.createRadialGradient(cx, cy, 0, cx, cy, coreR);
      core.addColorStop(0, `rgba(255,255,255,${1.0 * dim})`);
      core.addColorStop(0.08, `rgba(255,255,255,${0.95 * dim})`);
      core.addColorStop(0.2, `rgba(215,240,255,${0.6 * dim})`);
      core.addColorStop(0.45, `rgba(${hc[0] | 0},${hc[1] | 0},${hc[2] | 0},${0.22 * dim})`);
      core.addColorStop(1, "rgba(0,0,0,0)");
      ctx.fillStyle = core;
      ctx.beginPath(); ctx.arc(cx, cy, coreR, 0, Math.PI * 2); ctx.fill();

      ctx.globalCompositeOperation = "source-over";

      // ---- bezel: fine ticks, crosshair markers, dotted inner ring
      const B = R * 1.1;
      ctx.save(); ctx.translate(cx, cy);
      ctx.rotate(reduced ? 0 : t * 0.02);
      for (let i = 0; i < 120; i++) {
        const a = (i / 120) * Math.PI * 2, long = i % 10 === 0;
        const r1 = B, r2 = B + (long ? 9 : 5);
        ctx.strokeStyle = `rgba(170,215,255,${(long ? 0.75 : 0.38) * dim})`;
        ctx.lineWidth = long ? 1.6 : 1;
        ctx.beginPath(); ctx.moveTo(Math.cos(a) * r1, Math.sin(a) * r1); ctx.lineTo(Math.cos(a) * r2, Math.sin(a) * r2); ctx.stroke();
      }
      ctx.restore();
      ctx.save(); ctx.translate(cx, cy);
      ctx.strokeStyle = `rgba(150,205,255,${0.35 * dim})`; ctx.lineWidth = 1;
      ctx.beginPath(); ctx.arc(0, 0, B - 3, 0, Math.PI * 2); ctx.stroke();
      // dotted ring, slowly counter-rotating
      ctx.rotate(reduced ? 0 : -t * 0.08);
      ctx.fillStyle = `rgba(160,215,255,${0.45 * dim})`;
      for (let i = 0; i < 72; i++) {
        const a = (i / 72) * Math.PI * 2;
        ctx.beginPath(); ctx.arc(Math.cos(a) * (R * 1.02), Math.sin(a) * (R * 1.02), 0.9, 0, Math.PI * 2); ctx.fill();
      }
      ctx.restore();
      // crosshair markers at N / E / S / W
      ctx.save(); ctx.translate(cx, cy);
      ctx.strokeStyle = `rgba(190,230,255,${0.85 * dim})`; ctx.lineWidth = 1.4;
      for (let k = 0; k < 4; k++) {
        ctx.save(); ctx.rotate((k * Math.PI) / 2);
        const r = B + 13;
        ctx.beginPath();
        ctx.moveTo(-5, -r); ctx.lineTo(5, -r);          // bar
        ctx.moveTo(0, -r - 6); ctx.lineTo(0, -r + 4);   // stem
        ctx.moveTo(-5, -r); ctx.lineTo(-5, -r + 4);     // bracket ends
        ctx.moveTo(5, -r); ctx.lineTo(5, -r + 4);
        ctx.stroke();
        ctx.restore();
      }
      ctx.restore();
      ctx.restore();
    }
  }

  window.JarvisOrb = Orb;
})();
