"use strict";

// ============================== Tab switching ==============================
document.querySelectorAll(".tab-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
    btn.classList.add("active");
    document.getElementById("tab-" + btn.dataset.tab).classList.add("active");
  });
});

// ============================== Metrics rendering ==============================
// "Later cost" is only known for stages that carry a cost_after_cutover_inr
// field (currently just TTS, from a documented future price change) -- other
// stages render "–" in that column since no such change is tracked for them.
function laterCostCell(stage) {
  if (stage.cost_after_cutover_inr === undefined) return "–";
  if (Math.abs(stage.cost_after_cutover_inr - stage.cost_inr) < 0.000001) return "–";
  return `₹${stage.cost_after_cutover_inr.toFixed(5)}<div class="cutover-note">from ${stage.cutover_date}</div>`;
}

// Display names for the stage-table "LLM (...)" cell -- falls back to the
// raw provider string for anything not in this map, so new providers never
// render blank, just a little less pretty until added here.
const LLM_PROVIDER_LABELS = {
  sarvam: "Sarvam",
  gemini: "Gemini",
  gemma4: "Gemma 4",
  groq_maverick: "Groq Llama 4 Maverick",
  groq_llama31: "Groq Llama 3.1 8B",
  gnani_evon: "Gnani Evon v3.3",
  cerebras_gptoss: "Cerebras gpt-oss-120b",
  cerebras_qwen: "Cerebras Qwen-3.8 27B",
};

function metricsTableHtml(metrics) {
  const rows = [];
  const laterCostStages = [];
  if (metrics.stt) {
    const s = metrics.stt;
    laterCostStages.push(s);
    const sttLabel = { deepgram: "STT (Deepgram Nova-3)", gnani: "STT (Gnani Prisma)", elevenlabs: "STT (ElevenLabs Scribe)" }[s.provider] || "STT (Saaras)";
    rows.push(`<tr><td>${sttLabel}</td><td class="num">${s.input_audio_seconds ?? "-"}s audio</td><td class="num">${s.output_transcript_chars ?? "-"} chars</td><td class="num">₹${s.cost_inr.toFixed(5)}</td><td class="num">${laterCostCell(s)}</td><td class="num">${s.latency_ms.toFixed(0)} ms</td></tr>`);
  }
  if (metrics.llm) {
    const l = metrics.llm;
    laterCostStages.push(l);
    const llmLabel = LLM_PROVIDER_LABELS[l.provider] || l.provider;
    rows.push(`<tr><td>LLM (${llmLabel})</td><td class="num">${l.input_tokens} tok / ₹${l.input_cost_inr.toFixed(5)}</td><td class="num">${l.output_tokens} tok / ₹${l.output_cost_inr.toFixed(5)}</td><td class="num">₹${l.cost_inr.toFixed(5)}</td><td class="num">${laterCostCell(l)}</td><td class="num">${l.latency_ms.toFixed(0)} ms</td></tr>`);
  }
  if (metrics.tts) {
    const t = metrics.tts;
    laterCostStages.push(t);
    const label = {
      gemini: "TTS (Gemini)",
      gnani: "TTS (Gnani Timbre)",
      speechify: "TTS (Speechify)",
      fonada: "TTS (Fonada Klone V2)",
      elevenlabs: "TTS (ElevenLabs Flash v2.5)",
    }[t.provider] || "TTS (Sarvam Bulbul)";
    const inputCell = t.provider === "gemini"
      ? `${t.input_chars} chars / ${t.input_tokens} tok`
      : `${t.input_chars} chars`;
    rows.push(`<tr><td>${label}</td><td class="num">${inputCell}</td><td class="num">${t.output_audio_seconds ?? "-"}s audio${t.provider === "gemini" ? ` / ${t.output_tokens} tok` : ""}</td><td class="num">₹${t.cost_inr.toFixed(5)}</td><td class="num">${laterCostCell(t)}</td><td class="num">${t.latency_ms.toFixed(0)} ms</td></tr>`);
  }
  if (metrics.live) {
    const v = metrics.live;
    laterCostStages.push(v);
    const inputCell = `${v.input_text_tokens} text tok / ${v.input_audio_tokens} audio tok`;
    const outputCell = `${v.output_audio_tokens} audio tok / ${v.thoughts_tokens} thinking tok`;
    rows.push(`<tr><td>Live (Gemini audio-to-audio)</td><td class="num">${inputCell}</td><td class="num">${outputCell}</td><td class="num">₹${v.cost_inr.toFixed(5)}</td><td class="num">${laterCostCell(v)}</td><td class="num">${v.latency_ms.toFixed(0)} ms</td></tr>`);
  }
  const totalLaterCost = laterCostStages.reduce((sum, s) => sum + (s.cost_after_cutover_inr ?? s.cost_inr), 0);
  const totalLaterCell = Math.abs(totalLaterCost - metrics.total_cost_inr) < 0.000001 ? "–" : `₹${totalLaterCost.toFixed(5)}`;
  rows.push(`<tr class="total-row"><td>Total</td><td></td><td></td><td class="num">₹${metrics.total_cost_inr.toFixed(5)}</td><td class="num">${totalLaterCell}</td><td class="num">${metrics.total_latency_ms.toFixed(0)} ms</td></tr>`);
  return `<table class="metrics-table">
    <thead><tr><th>Stage</th><th>Input</th><th>Output</th><th>Cost</th><th>Later Cost</th><th>Latency</th></tr></thead>
    <tbody>${rows.join("")}</tbody>
  </table>`;
}

