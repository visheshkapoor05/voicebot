"use client";
// Samples: ready-made agents (one click loads the prompt into the Voicebot tab) and example calls
// to listen to (public/samples/index.json; caller on the left channel, bot on the right).
import { useEffect, useRef, useState } from "react";
import { AGENTS } from "@/lib/data";

function ExampleCall({ c }) {
  const audio = useRef(null);
  const [playing, setPlaying] = useState(false);
  const [frac, setFrac] = useState(0);
  const bars = c.peaks || [];
  return (
    <div style={{ display: "flex", alignItems: "center", gap: 18, padding: "14px 4px", borderTop: "1px solid var(--raised)", flexWrap: "wrap" }}>
      <audio ref={audio} src={`/samples/${c.file}`} preload="none" onPlay={() => setPlaying(true)} onPause={() => setPlaying(false)}
        onEnded={() => { setPlaying(false); setFrac(0); }} onTimeUpdate={(e) => setFrac(e.target.duration ? e.target.currentTime / e.target.duration : 0)} />
      <button type="button" aria-label={`${playing ? "Pause" : "Play"} ${c.title}`} onClick={() => (audio.current.paused ? audio.current.play() : audio.current.pause())}
        style={{ width: 42, height: 42, flex: "none", borderRadius: "50%", border: "1px solid var(--line2)", background: playing ? "var(--text)" : "transparent", color: playing ? "var(--bg)" : "var(--text)", display: "flex", alignItems: "center", justifyContent: "center" }}>
        <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">{playing ? <><rect x="6" y="5" width="4" height="14" rx="1" /><rect x="14" y="5" width="4" height="14" rx="1" /></> : <path d="M8 5v14l11-7z" />}</svg>
      </button>
      <div style={{ width: 280, flex: "none", display: "flex", flexDirection: "column", gap: 3 }}>
        <span style={{ fontSize: 15 }}>{c.title}</span>
        <span className="muted" style={{ fontSize: 12 }}>{c.sub}</span>
      </div>
      <div style={{ flex: "1 1 200px", minWidth: 0, height: 34, display: "flex", alignItems: "center", gap: 2 }} aria-hidden="true">
        {bars.map((v, i) => (
          <span key={i} style={{ flex: 1, borderRadius: 2, height: `${4 + v * 28}px`, background: i / bars.length <= frac && playing ? (i % 2 ? "var(--green)" : "var(--blue)") : "rgba(236,229,216,.28)" }} />
        ))}
      </div>
      <span className="soft num" style={{ width: 220, textAlign: "right", fontSize: 13 }}>{c.stats}</span>
    </div>
  );
}

export default function SamplesTab({ onUse }) {
  const [calls, setCalls] = useState(null);
  useEffect(() => {
    fetch("/samples/index.json").then((r) => (r.ok ? r.json() : [])).then(setCalls).catch(() => setCalls([]));
  }, []);
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 30 }}>
      <div className="page-head" style={{ marginBottom: 0, flexDirection: "column", alignItems: "flex-start", gap: 6 }}>
        <h1 className="page-title">Samples</h1>
        <span className="muted">Start from a ready-made agent, or listen to how calls go.</span>
      </div>
      <section aria-labelledby="agents-h" style={{ display: "flex", flexDirection: "column", gap: 14 }}>
        <span id="agents-h" className="label">Ready-made agents</span>
        <div className="grid3">
          {AGENTS.map((a) => (
            <div key={a.id} className="card" style={{ display: "flex", flexDirection: "column", gap: 10, padding: "18px 20px" }}>
              <span style={{ display: "flex", alignItems: "center", gap: 10, fontSize: 16 }}><span className="status-dot" style={{ margin: 0, width: 8, height: 8, background: a.dot }} />{a.title}</span>
              <span className="muted" style={{ fontSize: 13, lineHeight: 1.55 }}>{a.text}</span>
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, marginTop: "auto" }}>
                <span className="dim" style={{ fontSize: 12 }}>{a.meta}</span>
                <button type="button" className="btn" onClick={() => onUse(a)}>Use this agent</button>
              </div>
            </div>
          ))}
        </div>
        <span className="dim" style={{ fontSize: 12 }}>Agents other than the birthday offer are templates: replace the [BRACKETED] parts with your details.</span>
      </section>
      <section aria-labelledby="calls-h" style={{ display: "flex", flexDirection: "column", gap: 6 }}>
        <span id="calls-h" className="label" style={{ paddingBottom: 8 }}>Example calls</span>
        {calls === null && <span className="dim" style={{ fontSize: 13 }}>Loading…</span>}
        {calls && !calls.length && <span className="dim" style={{ fontSize: 13 }}>No example calls in this deployment yet.</span>}
        {calls && calls.map((c) => <ExampleCall key={c.file} c={c} />)}
      </section>
    </div>
  );
}
