"use client";
// The call orb: four soft colour clouds around a dark core, swelling with the live audio level.
// fly(target) is the end-of-call animation: the orb itself shrinks in place to a small point (same
// colours, no outline), travels one of ten routes (slow, fast, slow) and fades into `target`.
import { forwardRef, useEffect, useImperativeHandle, useRef } from "react";

const COLORS = ["var(--red)", "var(--green)", "var(--yellow)", "var(--blue)"];

// Waypoints as fractions of the window, between the orb and the target.
const ROUTES = [
  [[0.82, 0.69], [0.49, 0.87], [0.21, 0.62]],
  [[0.87, 0.2], [0.63, 0.1], [0.29, 0.16]],
  [[0.43, 0.71], [0.69, 0.84], [0.39, 0.47], [0.18, 0.67]],
  [[0.76, 0.47], [0.88, 0.78], [0.53, 0.91], [0.26, 0.58]],
  [[0.68, 0.13], [0.43, 0.26], [0.6, 0.58], [0.28, 0.78]],
  [[0.39, 0.2], [0.26, 0.62], [0.53, 0.8], [0.36, 0.42]],
  [[0.9, 0.4], [0.75, 0.13], [0.44, 0.07], [0.21, 0.22]],
  [[0.58, 0.78], [0.83, 0.62], [0.69, 0.28], [0.39, 0.18]],
  [[0.35, 0.56], [0.57, 0.71], [0.76, 0.47], [0.49, 0.29], [0.22, 0.47]],
  [[0.8, 0.91], [0.35, 0.89], [0.17, 0.58]],
];

const ease = (x) => (x < 0.5 ? 4 * x * x * x : 1 - Math.pow(-2 * x + 2, 3) / 2);
const pace = (x) => (x < 0.5 ? 16 * Math.pow(x, 5) : 1 - Math.pow(-2 * x + 2, 5) / 2); // slow, fast, slow
const clamp = (x) => Math.max(0, Math.min(1, x));
const COLLAPSE = 1.0, TRAVEL = 3.2, MERGE = 0.5;

function catmull(pts, u) {
  const n = pts.length - 1, f = Math.min(u * n, n - 1e-6), i = Math.floor(f), t = f - i;
  const p0 = pts[Math.max(0, i - 1)], p1 = pts[i], p2 = pts[i + 1], p3 = pts[Math.min(n, i + 2)];
  return [0, 1].map((k) => 0.5 * (2 * p1[k] + (-p0[k] + p2[k]) * t + (2 * p0[k] - 5 * p1[k] + 4 * p2[k] - p3[k]) * t * t
    + (-p0[k] + 3 * p1[k] - 3 * p2[k] + p3[k]) * t * t * t));
}

const Orb = forwardRef(function Orb({ getLevel, calm = false, size }, ref) {
  const box = useRef(null);
  const blobs = useRef([]);
  const core = useRef(null);
  const level = useRef(0);
  const flight = useRef(null);
  const lastRoute = useRef(-1);
  const levelFn = useRef(getLevel);
  levelFn.current = getLevel;

  useEffect(() => {
    let raf;
    const t0 = performance.now();
    const frame = (now) => {
      const t = (now - t0) / 1000;
      const f = flight.current;
      let target = f ? 0 : levelFn.current ? levelFn.current(t) : 0.06 + 0.04 * Math.sin(t * 1.3);
      if (calm) target = Math.min(target, 0.12);
      level.current = level.current * 0.8 + target * 0.2;
      const lv = level.current;
      blobs.current.forEach((el, i) => {
        if (!el) return;
        const a = t * (lv > 0.15 ? 0.45 : 0.22) + (i * Math.PI) / 2;
        const r = (16 + lv * 46) * (size ? size / 460 : 1);
        const s = 0.82 + lv * 0.7 + 0.04 * Math.sin(t * 1.7 + i);
        el.style.transform = `translate(${(Math.cos(a) * r).toFixed(1)}px,${(Math.sin(a) * r).toFixed(1)}px) scale(${s.toFixed(3)})`;
      });
      if (core.current) core.current.style.transform = `scale(${(1 + lv * 0.1).toFixed(3)})`;
      if (f && box.current) {
        const e = (now - f.start) / 1000;
        const c = ease(clamp(e / COLLAPSE));
        const u = pace(clamp((e - COLLAPSE) / TRAVEL));
        const m = ease(clamp((e - COLLAPSE - TRAVEL) / MERGE));
        const [x, y] = catmull(f.pts, u);
        const pulse = e > COLLAPSE ? 1 + 0.12 * Math.sin(e * 9) : 1;
        const s = Math.max(0.001, (1 - 0.95 * c) * pulse * (1 - m));
        box.current.style.transform = `translate(${(x - f.pts[0][0]).toFixed(1)}px,${(y - f.pts[0][1]).toFixed(1)}px) scale(${s.toFixed(4)})`;
        box.current.style.opacity = String(1 - m);
        if (core.current) core.current.style.borderColor = `rgba(236,229,216,${(0.14 * (1 - c)).toFixed(3)})`;
        if (e > COLLAPSE + TRAVEL + MERGE) {
          flight.current = null;
          f.done();
        }
      }
      raf = requestAnimationFrame(frame);
    };
    raf = requestAnimationFrame(frame);
    return () => cancelAnimationFrame(raf);
  }, [calm, size]);

  useImperativeHandle(ref, () => ({
    fly(target) {
      return new Promise((resolve) => {
        const el = box.current;
        if (!el || !target || window.matchMedia("(prefers-reduced-motion: reduce)").matches) { resolve(); return; }
        const a = el.getBoundingClientRect(), b = target.getBoundingClientRect();
        const start = [a.left + a.width / 2, a.top + a.height / 2], end = [b.left + b.width / 2, b.top + b.height / 2];
        let r = Math.floor(Math.random() * ROUTES.length);
        if (r === lastRoute.current) r = (r + 1 + Math.floor(Math.random() * (ROUTES.length - 1))) % ROUTES.length;
        lastRoute.current = r;
        const W = window.innerWidth, H = window.innerHeight;
        const pts = [start, ...ROUTES[r].map(([fx, fy]) => [fx * W, fy * H]), end];
        let finished = false;
        const done = () => { if (!finished) { finished = true; resolve(); } };
        flight.current = { start: performance.now(), pts, done };
        // A background tab gets no animation frames: finish on a timer so the call still wraps up.
        setTimeout(() => {
          if (finished) return;
          flight.current = null;
          if (box.current) box.current.style.opacity = "0";
          done();
        }, (COLLAPSE + TRAVEL + MERGE) * 1000 + 600);
      });
    },
    reset() {
      flight.current = null;
      if (box.current) { box.current.style.transform = ""; box.current.style.opacity = "1"; }
      if (core.current) core.current.style.borderColor = "";
    },
  }), []);

  const style = size ? { width: size, height: size } : undefined;
  return (
    <div className="orb" ref={box} style={style} aria-hidden="true">
      {COLORS.map((c, i) => (
        <div key={c} className="blob" ref={(el) => (blobs.current[i] = el)}
          style={{ background: c, filter: `blur(${size ? Math.round(48 * size / 460) : 48}px)` }} />
      ))}
      <div className="core" ref={core} />
    </div>
  );
});

export default Orb;