// ============================== Tab 2: Announcement bot ==============================
const announceBtn = document.getElementById("generate-btn");
const announceScript = document.getElementById("announcement-script");
const announceError = document.getElementById("announcement-error");
const announceResult = document.getElementById("announcement-result");
const announceAudio = document.getElementById("announcement-audio");
const announceMetrics = document.getElementById("announcement-metrics");

announceBtn.addEventListener("click", async () => {
  const text = announceScript.value.trim();
  announceError.textContent = "";
  if (!text) {
    announceError.textContent = "Enter a script first.";
    return;
  }
  const ttsProvider = document.querySelector('input[name="announcement-tts-provider"]:checked').value;
  const ttsVoice = selectedTtsVoice(ttsProvider, ANNOUNCEMENT_TTS_VOICE_IDS);
  announceBtn.disabled = true;
  announceBtn.textContent = "Generating…";
  try {
    const resp = await fetch("/api/tts-only", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text, tts_provider: ttsProvider, tts_voice: ttsVoice }),
    });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.detail || "TTS request failed");
    const blob = base64ToBlob(data.audio_base64, "audio/wav");
    announceAudio.src = URL.createObjectURL(blob);
    announceResult.classList.remove("hidden");
    announceMetrics.innerHTML = metricsTableHtml(data.metrics);
    announceAudio.play().catch(() => {}); // autoplay may be blocked; controls are visible either way
  } catch (err) {
    announceError.textContent = err.message;
  } finally {
    announceBtn.disabled = false;
    announceBtn.textContent = "Generate & Play";
  }
});

// Shows the matching voice/speaker <select> for whichever TTS provider radio
// is checked, under the given name -- shared pattern for the announcement
// bot and the pipeline conversation bot's TTS pickers. providerMap is
// { providerValue: { selectId, labelId } } for every provider shown under
// that radio group.
function wireTtsVoiceToggle(radioName, providerMap) {
  function sync() {
    const provider = document.querySelector(`input[name="${radioName}"]:checked`).value;
    for (const [p, ids] of Object.entries(providerMap)) {
      const show = p === provider;
      document.getElementById(ids.selectId).classList.toggle("hidden", !show);
      document.getElementById(ids.labelId).classList.toggle("hidden", !show);
    }
  }
  document.querySelectorAll(`input[name="${radioName}"]`).forEach((r) => r.addEventListener("change", sync));
  sync();
}

function selectedTtsVoice(provider, providerMap) {
  return document.getElementById(providerMap[provider].selectId).value;
}

const ANNOUNCEMENT_TTS_VOICE_IDS = {
  sarvam: { selectId: "announcement-tts-voice-sarvam", labelId: "announcement-tts-voice-sarvam-label" },
  gemini: { selectId: "announcement-tts-voice-gemini", labelId: "announcement-tts-voice-gemini-label" },
  gnani: { selectId: "announcement-tts-voice-gnani", labelId: "announcement-tts-voice-gnani-label" },
  elevenlabs: { selectId: "announcement-tts-voice-elevenlabs", labelId: "announcement-tts-voice-elevenlabs-label" },
};
const PIPELINE_TTS_VOICE_IDS = {
  sarvam: { selectId: "pipeline-tts-voice-sarvam", labelId: "pipeline-tts-voice-sarvam-label" },
  gemini: { selectId: "pipeline-tts-voice-gemini", labelId: "pipeline-tts-voice-gemini-label" },
  gnani: { selectId: "pipeline-tts-voice-gnani", labelId: "pipeline-tts-voice-gnani-label" },
  // Speechify is the pipeline (streaming) conversation bot only -- it has no
  // non-streaming REST path wired (_synthesize() in main.py has no
  // "speechify" branch), so it's deliberately absent from
  // ANNOUNCEMENT_TTS_VOICE_IDS above, which only ever uses that REST path.
  speechify: { selectId: "pipeline-tts-voice-speechify", labelId: "pipeline-tts-voice-speechify-label" },
  // Fonada is pipeline-streaming only too, same reason as Speechify above --
  // and its "voice" is a free-text share_id, not a <select>, since there's
  // no public API to list Voice Arena catalog voices (see index.html).
  fonada: { selectId: "pipeline-tts-voice-fonada", labelId: "pipeline-tts-voice-fonada-label" },
  // ElevenLabs: voice picker by voice_id; "" means the server's ELEVENLABS_VOICE_ID.
  elevenlabs: { selectId: "pipeline-tts-voice-elevenlabs", labelId: "pipeline-tts-voice-elevenlabs-label" },
};
// Model picker, not voice -- only Speechify has more than one model
// (simba-3.0 / simba-3.5), both confirmed live to support every hi-IN voice
// equally, so this is a separate dropdown from the voice one above.
const PIPELINE_TTS_MODEL_IDS = {
  speechify: { selectId: "pipeline-tts-model-speechify", labelId: "pipeline-tts-model-speechify-label" },
};
wireTtsVoiceToggle("announcement-tts-provider", ANNOUNCEMENT_TTS_VOICE_IDS);
wireTtsVoiceToggle("tts-provider", PIPELINE_TTS_VOICE_IDS);
wireTtsVoiceToggle("tts-provider", PIPELINE_TTS_MODEL_IDS);

