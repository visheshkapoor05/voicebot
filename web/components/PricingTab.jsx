"use client";
import { useState } from "react";
import { PRICE_TABS } from "@/lib/data";

const VOICES = [["Bulbul", 1.08], ["ElevenLabs Tara", 2.05], ["Fonada", 0.32]];
const inr = (x) => (x >= 100000 ? `₹${(x / 100000).toFixed(2)} lakh` : `₹${Math.round(x).toLocaleString("en-IN")}`);

export default function PricingTab() {
  const [tab, setTab] = useState(0);
  const [voice, setVoice] = useState(0);
  const [mins, setMins] = useState(1);
  const [calls, setCalls] = useState(50000);
  const T = PRICE_TABS[tab];
  const max = Math.max(...T.rows.map((r) => r[3]));
  const perMin = 0.245 + 0.185 + VOICES[voice][1];
  const perCall = perMin * mins;
  return (
    <div style={{ display: "flex", gap: 36, flexWrap: "wrap" }}>
      <div style={{ flex: "999 1 560px", minWidth: 0, display: "flex", flexDirection: "column", gap: 24 }}>
        <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
          <h1 className="page-title">Pricing</h1>
          <span className="muted">What each model costs inside one real minute of conversation. Prices checked 19–20 Nov 2026, USD at ₹95.</span>
        </div>
        <div role="tablist" aria-label="Stage" style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
          {PRICE_TABS.map((p, i) => (
            <button key={p.label} type="button" role="tab" aria-selected={i === tab} className={`pill ${i === tab ? "on" : ""}`} onClick={() => setTab(i)}>{p.label}</button>
          ))}
        </div>
        <div style={{ overflowX: "auto" }}>
          <div style={{ minWidth: 620 }}>
            <div className="muted" style={{ display: "grid", gridTemplateColumns: "2.2fr 1.6fr 2.4fr 1fr", gap: 16, padding: "0 4px 10px", fontSize: 12, borderBottom: "1px solid var(--line)" }}>
              <span>Model</span><span>List price</span><span>In a real minute</span><span style={{ textAlign: "right" }}>Speed</span>
            </div>
            {T.rows.map((r) => (
              <div key={r[0]} style={{ display: "grid", gridTemplateColumns: "2.2fr 1.6fr 2.4fr 1fr", gap: 16, alignItems: "center", padding: "15px 4px", borderBottom: "1px solid var(--raised)" }}>
                <span style={{ display: "flex", flexDirection: "column", gap: 3 }}><span className={r[5] ? "" : "soft"}>{r[0]}</span><span className="dim" style={{ fontSize: 12 }}>{r[1]}</span></span>
                <span className="soft" style={{ fontSize: 13 }}>{r[2]}</span>
                <span style={{ display: "flex", alignItems: "center", gap: 12 }}>
                  <span style={{ flex: 1, height: 4, borderRadius: 2, background: "var(--line)", display: "flex" }}>
                    <span style={{ height: 4, borderRadius: 2, width: `${(r[3] / max) * 100}%`, background: r[5] ? T.color : "rgba(236,229,216,.3)" }} />
                  </span>
                  <span className="num" style={{ width: 52, textAlign: "right" }}>₹{r[3].toFixed(2)}</span>
                </span>
                <span className="soft num" style={{ textAlign: "right", fontSize: 13 }}>{r[4]}</span>
              </div>
            ))}
          </div>
        </div>
      </div>
      <aside className="card" aria-label="Cost calculator" style={{ flex: "1 1 300px", maxWidth: 380, alignSelf: "flex-start", display: "flex", flexDirection: "column", gap: 22, padding: 28, borderRadius: 24 }}>
        <span style={{ fontSize: 16 }}>Calculator</span>
        <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          <span className="muted" style={{ fontSize: 12 }}>Voice</span>
          <div role="radiogroup" aria-label="Voice" style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
            {VOICES.map(([v], i) => <button key={v} type="button" role="radio" aria-checked={i === voice} className={`pill ${i === voice ? "on" : ""}`} onClick={() => setVoice(i)}>{v}</button>)}
          </div>
        </div>
        <label className="muted" style={{ display: "flex", flexDirection: "column", gap: 8, fontSize: 12 }}>
          <span style={{ display: "flex", justifyContent: "space-between" }}>Minutes per call<span style={{ color: "var(--text)" }}>{mins} min</span></span>
          <input type="range" min="0.5" max="5" step="0.5" value={mins} onChange={(e) => setMins(+e.target.value)} style={{ accentColor: "var(--text)" }} />
        </label>
        <label className="muted" style={{ display: "flex", flexDirection: "column", gap: 8, fontSize: 12 }}>
          <span style={{ display: "flex", justifyContent: "space-between" }}>Calls per month<span style={{ color: "var(--text)" }}>{calls.toLocaleString("en-IN")}</span></span>
          <input type="range" min="1000" max="500000" step="1000" value={calls} onChange={(e) => setCalls(+e.target.value)} style={{ accentColor: "var(--text)" }} />
        </label>
        <div style={{ display: "flex", flexDirection: "column", gap: 4, paddingTop: 18, borderTop: "1px solid var(--line)" }}>
          <span className="muted" style={{ fontSize: 12 }}>Per call</span><span className="num" style={{ fontSize: 34 }}>₹{perCall.toFixed(2)}</span>
        </div>
        <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
          <span className="muted" style={{ fontSize: 12 }}>Per month</span><span className="num" style={{ fontSize: 34 }}>{inr(perCall * calls)}</span>
        </div>
        <span className="dim" style={{ fontSize: 12, lineHeight: 1.55 }}>Sarvam ears and Gemma 4 brain. Call shape from real calls: 6 replies of 90 characters a minute. Telephony not included.</span>
      </aside>
    </div>
  );
}
