"use client";
// Dashboard: every call saved on the server plus this session's unsaved calls; playback with a
// stereo waveform (caller blue, bot green), and each turn's transcript with its ears/brain/voice
// timings and cost.
import { useEffect, useMemo, useRef, useState } from "react";
import { deleteCall, getTurns, listCalls, recordingUrl } from "@/lib/calls";

const fmtDate = (d) => new Date(d).toLocaleString("en-IN", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
const fmtDur = (s) => (s == null ? "—" : `${Math.floor(s / 60)}:${String(Math.round(s % 60)).padStart(2, "0")}`);
const inr = (v) => (v == null ? "—" : `₹${Number(v).toFixed(2)}`);
const fileStamp = (c) => new Date(c.created_at || c.createdAt || Date.now()).toISOString().slice(0, 16).replace(/[T:]/g, "-");
const audioHref = (c) => `/api/calls/${c.id}/recording`;
const excelHref = (c) => `/api/calls/${c.id}/report`;
const canAudio = (c) => !c.local && c.has_recording;
const canExcel = (c) => !c.local && !!c.id;
const DlIcon = ({ kind }) => (
  <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" aria-hidden="true">
    {kind === "audio" ? <path d="M3 10v4M7 7v10M11 4v16M15 8v8M19 11v2" /> : <><rect x="4" y="3" width="16" height="18" rx="2" /><path d="M8 8h8M8 12h8M8 16h5" /></>}
  </svg>
);
const modeLabel = (c) => (c.mode === "incoming" ? `Incoming${c.caller ? ` from ${c.caller}` : ""}` : c.mode === "phone" ? "Phone" : "Browser");
const OUTCOME_COLOR = { interested: "var(--green)", details_sent: "var(--green)", callback: "var(--yellow)", not_interested: "var(--red)" };

function Waveform({ src }) {
  const [peaks, setPeaks] = useState(null);
  const [pos, setPos] = useState(0);
  const [dur, setDur] = useState(0);
  const [playing, setPlaying] = useState(false);
  const audio = useRef(null);
  useEffect(() => {
    setPeaks(null); setPos(0); setPlaying(false);
    if (!src) return;
    let cancelled = false;
    (async () => {
      try {
        const buf = await (await fetch(src)).arrayBuffer();
        const ctx = new (window.AudioContext || window.webkitAudioContext)();
        const audioBuf = await ctx.decodeAudioData(buf);
        ctx.close();
        const N = 140, out = [];
        for (let ch = 0; ch < Math.min(2, audioBuf.numberOfChannels); ch++) {
          const d = audioBuf.getChannelData(ch), step = Math.floor(d.length / N), row = [];
          for (let i = 0; i < N; i++) {
            let m = 0;
            for (let j = i * step; j < (i + 1) * step; j += 16) m = Math.max(m, Math.abs(d[j]));
            row.push(m);
          }
          out.push(row);
        }
        if (!cancelled) setPeaks(out);
      } catch {
        if (!cancelled) setPeaks([]);
      }
    })();
    return () => { cancelled = true; };
  }, [src]);
  if (!src) return <span className="dim" style={{ fontSize: 13 }}>No recording for this call.</span>;
  const frac = dur ? pos / dur : 0;
  const toggle = () => { const a = audio.current; if (!a) return; if (a.paused) a.play(); else a.pause(); };
  const seek = (e) => {
    const r = e.currentTarget.getBoundingClientRect();
    if (audio.current && dur) audio.current.currentTime = ((e.clientX - r.left) / r.width) * dur;
  };
  const rows = peaks && peaks.length ? peaks : null;
  return (
    <div style={{ display: "flex", alignItems: "center", gap: 16 }}>
      <audio ref={audio} src={src} preload="metadata" onTimeUpdate={(e) => setPos(e.target.currentTime)}
        onLoadedMetadata={(e) => setDur(e.target.duration)} onPlay={() => setPlaying(true)} onPause={() => setPlaying(false)} onEnded={() => setPlaying(false)} />
      <button type="button" onClick={toggle} aria-label={playing ? "Pause recording" : "Play recording"}
        style={{ width: 46, height: 46, flex: "none", borderRadius: "50%", border: 0, background: "var(--text)", color: "var(--bg)", display: "flex", alignItems: "center", justifyContent: "center" }}>
        <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">{playing ? <><rect x="6" y="5" width="4" height="14" rx="1" /><rect x="14" y="5" width="4" height="14" rx="1" /></> : <path d="M8 5v14l11-7z" />}</svg>
      </button>
      <div role="slider" aria-label="Seek" aria-valuemin={0} aria-valuemax={Math.round(dur)} aria-valuenow={Math.round(pos)} tabIndex={0}
        onClick={seek} onKeyDown={(e) => { if (audio.current && (e.key === "ArrowRight" || e.key === "ArrowLeft")) audio.current.currentTime += e.key === "ArrowRight" ? 5 : -5; }}
        style={{ flex: 1, minWidth: 0, cursor: "pointer", display: "flex", flexDirection: "column", gap: 4 }}>
        {rows ? rows.map((row, ch) => (
          <div key={ch} style={{ height: 22, display: "flex", alignItems: ch === 0 ? "flex-end" : "flex-start", gap: 1 }}>
            {row.map((v, i) => (
              <span key={i} style={{ flex: 1, borderRadius: 1, height: `${2 + Math.min(1, v * 1.6) * 20}px`,
                background: ch === 0 ? (i / row.length <= frac ? "var(--blue)" : "rgba(91,141,239,.3)") : (i / row.length <= frac ? "var(--green)" : "rgba(76,195,138,.3)") }} />
            ))}
          </div>
        )) : <span className="dim" style={{ fontSize: 13 }}>{peaks ? "Waveform unavailable" : "Loading recording…"}</span>}
      </div>
      <span className="soft num" style={{ width: 96, textAlign: "right", fontSize: 13 }}>{fmtDur(pos)} / {fmtDur(dur)}</span>
    </div>
  );
}

export default function DashboardTab({ localCalls, refresh, active }) {
  const [calls, setCalls] = useState([]);
  const [loadError, setLoadError] = useState("");
  const [selected, setSelected] = useState(null);
  const [turns, setTurns] = useState([]);
  const [src, setSrc] = useState(null);

  useEffect(() => {
    if (!active) return;
    listCalls().then((c) => { setCalls(c); setLoadError(""); }).catch((e) => setLoadError(e.message || String(e)));
  }, [refresh, active]);

  const all = useMemo(() => [
    ...localCalls.map((c) => ({ ...c, local: true })),
    ...calls,
  ], [localCalls, calls]);

  useEffect(() => {
    if (!selected && all.length) setSelected(all[0]);
  }, [all, selected]);

  useEffect(() => {
    let urlToRevoke = null;
    setTurns([]); setSrc(null);
    if (!selected) return;
    if (selected.local) {
      setTurns(selected.turns || []);
      if (selected.blob) { urlToRevoke = URL.createObjectURL(selected.blob); setSrc(urlToRevoke); }
    } else {
      getTurns(selected.id).then(setTurns).catch(() => setTurns([]));
      if (selected.has_recording) setSrc(recordingUrl(selected.id));
    }
    return () => { if (urlToRevoke) URL.revokeObjectURL(urlToRevoke); };
  }, [selected]);

  const stats = useMemo(() => {
    const saved = all.filter((c) => c.duration_s);
    const mins = saved.reduce((s, c) => s + c.duration_s / 60, 0);
    const spend = all.reduce((s, c) => s + Number(c.cost_inr ?? c.cost ?? 0), 0);
    const waits = all.map((c) => c.median_latency_ms ?? c.median).filter((v) => v != null).sort((a, b) => a - b);
    return {
      count: all.length, perMin: mins > 0 ? spend / mins : null, spend,
      wait: waits.length ? waits[Math.floor(waits.length / 2)] / 1000 : null,
    };
  }, [all]);

  const [confirming, setConfirming] = useState(false);
  useEffect(() => setConfirming(false), [selected]);
  async function remove(c) {
    if (c.local) return;
    if (!confirming) { setConfirming(true); return; } // second click deletes
    await deleteCall(c);
    setSelected(null);
    setCalls((prev) => prev.filter((x) => x.id !== c.id));
  }

  const maxMs = Math.max(1, ...turns.map((t) => Math.max(t.stt_ms || 0, t.llm_ms || 0, t.tts_ms || 0)));
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 24 }}>
      <div className="page-head" style={{ marginBottom: 0 }}>
        <h1 className="page-title">Dashboard</h1>
        <span className="muted" style={{ fontSize: 13 }}>Saved on the server</span>
      </div>

      <div className="grid4">
        {[["Calls", stats.count], ["AI cost per minute", stats.perMin != null ? inr(stats.perMin) : "—"], ["Median wait", stats.wait != null ? `${stats.wait.toFixed(2)} s` : "—"], ["AI spend", inr(stats.spend)]].map(([l, v]) => (
          <div key={l} className="card" style={{ display: "flex", flexDirection: "column", gap: 6, padding: "18px 20px", background: "transparent" }}>
            <span className="muted" style={{ fontSize: 12 }}>{l}</span><span className="num" style={{ fontSize: 30 }}>{v}</span>
          </div>
        ))}
      </div>

      <div style={{ display: "flex", gap: 24, flexWrap: "wrap", alignItems: "flex-start" }}>
        <div style={{ flex: "1 1 340px", maxWidth: 420, display: "flex", flexDirection: "column", gap: 24 }}>
          <section aria-labelledby="calls-h" style={{ display: "flex", flexDirection: "column" }}>
            <span id="calls-h" className="label" style={{ paddingBottom: 10 }}>Calls</span>
            {loadError && <span className="error-line">{loadError}</span>}
            {!all.length && <span className="dim" style={{ fontSize: 13 }}>No calls yet. Make one on the Voicebot tab.</span>}
            {all.map((c) => (
              <div key={c.id || c.startedKey} style={{ display: "flex", alignItems: "center", gap: 6, paddingRight: 10, borderRadius: 12,
                background: selected === c || (selected && c.id && selected.id === c.id) ? "var(--raised)" : "transparent" }}>
              <button type="button" onClick={() => setSelected(c)}
                style={{ flex: 1, minWidth: 0, display: "flex", justifyContent: "space-between", gap: 12, padding: 14, border: 0, textAlign: "left", color: "var(--text)", background: "transparent" }}>
                <span style={{ display: "flex", flexDirection: "column", gap: 3 }}>
                  <span style={{ fontSize: 14 }}>{fmtDate(c.created_at || c.createdAt)}</span>
                  <span className="muted" style={{ fontSize: 12 }}>{modeLabel(c)} · {fmtDur(c.duration_s)} · {c.turns_count ?? c.turns?.length ?? 0} turns{c.local ? " · not saved" : ""}</span>
                </span>
                <span style={{ display: "flex", flexDirection: "column", alignItems: "flex-end", gap: 3 }}>
                  <span className="num" style={{ fontSize: 13 }}>{inr(c.cost_inr ?? c.cost)}</span>
                  <span style={{ fontSize: 12, color: OUTCOME_COLOR[c.outcome] || "var(--muted)" }}>{c.outcome ? c.outcome.replace(/_/g, " ") : "—"}</span>
                </span>
              </button>
              {canAudio(c) && <a className="icon-dl" href={audioHref(c)} download={`call-${fileStamp(c)}.wav`} title="Download audio" aria-label="Download audio"><DlIcon kind="audio" /></a>}
              {canExcel(c) && <a className="icon-dl" href={excelHref(c)} download={`call-${fileStamp(c)}.xlsx`} title="Download Excel report" aria-label="Download Excel report"><DlIcon kind="excel" /></a>}
              </div>
            ))}
          </section>
        </div>

        <section aria-label="Call details" className="card" style={{ flex: "999 1 520px", minWidth: 0, display: "flex", flexDirection: "column", gap: 18, padding: 24, borderRadius: 22 }}>
          {!selected ? <span className="dim">Pick a call to see its recording and turns.</span> : (
            <>
              <div style={{ display: "flex", justifyContent: "space-between", gap: 16, flexWrap: "wrap", alignItems: "baseline" }}>
                <span style={{ fontSize: 17 }}>{fmtDate(selected.created_at || selected.createdAt)} · {modeLabel(selected).toLowerCase()}</span>
                <span className="muted" style={{ fontSize: 13 }}>{[selected.stt, selected.llm, selected.tts].filter(Boolean).join(" · ")}</span>
              </div>
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                {src && <a className="btn small" href={src} download={`call-${fileStamp(selected)}.wav`}><DlIcon kind="audio" />Audio</a>}
                {canExcel(selected) && <a className="btn small" href={excelHref(selected)} download={`call-${fileStamp(selected)}.xlsx`}><DlIcon kind="excel" />Excel</a>}
              </div>
              <Waveform src={src} />
              <div style={{ display: "flex", gap: 22, fontSize: 12, flexWrap: "wrap" }} className="muted">
                <span><span className="status-dot" style={{ background: "var(--blue)", borderRadius: 2 }} />Caller</span>
                <span><span className="status-dot" style={{ background: "var(--green)", borderRadius: 2 }} />Dhinchak Pooja</span>
                <span style={{ marginLeft: "auto" }}>{turns.length} turns · {inr(selected.cost_inr ?? selected.cost)} · median turn {(selected.median_latency_ms ?? selected.median) != null ? `${((selected.median_latency_ms ?? selected.median) / 1000).toFixed(2)} s` : "—"}</span>
              </div>
              {selected.notes?.remarks && (
                <div className="soft" style={{ fontSize: 13, borderLeft: "2px solid var(--yellow)", paddingLeft: 12 }}>
                  {selected.notes.remarks}{selected.notes.callback_at ? ` · Call back ${selected.notes.callback_at}` : ""}
                </div>
              )}
              <div style={{ overflowX: "auto" }}>
                <div style={{ minWidth: 560 }}>
                  <div style={{ display: "grid", gridTemplateColumns: "minmax(0,1fr) 230px 70px", gap: 16, padding: "8px 0 6px", fontSize: 12, borderBottom: "1px solid var(--line)" }} className="muted">
                    <span>Conversation</span><span>Ears · brain · voice (ms)</span><span style={{ textAlign: "right" }}>Cost</span>
                  </div>
                  {turns.map((t, i) => (
                    <div key={i} style={{ display: "grid", gridTemplateColumns: "minmax(0,1fr) 230px 70px", gap: 16, alignItems: "center", padding: "8px 0 14px", borderBottom: "1px solid var(--raised)" }}>
                      <div className="deva" style={{ display: "flex", flexDirection: "column", gap: 5, fontSize: 14, lineHeight: 1.55 }}>
                        <span className="muted">{t.caller}</span><span>{t.bot}</span>
                      </div>
                      <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                        <div style={{ display: "flex", gap: 3, height: 6 }} aria-hidden="true">
                          {[["stt_ms", "var(--blue)"], ["llm_ms", "var(--yellow)"], ["tts_ms", "var(--green)"]].map(([k, c]) => (
                            <span key={k} style={{ borderRadius: 3, background: c, width: `${Math.max(2, ((t[k] || 0) / maxMs) * 70)}px` }} />
                          ))}
                        </div>
                        <span className="muted num" style={{ fontSize: 12 }}>{[t.stt_ms, t.llm_ms, t.tts_ms].map((v) => (v == null ? "—" : Math.round(v))).join(" · ")} → {t.total_ms == null ? "—" : `${Math.round(t.total_ms)} ms`}</span>
                      </div>
                      <span className="num" style={{ textAlign: "right", fontSize: 13 }}>{inr(t.cost_inr)}</span>
                    </div>
                  ))}
                </div>
              </div>
              <span className="dim" style={{ fontSize: 12 }}>Stages overlap, so a turn's total is less than their sum.</span>
              {!selected.local && (
                <button className={confirming ? "btn danger" : "btn"} type="button" style={{ alignSelf: "flex-start" }} onClick={() => remove(selected)}>
                  {confirming ? "Delete for good? The recording is removed too" : "Delete call"}
                </button>
              )}
            </>
          )}
        </section>
      </div>
    </div>
  );
}