// The STT provider choice (Sarvam vs. Deepgram Nova-3) only makes sense for
// the "Realtime streaming" transport -- REST transport always uses Sarvam's
// batch STT, so the picker stays hidden unless streaming is selected.
const sttProviderRow = document.getElementById("stt-provider-row");
function syncSttProviderRow() {
  const transport = document.querySelector('input[name="pipeline-transport"]:checked').value;
  sttProviderRow.classList.toggle("hidden", transport !== "stream");
  syncCallWhere();
}

// Phone mode (phone-call.js) is for Pipeline + Realtime streaming only: the bot's audio is
// the same stream the browser gets, just carried over a phone call.
function callWhere() {
  const mode = document.querySelector('input[name="bot-mode"]:checked')?.value;
  const transport = document.querySelector('input[name="pipeline-transport"]:checked')?.value;
  if (mode !== "pipeline" || transport !== "stream") return "browser";
  return document.querySelector('input[name="call-where"]:checked')?.value ?? "browser";
}
function syncCallWhere() {
  const mode = document.querySelector('input[name="bot-mode"]:checked')?.value;
  const transport = document.querySelector('input[name="pipeline-transport"]:checked')?.value;
  document.getElementById("call-where-row")?.classList.toggle("hidden", !(mode === "pipeline" && transport === "stream"));
  document.getElementById("phone-fields")?.classList.toggle("hidden", callWhere() !== "phone");
  const btn = document.getElementById("start-btn");
  if (btn) btn.textContent = callWhere() === "phone" ? "Call Phone" : "Start Conversation";
}
document.querySelectorAll('input[name="call-where"]').forEach((r) => r.addEventListener("change", syncCallWhere));
document.querySelectorAll('input[name="bot-mode"]').forEach((r) => r.addEventListener("change", syncCallWhere));
document.getElementById("phone-check-btn")?.addEventListener("click", async () => {
  const out = document.getElementById("phone-check-result");
  const dial = (document.getElementById("phone-dial").value || "PJSIP/iphone").trim();
  const endpoint = dial.split("/")[1]?.split("@")[0] || "iphone";
  out.textContent = " checking…";
  try {
    const s = await PhoneCall.check(endpoint);
    out.textContent = " " + (s.detail || (s.asterisk ? "Asterisk is up." : "Asterisk is not reachable."));
    out.style.color = s.asterisk && s.registered !== false ? "" : "#c0392b";
  } catch (err) {
    out.textContent = " could not ask the server: " + err.message;
  }
});
document.querySelectorAll('input[name="pipeline-transport"]').forEach((radio) => {
  radio.addEventListener("change", syncSttProviderRow);
});
syncSttProviderRow(); // reflect whichever radio is checked on page load (browsers restore form state across refreshes)

// The filler-voice picker (Nalini/Gnani vs Raj/Fonada) only makes sense
// when filler sounds are actually enabled.
const fillerVoiceRow = document.getElementById("filler-voice-row");
const fillerSoundsToggle = document.getElementById("filler-sounds-toggle");
function syncFillerVoiceRow() {
  fillerVoiceRow.classList.toggle("hidden", !fillerSoundsToggle.checked);
}
fillerSoundsToggle?.addEventListener("change", syncFillerVoiceRow);
syncFillerVoiceRow();

