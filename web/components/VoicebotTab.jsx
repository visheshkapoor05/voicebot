"use client";
// Voicebot: set up the agent, then call in the browser or on a phone. The call itself runs on the
// shared audio engine (public/engine) against the Python backend; this component drives it,
// collects the turns, and at the end flies the orb to the Dashboard while the call is saved.
import { useEffect, useMemo, useRef, useState } from "react";
import Orb from "./Orb";
import { AGENTS, AMBIENCES, BEHAVIOURS, STAGES, TONES } from "@/lib/data";
import { configureEngine, engine, engineReady, toLevel } from "@/lib/engine";
import { saveCall, summarise } from "@/lib/calls";

export const DEFAULT_AGENT = {
  agentId: "birthday",
  prompt: AGENTS[0].prompt,
  stt: "sarvam", llm: "gemma4", tts: "sarvam",
  mode: "browser", dial: "iphone",
  b: { fillers: true, interrupt: true, casual: true, numbers: true, callback: true, offtopic: true },
  env: { tone: null, amb: null, level: 65 },
};

const STATUS = { speaking: "Dhinchak Pooja is speaking", listening: "Listening", processing: "Thinking" };
const clock = (s) => `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(Math.floor(s % 60)).padStart(2, "0")}`;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function reachable(backend) {
  try {
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), 3500);
    const r = await fetch(`${backend.replace(/\/$/, "")}/api/health`, { signal: ctl.signal });
    clearTimeout(timer);
    return r.ok;
  } catch {
    return false;
  }
}

function pick(stageKey, id) {
  const stage = STAGES.find((s) => s.key === stageKey);
  return stage.options.find((o) => o.id === id) || stage.options[0];
}

