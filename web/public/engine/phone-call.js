// Phone mode: the same bot as the browser call, but the call goes to a phone. The server
// rings it through Asterisk and runs the realtime pipeline on the call (phone_bridge.py);
// this module is the page's end of that. It takes the same options as PipelineStream.start()
// and gives back the same callbacks, so app.js drives both the same way.
//
// What stays in the browser in this mode: only the screen (status, transcripts, metrics,
// report). The microphone, speaker, fillers, interruption handling, headset voice and
// ambience all happen on the server side of the call, with the same rules and numbers as
// pipeline-stream.js (see backend/phone_audio.py).
const PhoneCall = (() => {
  let ws = null;
  let callId = null;
  let connected = false;
  let finished = false;
  let cb = null;
  let card = null;
  let lastLevels = { mic: -100, bot: -100 };
  const base = () => (window.VB_BACKEND || "").replace(/\/$/, "");

  function toServer(o) {
    return {
      system_prompt: o.systemPrompt,
      llm_provider: o.llmProvider,
      tts_provider: o.ttsProvider,
      stt_provider: o.sttProvider,
      tts_voice: o.ttsVoice,
      tts_model: o.ttsModel,
      speculative_llm: !!o.speculativeLlm,
      casual_speech: !!o.casualSpeech,
      numbers_in_english: !!o.numbersInEnglish,
      callback_booking: !!o.callbackBooking,
      off_topic_handling: !!o.offTopicHandling,
      dial: o.dial,
      filler_sounds: !!o.fillerSounds,
      filler_voice: o.fillerVoice,
      mic_gate: !!o.micGate,
      natural_interrupt: !!o.naturalInterrupt,
      voice_tone: o.voiceTone || null,
      ambience: o.ambience || null,
      api_keys: window.VB_API_KEYS || undefined,
    };
  }

  function finish(reason) {
    if (finished) return;
    finished = true;
    if (cb && cb.onEnded) cb.onEnded({ connected, reason: reason || "" });
  }

  function handle(msg) {
    if (msg.type === "level") {
      lastLevels = { mic: msg.caller, bot: msg.bot }; // the call's audio, measured on the server
      return;
    }
    if (msg.type === "call_state") {
      callId = msg.call_id || callId;
      if (msg.state === "dialing") cb.onStatus("processing", "Calling your phone…");
      else if (msg.state === "ringing") cb.onStatus("processing", "Ringing — accept the call on your phone");
      else if (msg.state === "connected") {
        connected = true;
        cb.onStatus("listening", "Connected — say hello");
      } else if (msg.state === "ended") finish(msg.detail);
    } else if (msg.type === "error") {
      cb.onStatus("error", "Error: " + msg.message);
    } else if (msg.type === "speech_start") {
      cb.onStatus("listening", "Listening…");
    } else if (msg.type === "transcript" && msg.role === "user") {
      card = cb.onTranscriptStart ? cb.onTranscriptStart(msg.text) : null;
      cb.onStatus("processing", "Thinking…");
    } else if (msg.type === "transcript_partial" && msg.role === "bot") {
      if (card) card.appendBotText(msg.text);
      cb.onStatus("speaking", "Bot is speaking…");
    } else if (msg.type === "turn_metrics") {
      if (cb.onTurnComplete) cb.onTurnComplete(msg.data, card);
      card = null;
      cb.onStatus("listening", "Listening…");
    }
  }

  // Resolves once the server connection is open; the call itself then progresses through
  // call_state events (dialing, ringing, connected, ended).
  async function start({ callbacks, ...options }) {
    cb = callbacks;
    connected = false;
    finished = false;
    callId = null;
    card = null;
    if (base()) ws = new WebSocket(base().replace(/^http/, "ws") + "/ws/phone-call");
    else {
      const protocol = location.protocol === "https:" ? "wss:" : "ws:";
      ws = new WebSocket(`${protocol}//${location.host}/ws/phone-call`);
    }
    await new Promise((resolve, reject) => {
      ws.onopen = resolve;
      ws.onerror = () => reject(new Error("Could not reach the server to place the call"));
    });
    ws.onerror = null;
    ws.onmessage = (event) => handle(JSON.parse(event.data));
    ws.onclose = () => finish("The connection to the server closed.");
    ws.send(JSON.stringify(toServer(options)));
  }

  // Hangs up (also while it is still ringing).
  function stop() {
    finished = true; // the page is already moving to the report
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: "hangup" }));
      const closing = ws;
      setTimeout(() => closing.close(), 1500); // let the server finish ending the call
    }
    ws = null;
  }

  function recordingUrl() {
    return callId ? `${base()}/api/phone/recording/${callId}` : null;
  }

  async function check(endpoint) {
    const resp = await fetch(`${base()}/api/phone/status?endpoint=${encodeURIComponent(endpoint)}`);
    return resp.json();
  }

  function levels() {
    return lastLevels;
  }

  return { start, stop, recordingUrl, check, levels };
})();