// Background ambience: sound picker + volume only shown when it's on. The
// volume slider also works live during a call.
const ambienceToggle = document.getElementById("ambience-toggle");
const ambienceVolume = document.getElementById("ambience-volume");
function syncAmbienceRows() {
  const on = !!ambienceToggle?.checked;
  document.getElementById("ambience-row")?.classList.toggle("hidden", !on);
  document.getElementById("ambience-volume-row")?.classList.toggle("hidden", !on);
}
// Incoming calls: the bot answers with whatever was chosen on the page when this was last pressed.
document.getElementById("phone-incoming-save-btn")?.addEventListener("click", async () => {
  const out = document.getElementById("phone-incoming-result");
  const val = (sel, dflt = null) => document.querySelector(sel)?.value ?? dflt;
  const on = (id) => document.getElementById(id)?.checked ?? false;
  const ttsProvider = val('input[name="tts-provider"]:checked');
  if (ttsProvider === "speechify") {
    out.textContent = " Speechify (MP3) can't be played on a phone call; pick another voice first.";
    return;
  }
  const options = {
    system_prompt: document.getElementById("system-prompt").value.trim(),
    llm_provider: val('input[name="llm-provider"]:checked'),
    tts_provider: ttsProvider,
    stt_provider: val('input[name="stt-provider"]:checked'),
    tts_voice: selectedTtsVoice(ttsProvider, PIPELINE_TTS_VOICE_IDS),
    speculative_llm: on("speculative-llm-toggle"),
    casual_speech: on("casual-speech-toggle"),
    numbers_in_english: on("english-numbers-toggle"),
    callback_booking: on("callback-booking-toggle"),
    off_topic_handling: on("off-topic-toggle"),
    filler_sounds: on("filler-sounds-toggle"),
    filler_voice: val('input[name="filler-voice"]:checked', "gnani"),
    mic_gate: on("mic-gate-toggle"),
    natural_interrupt: on("natural-interrupt-toggle"),
    voice_tone: on("voice-tone-toggle") ? val('input[name="voice-tone"]:checked', "headset") : null,
    ambience: on("ambience-toggle") ? { sound: ambienceSound(), level: Number(ambienceVolume.value) } : null,
    defaults: { name: "" },
  };
  try {
    const resp = await fetch("/api/phone/incoming-profile", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(options) });
    if (!resp.ok) throw new Error(resp.statusText);
    out.textContent = " Saved. The next incoming call uses these settings.";
  } catch (err) {
    out.textContent = " Could not save: " + err.message;
  }
});

function ambienceSound() {
  return document.querySelector('input[name="ambience-sound"]:checked')?.value ?? "call-centre";
}
function syncAmbienceLabel() {
  const level = Number(ambienceVolume.value);
  const words = level === 0 ? "off" : level < 30 ? "very low" : level < 50 ? "low" : level < 70 ? "medium" : level < 85 ? "loud" : "very loud";
  const under = Ambience.dbUnderBot(ambienceSound(), level);
  const vsBot = level === 0 ? "" : under > 0.5 ? `, about ${Math.round(under)} dB under the bot's voice` : under < -0.5 ? `, ${Math.round(-under)} dB LOUDER than the bot` : ", as loud as the bot";
  document.getElementById("ambience-volume-value").textContent = `${level} (${words}${vsBot})`;
}
ambienceToggle?.addEventListener("change", syncAmbienceRows);
ambienceVolume?.addEventListener("input", () => {
  syncAmbienceLabel();
  Ambience.setLevel(Number(ambienceVolume.value));
});
document.querySelectorAll('input[name="ambience-sound"]').forEach((r) => r.addEventListener("change", syncAmbienceLabel));
syncAmbienceRows();
syncAmbienceLabel();

const voiceToneToggle = document.getElementById("voice-tone-toggle");
function syncVoiceToneRow() {
  document.getElementById("voice-tone-row")?.classList.toggle("hidden", !voiceToneToggle?.checked);
}
voiceToneToggle?.addEventListener("change", syncVoiceToneRow);
syncVoiceToneRow();

function base64ToBlob(b64, mimeType) {
  const bytes = atob(b64);
  const arr = new Uint8Array(bytes.length);
  for (let i = 0; i < bytes.length; i++) arr[i] = bytes.charCodeAt(i);
  return new Blob([arr], { type: mimeType });
}

// ============================== Tab 1: Conversation bot ==============================
const setupPanel = document.getElementById("setup-panel");
const livePanel = document.getElementById("live-panel");
const reportPanel = document.getElementById("report-panel");
const startBtn = document.getElementById("start-btn");
const stopBtn = document.getElementById("stop-btn");
const setupError = document.getElementById("setup-error");
const statusDot = document.getElementById("status-dot");
const statusText = document.getElementById("status-text");
const transcriptLog = document.getElementById("transcript-log");
const totalCostEl = document.getElementById("total-cost");
const totalLatencyEl = document.getElementById("total-latency");
const totalTurnsEl = document.getElementById("total-turns");
const pipelineOptions = document.getElementById("pipeline-options");
const liveOptions = document.getElementById("live-options");
const downloadReportBtn = document.getElementById("download-report-btn");
const downloadAudioBtn = document.getElementById("download-audio-btn");
const newCallBtn = document.getElementById("new-call-btn");
const reportTableContainer = document.getElementById("report-table-container");

let currentMode = "pipeline"; // "pipeline" | "live"
let currentPipelineTransport = "rest"; // "rest" | "stream" -- only meaningful while currentMode === "pipeline"
let turnNumber = 0;
// Every completed turn from either mode lands here, in the shape the backend's
// /api/export-report expects: {turn_number, mode, transcript, reply_text, metrics}.
let callReport = [];

document.querySelectorAll('input[name="bot-mode"]').forEach((radio) => {
  radio.addEventListener("change", () => {
    currentMode = document.querySelector('input[name="bot-mode"]:checked').value;
    pipelineOptions.classList.toggle("hidden", currentMode !== "pipeline");
    liveOptions.classList.toggle("hidden", currentMode !== "live");
  });
});

// Voice-activity tuning. Energy is RMS of time-domain samples in [0,1].
const ENERGY_THRESHOLD = 0.03;
const SILENCE_MS_TO_STOP = 500; // matches Sarvam realtime STT's own default VAD silence threshold
const MAX_UTTERANCE_MS = 20000;
const VAD_POLL_MS = 60;

