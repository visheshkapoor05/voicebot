"use client";
// The browser audio engine (public/engine/*.js) defines PipelineStream, PhoneCall and CallRecorder
// as top-level consts in classic scripts: global names, but not properties of window. An indirect
// eval reads them from the global scope.
export function engine(name) {
  try {
    // eslint-disable-next-line no-eval
    return (0, eval)(`typeof ${name} !== "undefined" ? ${name} : undefined`);
  } catch {
    return undefined;
  }
}

export function engineReady() {
  return !!(engine("PipelineStream") && engine("PhoneCall") && engine("CallRecorder"));
}

export function configureEngine(backend, keys) {
  window.VB_BACKEND = (backend || "").replace(/\/$/, "");
  window.VB_ENGINE_BASE = "/engine/";
  const clean = {};
  for (const [k, v] of Object.entries(keys || {})) if (typeof v === "string" && v.trim()) clean[k] = v.trim();
  window.VB_API_KEYS = Object.keys(clean).length ? clean : undefined;
  return clean;
}

// dBFS (silence ≈ -100, speech ≈ -40…-15) to 0..1 for the orb.
export function toLevel(db) {
  return Math.max(0, Math.min(1, (db + 58) / 42));
}
