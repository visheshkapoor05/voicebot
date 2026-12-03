"use client";
// Announce: a one-way message. Type a script, pick a voice, get audio to play or download.
// Uses POST /api/tts-only; nothing is saved.
import { useRef, useState } from "react";
import { useStored } from "@/lib/store";

const VOICES = {
  sarvam: {
    label: "Bulbul", note: "Sarvam, Hindi and Hinglish",
    list: [
      ["shubh_enhi_ads", "Shubh · male, Hindi-English, ads"],
      ["shubh_enhi_companion", "Shubh · male, Hindi-English, companion"],
      ["simran_enhi_customer", "Simran · female, Hindi-English, customer"],
      ["simran_enhi_companion", "Simran · female, Hindi-English, companion"],
      ["ishita_enhi_customer", "Ishita · female, Hindi-English, customer"],
      ["aayan_hi_conversational", "Aayan · male, Hindi, conversational"],
      ["kavya_hi_conversational", "Kavya · female, Hindi, conversational"],
      ["ritu_hi_conversation", "Ritu · female, Hindi, conversational"],
    ],
  },
  elevenlabs: {
    label: "ElevenLabs", note: "Flash v2.5",
    list: [
      ["3ASzHLgF5ivYU8p8b79n", "Tara · warm, responsive assistant"],
      ["0c7l9Fb7faXcnYj2TAQG", "Tara · quick-resolve customer care"],
      ["NYlwgKQbTM74xpk4naVh", "Tara · numbers trained customer care"],
      ["ni6cdqyS9wBvic5LPA7M", "Tara · warm and aggressive"],
      ["EXAVITQu4vr4xnSDxMaL", "Sarah · premade"],
      ["hpp4J3VqNfWAUOO0d1Us", "Bella · premade"],
    ],
  },
};
const DEFAULTS = { text: "", provider: "sarvam", voice: { sarvam: "shubh_enhi_ads", elevenlabs: "3ASzHLgF5ivYU8p8b79n" } };
const inr = (v) => (v == null ? "—" : `₹${Number(v).toFixed(2)}`);

export default function AnnounceTab() {
  const [s, setS] = useStored("vb.announce", DEFAULTS);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [out, setOut] = useState(null); // { url, chars, seconds, ms, cost }
  const audio = useRef(null);
  const provider = VOICES[s.provider] ? s.provider : "sarvam";
  const voice = (s.voice || DEFAULTS.voice)[provider] || DEFAULTS.voice[provider];

  async function generate() {
    const text = (s.text || "").trim();
    if (!text) { setError("Write the script first."); return; }
    setBusy(true); setError("");
    try {
      const r = await fetch("/api/tts-only", {
        method: "POST", headers: { "content-type": "application/json" },
        body: JSON.stringify({ text, tts_provider: provider, tts_voice: voice }),
      });
      if (!r.ok) {
        const j = await r.json().catch(() => null);
        throw new Error(j?.detail || `HTTP ${r.status}`);
      }
      const j = await r.json();
      const tts = j.metrics?.tts || {};
      setOut({
        url: `data:audio/wav;base64,${j.audio_base64}`, chars: tts.input_chars ?? text.length,
        seconds: tts.output_audio_seconds, ms: tts.latency_ms, cost: tts.cost_inr,
      });
      setTimeout(() => audio.current?.play().catch(() => {}), 100);
    } catch (e) {
      setError(String(e.message || e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 26, maxWidth: 760 }}>
      <div className="page-head" style={{ marginBottom: 0, flexDirection: "column", alignItems: "flex-start", gap: 6 }}>
        <h1 className="page-title">Announce</h1>
        <span className="muted">Turn a script into a spoken message to play or download. One way: no conversation.</span>
      </div>
      <section style={{ display: "flex", flexDirection: "column", gap: 10 }}>
        <label className="label" htmlFor="script">Script</label>
        <textarea id="script" className="field deva" rows={7} value={s.text} onChange={(e) => setS({ text: e.target.value })}
          placeholder="नमस्ते! हम आपके लिए एक ख़ास ऑफ़र लाए हैं। आपकी अगली शॉपिंग पर 20% की छूट मिलेगी।" />
        <span className="dim" style={{ fontSize: 12 }}>{(s.text || "").length} characters</span>
      </section>
      <section style={{ display: "flex", flexDirection: "column", gap: 14 }}>
        <span className="label">Voice</span>
        <div role="radiogroup" aria-label="Voice provider" style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
          {Object.entries(VOICES).map(([id, v]) => (
            <button key={id} type="button" role="radio" aria-checked={provider === id} title={v.note}
              className={`pill ${provider === id ? "on" : ""}`} onClick={() => setS({ provider: id })}>{v.label}</button>
          ))}
        </div>
        <select className="field" aria-label="Speaker" style={{ maxWidth: 420 }} value={voice}
          onChange={(e) => setS({ voice: { ...(s.voice || DEFAULTS.voice), [provider]: e.target.value } })}>
          {VOICES[provider].list.map(([id, name]) => <option key={id} value={id}>{name}</option>)}
        </select>
      </section>
      <div style={{ display: "flex", alignItems: "center", gap: 14, flexWrap: "wrap" }}>
        <button type="button" className="btn primary big" onClick={generate} disabled={busy}>{busy ? "Generating…" : "Generate audio"}</button>
        {error && <span className="error-line">{error}</span>}
      </div>
      {out && (
        <section className="card" style={{ display: "flex", flexDirection: "column", gap: 14, padding: 22 }} aria-label="Generated audio">
          <audio ref={audio} src={out.url} controls style={{ width: "100%" }} />
          <div className="muted num" style={{ display: "flex", gap: 22, flexWrap: "wrap", fontSize: 13 }}>
            <span>{out.chars} characters</span>
            {out.seconds != null && <span>{out.seconds} s of audio</span>}
            {out.ms != null && <span>made in {(out.ms / 1000).toFixed(2)} s</span>}
            <span>{inr(out.cost)}</span>
          </div>
          <a className="btn" style={{ alignSelf: "flex-start", textDecoration: "none" }} href={out.url} download="announcement.wav">Download WAV</a>
        </section>
      )}
    </div>
  );
}