let sessionId = null;
let mediaStream = null;
let audioCtx = null;
let analyser = null;
let vadTimer = null;
let recorder = null;
let recordedChunks = [];
let recordStartTime = 0;
let speechStarted = false;
let silenceRunMs = 0;
let elapsedMs = 0;
let state = "idle"; // idle | listening | recording | processing | speaking
let currentBotAudio = null;
let cumulative = { cost: 0, latency: 0, turns: 0 };

function setStatus(newState, label) {
  state = newState;
  // "idle" = the call's connection closed. Not on "error": a single failed
  // turn reports an error but the call carries on.
  if (newState === "idle") Ambience.stop();
  statusDot.className = "status-dot " + newState;
  statusText.textContent = label;
}

startBtn.addEventListener("click", async () => {
  setupError.textContent = "";
  const systemPrompt = document.getElementById("system-prompt").value.trim();
  const ambienceOn = currentMode === "pipeline" && !!ambienceToggle?.checked && callWhere() !== "phone"; // on a phone call the server mixes it into the call
  if (ambienceOn) Ambience.prime(); // before any await, so autoplay rules allow it

  startBtn.disabled = true;
  try {
    turnNumber = 0;
    callReport = [];
    callStartedAt = new Date().toISOString();
    callNotesWanted = false; // set again by a streaming call that has callback booking on
    cumulative = { cost: 0, latency: 0, turns: 0 };
    renderTotals();
    transcriptLog.innerHTML = "";
    CallRecorder.start();

    if (currentMode === "live") {
      await startLiveSession(systemPrompt);
    } else {
      currentPipelineTransport = document.querySelector('input[name="pipeline-transport"]:checked').value;
      lastCallWasPhone = callWhere() === "phone";
      if (currentPipelineTransport === "stream") {
        await startPipelineStreamSession(systemPrompt);
      } else {
        await startPipelineSession(systemPrompt);
      }
    }

    setupPanel.classList.add("hidden");
    reportPanel.classList.add("hidden");
    livePanel.classList.remove("hidden");
    if (ambienceOn) {
      const sound = ambienceSound();
      // Not worth failing the call over: the conversation works without it.
      Ambience.start(sound, Number(ambienceVolume.value)).catch((e) => console.warn("ambience:", e));
    }
  } catch (err) {
    setupError.textContent = err.message;
  } finally {
    startBtn.disabled = false;
  }
});

async function startPipelineSession(systemPrompt) {
  const llmProvider = document.querySelector('input[name="llm-provider"]:checked').value;
  const ttsProvider = document.querySelector('input[name="tts-provider"]:checked').value;
  const ttsVoice = selectedTtsVoice(ttsProvider, PIPELINE_TTS_VOICE_IDS);

  const resp = await fetch("/api/session/start", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ system_prompt: systemPrompt, llm_provider: llmProvider, tts_provider: ttsProvider, tts_voice: ttsVoice }),
  });
  const data = await resp.json();
  if (!resp.ok) throw new Error(data.detail || "Could not start session");
  sessionId = data.session_id;

  // Less critical here than in the realtime streaming modes (this mode's own
  // energy-based VAD stops recording before the bot replies, so there's no
  // overlap window for its voice to loop back in), but keeps mic quality
  // consistent across all three capture points in the app.
  mediaStream = await navigator.mediaDevices.getUserMedia({
    audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
  });
  audioCtx = new (window.AudioContext || window.webkitAudioContext)();
  const source = audioCtx.createMediaStreamSource(mediaStream);
  analyser = audioCtx.createAnalyser();
  analyser.fftSize = 2048;
  source.connect(analyser);

  beginListening();
}

async function startLiveSession(systemPrompt) {
  const voice = document.getElementById("live-voice").value;
  const sessionStrategy = document.querySelector('input[name="live-strategy"]:checked').value;
  await Live.start({
    systemPrompt,
    voice,
    sessionStrategy,
    callbacks: {
      onStatus: setStatus,
      onTranscriptStart: (userText) => appendLiveTurnCard(userText),
      onTurnComplete: (metricsData, card) => {
        turnNumber += 1;
        const replyText = card ? card.botText : "";
        if (card) card.finalize(metricsData);
        updateTotals(metricsData);
        callReport.push({
          turn_number: turnNumber,
          mode: "live",
          transcript: card ? card.userText : "",
          reply_text: replyText,
          metrics: metricsData,
        });
      },
    },
  });
}