export default function VoicebotTab({ agent, setAgent, settings, dashIcon, onSaved, onLocalCall, onSavedDot, goTo }) {
  const [view, setView] = useState("setup"); // setup | call
  const [phase, setPhase] = useState("idle"); // connecting | ringing | live | ending | saved | failed
  const [status, setStatus] = useState("");
  const [lines, setLines] = useState({ caller: "", bot: "" });
  const [elapsed, setElapsed] = useState(0);
  const [error, setError] = useState("");
  const [saveNote, setSaveNote] = useState("");
  const orb = useRef(null);
  const phaseRef = useRef("idle");
  const call = useRef(null); // { mode, turns, startedAt, liveAt, endedAt }
  const setP = (p) => { phaseRef.current = p; setPhase(p); };

  const env = { ...DEFAULT_AGENT.env, ...(agent.env || {}) };
  const setEnv = (patch) => setAgent({ env: { ...env, ...patch } });
  const [incoming, setIncoming] = useState(null); // GET /api/phone/incoming
  const [incomingNote, setIncomingNote] = useState("");
  const ears = pick("stt", agent.stt), brain = pick("llm", agent.llm), voice = pick("tts", agent.tts);
  const estimate = useMemo(() => ({
    wait: (ears.lat + brain.lat + voice.lat + 159) / 1000,
    cost: ears.cost + brain.cost + voice.cost,
  }), [ears, brain, voice]);

  // Incoming calls: is the listener up, and which agent answers. Refreshed while the setup screen is open.
  useEffect(() => {
    if (view !== "setup") return;
    let stop = false;
    const load = () => fetch("/api/phone/incoming", { cache: "no-store" }).then((r) => (r.ok ? r.json() : null)).then((j) => { if (!stop) setIncoming(j); }).catch(() => { if (!stop) setIncoming(null); });
    load();
    const id = setInterval(load, 10000);
    return () => { stop = true; clearInterval(id); };
  }, [view]);

  async function saveIncoming() {
    setIncomingNote("Saving…");
    const b = agent.b;
    try {
      const r = await fetch("/api/phone/incoming-profile", {
        method: "POST", headers: { "content-type": "application/json" },
        body: JSON.stringify({
          system_prompt: agent.prompt, llm_provider: agent.llm, tts_provider: agent.tts, stt_provider: agent.stt,
          tts_voice: voice.voice || null, speculative_llm: false, casual_speech: b.casual, numbers_in_english: b.numbers,
          callback_booking: b.callback, off_topic_handling: b.offtopic, filler_sounds: b.fillers, filler_voice: voice.filler,
          mic_gate: agent.stt === "sarvam", natural_interrupt: b.interrupt, voice_tone: env.tone,
          ambience: env.amb ? { sound: env.amb, level: env.level } : null, defaults: { name: "" },
        }),
      });
      if (!r.ok) throw new Error(`${r.status}`);
      setIncomingNote("Saved. The next incoming call is answered by this agent.");
      fetch("/api/phone/incoming", { cache: "no-store" }).then((x) => x.json()).then(setIncoming).catch(() => {});
    } catch (e) {
      setIncomingNote(`Could not save (${e.message || e}).`);
    }
  }

  useEffect(() => {
    if (phase !== "live") return;
    const id = setInterval(() => setElapsed((Date.now() - call.current.liveAt) / 1000), 500);
    return () => clearInterval(id);
  }, [phase]);

  const getLevel = () => {
    if (phaseRef.current === "ringing") {
      const r = (performance.now() / 1000) % 2;
      return r < 0.35 || (r > 0.5 && r < 0.85) ? 0.22 : 0.04;
    }
    if (phaseRef.current !== "live") return 0.06;
    const eng = engine(call.current?.mode === "phone" ? "PhoneCall" : "PipelineStream");
    if (!eng || !eng.levels) return 0.1;
    const { mic, bot } = eng.levels();
    return toLevel(Math.max(mic ?? -100, bot ?? -100));
  };

  async function start() {
    setError(""); setSaveNote(""); setLines({ caller: "", bot: "" }); setElapsed(0);
    // must happen inside the click, before any await, so the browser allows the room sound to play
    if (agent.mode === "browser" && env.amb) { try { engine("Ambience")?.prime(); } catch {} }
    if (!engineReady()) { setError("The audio engine is still loading. Try again in a second."); return; }
    if (!(await reachable(settings.backend))) {
      setError(`Can't reach the voicebot server. Check that it is running and try again.`);
      return;
    }
    configureEngine(settings.backend, settings.keys);
    call.current = { mode: agent.mode, turns: [], startedAt: Date.now(), liveAt: null, endedAt: null };
    orb.current?.reset();
    setView("call");
    setP(agent.mode === "phone" ? "ringing" : "connecting");
    setStatus(agent.mode === "phone" ? `Calling ${agent.dial}…` : "Connecting");

    const options = {
      systemPrompt: agent.prompt, llmProvider: agent.llm, ttsProvider: agent.tts, sttProvider: agent.stt,
      ttsVoice: voice.voice || null, ttsModel: null, speculativeLlm: false,
      fillerSounds: agent.b.fillers, fillerVoice: voice.filler, micGate: agent.stt === "sarvam",
      naturalInterrupt: agent.b.interrupt, casualSpeech: agent.b.casual, numbersInEnglish: agent.b.numbers,
      callbackBooking: agent.b.callback, offTopicHandling: agent.b.offtopic, voiceTone: env.tone,
      ambience: env.amb ? { sound: env.amb, level: env.level } : null, // phone calls: mixed in by the server
    };
    const callbacks = {
      onStatus(kind, text) {
        if (kind === "error") {
          if (phaseRef.current === "live") setStatus(text);
          else { setError(text.replace(/^Error: /, "")); setP("failed"); stopEngine(); }
          return;
        }
        if (phaseRef.current === "ringing" && /ringing/i.test(text)) setStatus("Ringing…");
        const nowLive = (agent.mode === "phone" && /connected/i.test(text)) || (agent.mode === "browser" && kind === "listening");
        if (nowLive && (phaseRef.current === "connecting" || phaseRef.current === "ringing")) {
          call.current.liveAt = Date.now();
          setP("live");
          if (agent.mode === "browser" && env.amb) { try { engine("Ambience")?.start(env.amb, env.level)?.catch(() => {}); } catch {} }
        }
        if (phaseRef.current === "live" && STATUS[kind]) setStatus(STATUS[kind]);
      },
      onTranscriptStart(text) {
        const turn = { caller: text, bot: "" };
        call.current.turns.push(turn);
        setLines({ caller: text, bot: "" });
        return { appendBotText(t) { turn.bot += t; setLines({ caller: turn.caller, bot: turn.bot }); } };
      },
      onTurnComplete(data, card) {
        const turns = call.current.turns;
        const turn = turns[turns.length - 1] || {};
        turn.stt_ms = data?.stt?.latency_ms ?? null;
        turn.llm_ms = data?.llm?.latency_ms ?? null;
        turn.tts_ms = data?.tts?.latency_ms ?? null;
        turn.total_ms = data?.total_latency_ms ?? null;
        turn.cost_inr = data?.total_cost_inr ?? null;
        turn.metrics = data;
      },
      onEnded({ connected, reason }) {
        if (phaseRef.current === "live") end(); // they hung up
        else if (phaseRef.current === "ringing") { setError(reason || "The call didn't connect."); setP("failed"); }
      },
    };
    try {
      if (agent.mode === "phone") {
        await engine("PhoneCall").start({ ...options, dial: agent.dial, callbacks });
      } else {
        engine("CallRecorder").start();
        await engine("PipelineStream").start({ ...options, callbacks });
      }
    } catch (e) {
      setError(e.message || String(e)); setP("failed"); return;
    }
    setTimeout(() => {
      if (phaseRef.current === "connecting") {
        setError("The call didn't start. Check the microphone permission and that the backend is running.");
        setP("failed"); stopEngine();
      }
    }, 15000);
  }

  function stopEngine() {
    try { engine("Ambience")?.stop(); } catch {}
    try {
      if (call.current?.mode === "phone") engine("PhoneCall").stop();
      else engine("PipelineStream").stop();
    } catch {}
  }

  async function recording() {
    if (call.current.mode === "browser") {
      const rec = engine("CallRecorder");
      return rec && rec.hasAudio() ? rec.buildWavBlob() : null;
    }
    const url = engine("PhoneCall").recordingUrl();
    if (!url) return null;
    for (let i = 0; i < 6; i++) {
      await sleep(1200);
      try { const r = await fetch(url); if (r.ok) return await r.blob(); } catch {}
    }
    return null;
  }

  async function notesFor(turns) {
    if (!agent.b.callback || !turns.length) return null;
    try {
      const r = await fetch("/api/call-notes", {
        method: "POST", headers: { "content-type": "application/json" },
        body: JSON.stringify({
          turns: turns.map((t) => ({ transcript: t.caller, reply_text: t.bot })), llm_provider: agent.llm,
          started_at: new Date(call.current.startedAt).toISOString(), mode: call.current.mode,
        }),
      });
      return r.ok ? await r.json() : null;
    } catch {
      return null;
    }
  }

  async function finalize() {
    const c = call.current;
    const turns = c.turns.filter((t) => t.caller || t.bot);
    const [blob, notesResp] = await Promise.all([recording(), notesFor(turns)]);
    const notes = notesResp ? {
      outcome: notesResp.outcome, callback_requested: notesResp.callback_requested, callback_at: notesResp.callback_at,
      callback_said: notesResp.callback_said, remarks: notesResp.remarks,
    } : null;
    const record = {
      mode: c.mode, agent: AGENTS.find((a) => a.id === agent.agentId)?.title || "Custom agent",
      stt: ears.label, llm: brain.label, tts: voice.label, voice: voice.label,
      duration_s: Math.round(((c.endedAt || Date.now()) - (c.liveAt || c.startedAt)) / 100) / 10,
      outcome: notes?.outcome || null, notes,
    };
    try {
      await saveCall({ call: record, turns, blob });
      onSaved();
      return "saved";
    } catch (e) {
      onLocalCall({ ...record, turns, blob, ...summarise(turns) });
      return `not-saved:${e.message || e}`;
    }
  }

  async function end() {
    if (phaseRef.current !== "live") { stopEngine(); setP("idle"); setView("setup"); return; }
    setP("ending");
    call.current.endedAt = Date.now();
    stopEngine();
    const saving = finalize();
    await orb.current?.fly(dashIcon.current);
    onSavedDot();
    setP("saved");
    const result = await saving;
    setSaveNote(result === "saved" ? "Recording, transcript, cost and latency for every turn are in your Dashboard."
      : `Kept for this session; saving failed (${result.slice(10)}).`);
  }

  const setB = (k) => setAgent({ b: { ...agent.b, [k]: !agent.b[k] } });
  const textFade = phase === "ending" ? 0 : 1;

  if (view === "call") {
    return (
      <div style={{ flex: 1, display: "flex", flexDirection: "column", minHeight: "calc(100vh - 64px)" }}>
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
          <span className="chip"><span className="status-dot" style={{ margin: 0, background: phase === "live" ? "var(--green)" : phase === "saved" || phase === "ending" ? "var(--dim)" : phase === "failed" ? "var(--red)" : "var(--yellow)" }} />
            {phase === "saved" || phase === "ending" ? `Call ended · ${clock(elapsed)}` : agent.mode === "phone" ? `Calling ${agent.dial} · Asterisk` : "Your microphone · this browser"}</span>
          <span className="chip">{ears.label.split(" ")[0]} · {brain.label} · {voice.label}</span>
        </div>
        <div style={{ flex: 1, display: "flex", flexDirection: "column", alignItems: "center", justifyContent: "center", gap: 24, padding: "24px 0" }}>
          <div style={{ opacity: phase === "saved" ? 0 : 1 }}><Orb ref={orb} getLevel={getLevel} /></div>
          {phase !== "saved" && phase !== "failed" && (
            <div style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: 6, opacity: textFade, transition: "opacity .4s" }}>
              <span style={{ fontSize: 15 }}>{phase === "live" ? status : status || "Connecting"}</span>
              <span className="muted num" style={{ fontSize: 13 }}>{phase === "live" || phase === "ending" ? clock(elapsed) : agent.mode === "phone" ? "via Asterisk" : "allow the microphone when asked"}</span>
            </div>
          )}
          {(phase === "live" || phase === "ending") && (
            <div className="deva" style={{ maxWidth: 640, textAlign: "center", display: "flex", flexDirection: "column", gap: 8, fontSize: 15, lineHeight: 1.6, opacity: textFade, transition: "opacity .4s", minHeight: 56 }}>
              <span className="muted">{lines.caller}</span>
              <span>{lines.bot}</span>
            </div>
          )}
          {phase === "saved" && (
            <div style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: 10, textAlign: "center" }}>
              <span style={{ fontSize: 18 }}>Call saved</span>
              <span className="muted" style={{ fontSize: 13, maxWidth: 460 }}>{saveNote || "Saving…"}</span>
              <div style={{ display: "flex", gap: 10, marginTop: 8 }}>
                <button className="btn" type="button" onClick={() => goTo("dashboard")}>Open Dashboard</button>
                <button className="btn primary" type="button" onClick={() => { setP("idle"); setView("setup"); }}>Back to setup</button>
              </div>
            </div>
          )}
          {phase === "failed" && (
            <div style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: 12, textAlign: "center", maxWidth: 520 }}>
              <span className="error-line">{error}</span>
              <button className="btn" type="button" onClick={() => { setP("idle"); setView("setup"); }}>Back to setup</button>
            </div>
          )}
        </div>
        {phase !== "saved" && phase !== "failed" && (
          <div style={{ display: "flex", justifyContent: "center", gap: 16, opacity: phase === "ending" ? 0 : 1, transition: "opacity .3s" }}>
            <button className="btn danger big" type="button" onClick={end} disabled={phase === "ending"}>
              {phase === "live" ? "End call" : "Cancel"}
            </button>
          </div>
        )}
      </div>
    );
  }

  return (
    <div style={{ display: "flex", gap: 36, flexWrap: "wrap" }}>
      <div style={{ flex: "999 1 520px", minWidth: 0, display: "flex", flexDirection: "column", gap: 26 }}>
        <div className="page-head" style={{ marginBottom: 0 }}>
          <h1 className="page-title">Voicebot</h1>
          <button className="btn" type="button" onClick={() => goTo("samples")}>Load a sample agent</button>
        </div>
        <section style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          <label className="label" htmlFor="prompt">What she says</label>
          <textarea id="prompt" className="field deva" rows={8} value={agent.prompt}
            onChange={(e) => setAgent({ prompt: e.target.value, agentId: "custom" })} />
        </section>
        <section style={{ display: "flex", flexDirection: "column", gap: 14 }}>
          <span className="label">Stack</span>
          {STAGES.map((st) => (
            <div key={st.key} style={{ display: "flex", alignItems: "center", gap: 14, flexWrap: "wrap" }}>
              <span style={{ width: 64, flex: "none", display: "flex", alignItems: "center", gap: 8 }} className="soft">
                <span className="status-dot" style={{ margin: 0, background: st.dot }} />{st.name}
              </span>
              <div role="radiogroup" aria-label={st.name} style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                {st.options.map((o) => (
                  <button key={o.id} type="button" role="radio" aria-checked={agent[st.key] === o.id} title={o.note || ""}
                    className={`pill ${agent[st.key] === o.id ? "on" : ""}`} onClick={() => setAgent({ [st.key]: o.id })}>{o.label}</button>
                ))}
              </div>
            </div>
          ))}
        </section>
        <section style={{ display: "flex", flexDirection: "column", gap: 12 }}>
          <span className="label">Behaviour</span>
          <div className="grid2">
            {BEHAVIOURS.map(([k, label, hint]) => (
              <button key={k} type="button" role="switch" aria-checked={!!agent.b[k]} className="switch" onClick={() => setB(k)}>
                <span style={{ display: "flex", flexDirection: "column", gap: 2 }}><span>{label}</span><span className="muted" style={{ fontSize: 12 }}>{hint}</span></span>
                <span className="track" aria-hidden="true"><span className="knob" /></span>
              </button>
            ))}
          </div>
        </section>
        <section style={{ display: "flex", flexDirection: "column", gap: 14 }}>
          <span className="label">Call-centre sound</span>
          <div style={{ display: "flex", alignItems: "center", gap: 14, flexWrap: "wrap" }}>
            <span className="soft" style={{ width: 64, flex: "none" }}>Voice</span>
            <div role="radiogroup" aria-label="Voice tone" style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
              {TONES.map(([id, label, hint]) => (
                <button key={label} type="button" role="radio" aria-checked={env.tone === id} title={hint}
                  className={`pill ${env.tone === id ? "on" : ""}`} onClick={() => setEnv({ tone: id })}>{label}</button>
              ))}
            </div>
          </div>
          <div style={{ display: "flex", alignItems: "center", gap: 14, flexWrap: "wrap" }}>
            <span className="soft" style={{ width: 64, flex: "none" }}>Room</span>
            <div role="radiogroup" aria-label="Background sound" style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
              {AMBIENCES.map(([id, label]) => (
                <button key={label} type="button" role="radio" aria-checked={env.amb === id} className={`pill ${env.amb === id ? "on" : ""}`}
                  onClick={() => setEnv({ amb: id })}>{label}</button>
              ))}
            </div>
          </div>
          {env.amb && (
            <label className="muted" style={{ display: "flex", flexDirection: "column", gap: 8, fontSize: 12, maxWidth: 420 }}>
              <span style={{ display: "flex", justifyContent: "space-between" }}>Room level<span style={{ color: "var(--text)" }}>{env.level}</span></span>
              <input type="range" min="0" max="100" step="1" value={env.level} onChange={(e) => setEnv({ level: +e.target.value })} style={{ accentColor: "var(--text)" }} />
            </label>
          )}
          <span className="dim" style={{ fontSize: 12, lineHeight: 1.55 }}>Makes her sound like an agent on a support floor. In the browser the room sound plays through your speakers, so use headphones or the microphone may hear it. On a phone call the server mixes it into the call. It is not in the saved recording.</span>
        </section>
        <section style={{ display: "flex", flexDirection: "column", gap: 12 }} aria-labelledby="incoming-h">
          <span id="incoming-h" className="label">Incoming calls</span>
          <div className="card" style={{ display: "flex", flexDirection: "column", gap: 12, padding: "16px 20px" }}>
            <span style={{ display: "flex", alignItems: "center", gap: 10, fontSize: 14 }}>
              <span className="status-dot" style={{ margin: 0, background: incoming?.listening ? "var(--green)" : "var(--yellow)" }} />
              {incoming == null ? "Checking…" : incoming.listening ? "Listening for incoming calls" : `Not listening: ${incoming.detail}`}
              {incoming?.calls_now > 0 && <span className="muted" style={{ fontSize: 12 }}>· {incoming.calls_now} on a call now</span>}
            </span>
            {incoming?.profile && (
              <span className="muted" style={{ fontSize: 13 }}>
                Answering with {[["stt", incoming.profile.stt_provider], ["llm", incoming.profile.llm_provider], ["tts", incoming.profile.tts_provider]]
                  .map(([k, id]) => STAGES.find((s) => s.key === k)?.options.find((o) => o.id === id)?.label || id).join(" · ")}
              </span>
            )}
            <div style={{ display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
              <button type="button" className="btn" onClick={saveIncoming}>Use this agent for incoming calls</button>
              <span className="dim" style={{ fontSize: 12 }}>{incomingNote}</span>
            </div>
            <span className="dim" style={{ fontSize: 12, lineHeight: 1.55 }}>Whoever rings the bot's number hears the agent set up on this page when you press the button. Finished calls appear on the Dashboard with the caller's number.</span>
          </div>
        </section>
      </div>

      <aside className="card" style={{ flex: "1 1 320px", maxWidth: 380, display: "flex", flexDirection: "column", alignItems: "center", gap: 20, padding: 28, borderRadius: 24, alignSelf: "flex-start" }}>
        <Orb size={240} calm />
        <span style={{ fontSize: 15 }}>Ready when you are</span>
        <div style={{ width: "100%", display: "flex", flexDirection: "column", gap: 10, fontSize: 13 }}>
          <div style={{ display: "flex", justifyContent: "space-between" }}><span className="muted">Expected wait</span><span className="num">{estimate.wait.toFixed(2)} s in the lab</span></div>
          <div style={{ display: "flex", justifyContent: "space-between" }}><span className="muted">Expected cost</span><span className="num">₹{estimate.cost.toFixed(2)} per minute</span></div>
        </div>
        <div className="seg" role="group" aria-label="Where the call goes">
          <button type="button" className={agent.mode === "phone" ? "on" : ""} onClick={() => setAgent({ mode: "phone" })}>Phone</button>
          <button type="button" className={agent.mode === "browser" ? "on" : ""} onClick={() => setAgent({ mode: "browser" })}>In browser</button>
        </div>
        {agent.mode === "phone" && (
          <label style={{ width: "100%", display: "flex", flexDirection: "column", gap: 6, fontSize: 12 }} className="muted">
            Number or phone-app account
            <input className="field" value={agent.dial} onChange={(e) => setAgent({ dial: e.target.value })} />
            <span className="dim">Needs Asterisk on the backend machine (bash run.sh).</span>
          </label>
        )}
        {error && <span className="error-line" style={{ textAlign: "center" }}>{error}</span>}
        <button className="btn primary big" type="button" style={{ width: "100%" }} onClick={start}>Start call</button>
      </aside>
    </div>
  );
}