async function startPipelineStreamSession(systemPrompt) {
  const llmProvider = document.querySelector('input[name="llm-provider"]:checked').value;
  const ttsProvider = document.querySelector('input[name="tts-provider"]:checked').value;
  const sttProvider = document.querySelector('input[name="stt-provider"]:checked').value;
  const ttsVoice = selectedTtsVoice(ttsProvider, PIPELINE_TTS_VOICE_IDS);
  const ttsModel = ttsProvider === "speechify" ? selectedTtsVoice(ttsProvider, PIPELINE_TTS_MODEL_IDS) : null;
  const speculativeLlm = document.getElementById("speculative-llm-toggle")?.checked ?? false;
  const fillerSounds = document.getElementById("filler-sounds-toggle")?.checked ?? false;
  const fillerVoice = document.querySelector('input[name="filler-voice"]:checked')?.value ?? "gnani";
  const micGate = document.getElementById("mic-gate-toggle")?.checked ?? false;
  const naturalInterrupt = document.getElementById("natural-interrupt-toggle")?.checked ?? false;
  const casualSpeech = document.getElementById("casual-speech-toggle")?.checked ?? false;
  const numbersInEnglish = document.getElementById("english-numbers-toggle")?.checked ?? false;
  const callbackBooking = document.getElementById("callback-booking-toggle")?.checked ?? false;
  const offTopicHandling = document.getElementById("off-topic-toggle")?.checked ?? false;
  callNotesWanted = callbackBooking;
  callNotesProvider = llmProvider;
  const voiceTone = document.getElementById("voice-tone-toggle")?.checked
    ? document.querySelector('input[name="voice-tone"]:checked')?.value ?? "headset"
    : null;
  if (callWhere() === "phone") {
    if (ttsProvider === "speechify") {
      throw new Error("Speechify (MP3) can't be played on a phone call yet. Pick Sarvam, Gnani, Fonada or Gemini for TTS.");
    }
    await PhoneCall.start({
      systemPrompt, llmProvider, ttsProvider, sttProvider, ttsVoice, ttsModel, speculativeLlm, fillerSounds, fillerVoice,
      micGate, naturalInterrupt, casualSpeech, numbersInEnglish, callbackBooking, offTopicHandling, voiceTone,
      ambience: document.getElementById("ambience-toggle")?.checked ? { sound: ambienceSound(), level: Number(ambienceVolume.value) } : null,
      dial: (document.getElementById("phone-dial").value || "PJSIP/iphone").trim(),
      callbacks: {
        onStatus: setStatus,
        onTranscriptStart: (userText) => appendLiveTurnCard(userText),
        onTurnComplete: (metricsData, card) => {
          turnNumber += 1;
          const replyText = card ? card.botText : "";
          if (card) card.finalize(metricsData);
          updateTotals(metricsData);
          callReport.push({ turn_number: turnNumber, mode: "phone-stream", transcript: card ? card.userText : "", reply_text: replyText, metrics: metricsData });
        },
        // The call ended on its own (the person hung up, or it failed). A call that connected goes
        // straight to the report; one that never connected stays on screen so the error can be read.
        onEnded: ({ connected, reason }) => {
          if (connected && livePanel && !livePanel.classList.contains("hidden")) stopBtn.click();
          else if (reason) setStatus("error", reason);
        },
      },
    });
    return;
  }
  await PipelineStream.start({
    systemPrompt,
    llmProvider,
    ttsProvider,
    sttProvider,
    ttsVoice,
    ttsModel,
    speculativeLlm,
    fillerSounds,
    fillerVoice,
    micGate,
    naturalInterrupt,
    casualSpeech,
    numbersInEnglish,
    callbackBooking,
    offTopicHandling,
    voiceTone,
    callbacks: {
      onStatus: setStatus,
      onTranscriptStart: (userText) => appendLiveTurnCard(userText),
      onTurnComplete: (metricsData, card) => {
        turnNumber += 1;
        const replyText = card ? card.botText : "";
        if (card) card.finalize(metricsData);
        updateTotals(metricsData);
        callReport.push({
          turn_number: turnNumber,
          mode: "pipeline-stream",
          transcript: card ? card.userText : "",
          reply_text: replyText,
          metrics: metricsData,
        });
      },
    },
  });
}

function appendLiveTurnCard(userText) {
  const card = document.createElement("div");
  card.className = "turn-card";
  card.innerHTML = `
    <div class="bubble user">${escapeHtml(userText)}</div>
    <div class="bubble bot bot-live-text"></div>
    <div class="metrics-card"></div>
  `;
  transcriptLog.appendChild(card);
  transcriptLog.scrollTop = transcriptLog.scrollHeight;
  const botTextEl = card.querySelector(".bot-live-text");
  const metricsEl = card.querySelector(".metrics-card");
  return {
    userText,
    botText: "",
    appendBotText(text) {
      this.botText += text;
      botTextEl.textContent = this.botText;
    },
    finalize(metricsData) {
      metricsEl.innerHTML = metricsTableHtml(metricsData);
    },
  };
}

let lastCallWasPhone = false;
// Callback booking: after the call, the server turns the transcript into call notes.
let callNotesWanted = false;
let callNotesProvider = null;
let callStartedAt = null;
const callNotesEl = document.getElementById("call-notes");

function escapeHtml(t) {
  return String(t ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
}

async function showCallNotes(turns, mode) {
  callNotesEl.classList.remove("hidden");
  callNotesEl.innerHTML = "<p><strong>Call notes:</strong> writing…</p>";
  try {
    const resp = await fetch("/api/call-notes", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ turns, llm_provider: callNotesProvider, started_at: callStartedAt, mode }),
    });
    const n = await resp.json();
    if (!resp.ok) throw new Error(n.detail || resp.statusText);
    const when = n.callback_at ? `${escapeHtml(n.callback_at)} IST${n.callback_said ? ` (“${escapeHtml(n.callback_said)}”)` : ""}` : "none agreed";
    callNotesEl.innerHTML = `<p><strong>Call notes</strong> (saved to call_notes/notes.jsonl)</p>
      <table class="metrics-table"><tbody>
        <tr><td>Outcome</td><td>${escapeHtml(n.outcome)}</td></tr>
        <tr><td>Call back</td><td>${n.callback_requested ? when : "not requested"}</td></tr>
        <tr><td>Remarks</td><td>${escapeHtml(n.remarks)}</td></tr>
      </tbody></table>`;
  } catch (err) {
    callNotesEl.innerHTML = `<p><strong>Call notes:</strong> could not be written — ${escapeHtml(err.message)}</p>`;
  }
}
stopBtn.addEventListener("click", () => {
  Ambience.stop();
  if (currentMode === "live") {
    Live.stop();
  } else if (currentPipelineTransport === "stream" && lastCallWasPhone) {
    PhoneCall.stop(); // hangs up the phone, also while it is still ringing
  } else if (currentPipelineTransport === "stream") {
    PipelineStream.stop();
  } else {
    teardown();
  }
  livePanel.classList.add("hidden");
  reportPanel.classList.remove("hidden");
  reportTableContainer.innerHTML = buildReportTableHtml(callReport);
  callNotesEl.classList.add("hidden");
  if (callNotesWanted && currentMode !== "live") showCallNotes(callReport.slice(), lastCallWasPhone ? "phone" : "browser");
});

newCallBtn.addEventListener("click", () => {
  reportPanel.classList.add("hidden");
  setupPanel.classList.remove("hidden");
});

downloadReportBtn.addEventListener("click", async () => {
  downloadReportBtn.disabled = true;
  downloadReportBtn.textContent = "Preparing…";
  try {
    const resp = await fetch("/api/export-report", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ turns: callReport }),
    });
    if (!resp.ok) {
      const data = await resp.json().catch(() => ({}));
      throw new Error(data.detail || "Export failed");
    }
    const blob = await resp.blob();
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = "voicebot_call_report.xlsx";
    document.body.appendChild(a);
    a.click();
    a.remove();
  } catch (err) {
    alert(err.message);
  } finally {
    downloadReportBtn.disabled = false;
    downloadReportBtn.textContent = "Download Excel Report";
  }
});

downloadAudioBtn.addEventListener("click", () => {
  if (lastCallWasPhone && PhoneCall.recordingUrl()) {
    // the server recorded the call: caller on the left, the bot's voice on the right (no fillers or ambience)
    const a = document.createElement("a");
    a.href = PhoneCall.recordingUrl();
    a.download = "voicebot_phone_call.wav";
    document.body.appendChild(a);
    a.click();
    a.remove();
    return;
  }
  const blob = CallRecorder.buildWavBlob();
  if (!blob) {
    alert("No audio was captured for this call.");
    return;
  }
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = "voicebot_call_audio.wav";
  document.body.appendChild(a);
  a.click();
  a.remove();
});

function buildReportTableHtml(turns) {
  if (turns.length === 0) return "<p class=\"hint\">No turns recorded.</p>";
  const rows = turns
    .map(
      (t) => `
    <div class="turn-card">
      <div class="bubble user">${escapeHtml(t.transcript)}</div>
      <div class="bubble bot">${escapeHtml(t.reply_text)}</div>
      <div class="metrics-card">${metricsTableHtml(t.metrics)}</div>
    </div>`
    )
    .join("");
  return rows;
}

function teardown() {
  if (vadTimer) clearInterval(vadTimer);
  vadTimer = null;
  if (recorder && recorder.state !== "inactive") recorder.stop();
  if (mediaStream) mediaStream.getTracks().forEach((t) => t.stop());
  if (audioCtx) audioCtx.close().catch(() => {});
  if (currentBotAudio) { currentBotAudio.pause(); currentBotAudio = null; }
  mediaStream = null;
  audioCtx = null;
  analyser = null;
  sessionId = null;
  state = "idle";
}

function getEnergy() {
  const buf = new Uint8Array(analyser.fftSize);
  analyser.getByteTimeDomainData(buf);
  let sumSquares = 0;
  for (let i = 0; i < buf.length; i++) {
    const v = (buf[i] - 128) / 128;
    sumSquares += v * v;
  }
  return Math.sqrt(sumSquares / buf.length);
}

function beginListening() {
  setStatus("listening", "Listening…");
  speechStarted = false;
  silenceRunMs = 0;
  elapsedMs = 0;
  recordedChunks = [];
  recordStartTime = Date.now();

  recorder = new MediaRecorder(mediaStream, { mimeType: pickMimeType() });
  recorder.ondataavailable = (e) => { if (e.data.size > 0) recordedChunks.push(e.data); };
  recorder.onstop = handleRecordingStopped;
  recorder.start();

  if (vadTimer) clearInterval(vadTimer);
  vadTimer = setInterval(vadTick, VAD_POLL_MS);
}

function pickMimeType() {
  const candidates = ["audio/webm;codecs=opus", "audio/webm", "audio/ogg;codecs=opus"];
  for (const c of candidates) {
    if (window.MediaRecorder && MediaRecorder.isTypeSupported(c)) return c;
  }
  return ""; // let the browser pick a default
}

function vadTick() {
  if (!analyser) return;
  const energy = getEnergy();

  if (state === "listening" || state === "recording") {
    elapsedMs += VAD_POLL_MS;
    if (energy > ENERGY_THRESHOLD) {
      if (!speechStarted) { speechStarted = true; setStatus("recording", "Listening… (hearing you)"); }
      silenceRunMs = 0;
    } else if (speechStarted) {
      silenceRunMs += VAD_POLL_MS;
      if (silenceRunMs >= SILENCE_MS_TO_STOP) {
        stopAndSend();
        return;
      }
    }
    if (elapsedMs >= MAX_UTTERANCE_MS) {
      stopAndSend();
    }
  } else if (state === "speaking") {
    // Barge-in: if the user starts talking while the bot is speaking, cut it off immediately.
    if (energy > ENERGY_THRESHOLD) {
      if (currentBotAudio) { currentBotAudio.pause(); currentBotAudio = null; }
      beginListening();
    }
  }
}

function stopAndSend() {
  clearInterval(vadTimer);
  vadTimer = null;
  setStatus("processing", "Thinking…");
  if (recorder && recorder.state !== "inactive") {
    recorder.stop();
  } else {
    handleRecordingStopped();
  }
}

async function handleRecordingStopped() {
  const durationSeconds = (Date.now() - recordStartTime) / 1000;
  if (!speechStarted) {
    // Nothing was said (e.g. user hit Stop or silence timeout with no speech) -- just resume listening.
    beginListening();
    return;
  }

  const blob = new Blob(recordedChunks, { type: recorder.mimeType || "audio/webm" });
  CallRecorder.recordUserBlob(blob, durationSeconds);
  const form = new FormData();
  form.append("session_id", sessionId);
  form.append("duration_seconds", String(durationSeconds));
  form.append("audio", blob, "utterance.webm");

  try {
    const resp = await fetch("/api/converse", { method: "POST", body: form });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.detail || "Conversation turn failed");

    if (!data.transcript) {
      appendSystemNote("Didn't catch that — go ahead and try again.");
      beginListening();
      return;
    }

    appendTurn(data);
    updateTotals(data.metrics);
    turnNumber += 1;
    callReport.push({
      turn_number: turnNumber,
      mode: "pipeline",
      transcript: data.transcript,
      reply_text: data.reply_text,
      metrics: data.metrics,
    });

    if (data.audio_base64) {
      const audioBlob = base64ToBlob(data.audio_base64, "audio/wav");
      CallRecorder.recordBotBlob(audioBlob);
      const audioEl = new Audio(URL.createObjectURL(audioBlob));
      currentBotAudio = audioEl;
      setStatus("speaking", "Bot is speaking…");
      // Keep VAD polling alive during playback so barge-in works.
      if (vadTimer) clearInterval(vadTimer);
      vadTimer = setInterval(vadTick, VAD_POLL_MS);
      audioEl.addEventListener("ended", () => {
        if (currentBotAudio === audioEl) { currentBotAudio = null; beginListening(); }
      });
      audioEl.play().catch(() => { currentBotAudio = null; beginListening(); });
    } else {
      beginListening();
    }
  } catch (err) {
    appendSystemNote("Error: " + err.message);
    beginListening();
  }
}

function appendTurn(data) {
  const card = document.createElement("div");
  card.className = "turn-card";
  card.innerHTML = `
    <div class="bubble user">${escapeHtml(data.transcript)}</div>
    <div class="bubble bot">${escapeHtml(data.reply_text)}</div>
    <div class="metrics-card">${metricsTableHtml(data.metrics)}</div>
  `;
  transcriptLog.appendChild(card);
  transcriptLog.scrollTop = transcriptLog.scrollHeight;
}

function appendSystemNote(text) {
  const note = document.createElement("div");
  note.className = "turn-card";
  note.innerHTML = `<div class="bubble" style="color: var(--text-dim)">${escapeHtml(text)}</div>`;
  transcriptLog.appendChild(note);
  transcriptLog.scrollTop = transcriptLog.scrollHeight;
}

function updateTotals(metrics) {
  cumulative.cost += metrics.total_cost_inr;
  cumulative.latency += metrics.total_latency_ms;
  cumulative.turns += 1;
  renderTotals();
}

function renderTotals() {
  totalCostEl.textContent = "₹" + cumulative.cost.toFixed(5);
  totalLatencyEl.textContent = Math.round(cumulative.latency) + " ms";
  totalTurnsEl.textContent = String(cumulative.turns);
}

function escapeHtml(str) {
  const div = document.createElement("div");
  div.textContent = str;
  return div.innerHTML;
}
