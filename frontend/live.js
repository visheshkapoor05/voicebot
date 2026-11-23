"use strict";

// Gemini Live mode: continuous audio streaming over a WebSocket, turn-taking
// and barge-in handled entirely server-side by Gemini's own VAD -- no
// client-side silence detection needed here, unlike pipeline mode.

const Live = (() => {
  let ws = null;
  let micStream = null;
  let captureCtx = null;
  let workletNode = null;
  let playbackCtx = null;
  let playbackNextTime = 0;
  let scheduledSources = [];
  let sendBuffer = new Float32Array(0);
  let currentTurnCard = null;
  let onTurnComplete = null; // callback(metricsData) set by app.js
  let onStatus = null; // callback(state, label)
  let onTranscriptStart = null; // callback() -> returns a card element

  function resampleTo16k(float32Arr, fromRate) {
    if (fromRate === 16000) return float32Arr;
    const ratio = fromRate / 16000;
    const newLength = Math.floor(float32Arr.length / ratio);
    const result = new Float32Array(newLength);
    for (let i = 0; i < newLength; i++) {
      const idx = i * ratio;
      const lo = Math.floor(idx);
      const hi = Math.min(lo + 1, float32Arr.length - 1);
      const frac = idx - lo;
      result[i] = float32Arr[lo] * (1 - frac) + float32Arr[hi] * frac;
    }
    return result;
  }

  function floatTo16BitPCM(float32Arr) {
    const buf = new Int16Array(float32Arr.length);
    for (let i = 0; i < float32Arr.length; i++) {
      const s = Math.max(-1, Math.min(1, float32Arr[i]));
      buf[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
    }
    return buf;
  }

  async function setupMicCapture() {
    // See pipeline-stream.js's setupMicCapture() for why this matters here:
    // the mic stays live while the bot is talking, so without echo
    // cancellation its own voice can loop back in and look like a barge-in.
    micStream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
    // See pipeline-stream.js's setupMicCapture() for why this matters: without
    // it, a track that actually ends (permission revoked, device unplugged, a
    // hardware mute that cuts the signal before the worklet) looks identical
    // to the user just being quiet -- no error, status stuck on "listening".
    const micTrack = micStream.getAudioTracks()[0];
    if (micTrack) {
      micTrack.onended = () => {
        if (onStatus) onStatus("error", "Microphone disconnected or access was lost -- start a new conversation.");
      };
    }
    captureCtx = new (window.AudioContext || window.webkitAudioContext)();
    await captureCtx.audioWorklet.addModule("live-worklet.js");
    const source = captureCtx.createMediaStreamSource(micStream);
    workletNode = new AudioWorkletNode(captureCtx, "capture-processor");
    source.connect(workletNode);

    const nativeRate = captureCtx.sampleRate;
    const chunkSamples = Math.floor(nativeRate * 0.1); // ~100ms per sent chunk

    workletNode.port.onmessage = (e) => {
      const chunk = e.data;
      const combined = new Float32Array(sendBuffer.length + chunk.length);
      combined.set(sendBuffer);
      combined.set(chunk, sendBuffer.length);
      sendBuffer = combined;

      while (sendBuffer.length >= chunkSamples) {
        const toSend = sendBuffer.slice(0, chunkSamples);
        sendBuffer = sendBuffer.slice(chunkSamples);
        const resampled = resampleTo16k(toSend, nativeRate);
        CallRecorder.recordUserPCM(resampled, 16000);
        const pcm16 = floatTo16BitPCM(resampled);
        if (ws && ws.readyState === WebSocket.OPEN) {
          ws.send(pcm16.buffer);
        }
      }
    };
  }

  function stopAllPlayback() {
    // Same fix as pipeline-stream.js's stopAllPlayback(): record only what
    // actually played before Gemini's "interrupted" signal cut this off,
    // not the full chunk duration that happened to already be scheduled.
    // Previously recordBotPCM() ran unconditionally up front in playChunk(),
    // so a barge-in's exported call recording kept audio the user never
    // actually heard.
    const now = playbackCtx ? playbackCtx.currentTime : 0;
    for (const entry of scheduledSources) {
      try {
        entry.src.stop();
      } catch (e) {
        /* already finished */
      }
      if (!entry.recorded) {
        entry.recorded = true;
        const elapsedSec = Math.max(0, now - entry.startAt);
        const keepSamples = Math.min(entry.float32.length, Math.round(elapsedSec * 24000));
        if (keepSamples > 0) {
          CallRecorder.recordBotPCM(entry.float32.subarray(0, keepSamples), 24000);
        }
      }
    }
    scheduledSources = [];
    if (playbackCtx) playbackNextTime = playbackCtx.currentTime;
  }

  function playChunk(arrayBuffer) {
    if (!playbackCtx) {
      playbackCtx = new (window.AudioContext || window.webkitAudioContext)({ sampleRate: 24000 });
      playbackNextTime = playbackCtx.currentTime;
    }
    // Same autoplay-suspension risk as pipeline-stream.js's playChunk() --
    // created lazily outside the Start-button's click call stack, so some
    // browsers hand back a suspended context whose scheduled sources never
    // actually play. resume() on an already-running context is a no-op.
    if (playbackCtx.state === "suspended") {
      playbackCtx.resume().catch(() => {});
    }
    const int16 = new Int16Array(arrayBuffer);
    const float32 = new Float32Array(int16.length);
    for (let i = 0; i < int16.length; i++) float32[i] = int16[i] / 32768;
    const buffer = playbackCtx.createBuffer(1, float32.length, 24000);
    buffer.getChannelData(0).set(float32);
    const src = playbackCtx.createBufferSource();
    src.buffer = buffer;
    src.connect(playbackCtx.destination);
    const startAt = Math.max(playbackNextTime, playbackCtx.currentTime);
    src.start(startAt);
    playbackNextTime = startAt + buffer.duration;
    const entry = { src, startAt, float32, recorded: false };
    scheduledSources.push(entry);
    src.onended = () => {
      if (!entry.recorded) {
        entry.recorded = true;
        CallRecorder.recordBotPCM(entry.float32, 24000);
      }
      scheduledSources = scheduledSources.filter((e) => e !== entry);
    };
  }

  async function start({ systemPrompt, voice, sessionStrategy, callbacks }) {
    onTurnComplete = callbacks.onTurnComplete;
    onStatus = callbacks.onStatus;
    onTranscriptStart = callbacks.onTranscriptStart;

    const protocol = location.protocol === "https:" ? "wss:" : "ws:";
    ws = new WebSocket(`${protocol}//${location.host}/ws/live`);
    ws.binaryType = "arraybuffer";

    ws.onopen = () => {
      ws.send(JSON.stringify({ system_prompt: systemPrompt, voice, session_strategy: sessionStrategy || "continuous" }));
    };

    ws.onerror = () => {
      if (onStatus) onStatus("error", "Live connection error");
    };

    ws.onclose = () => {
      if (onStatus) onStatus("idle", "Disconnected");
    };

    ws.onmessage = async (event) => {
      if (event.data instanceof ArrayBuffer) {
        playChunk(event.data);
        return;
      }
      const msg = JSON.parse(event.data);
      if (msg.type === "ready") {
        await setupMicCapture();
        if (onStatus) onStatus("listening", "Live: listening…");
      } else if (msg.type === "transcript" && msg.role === "user") {
        if (onStatus) onStatus("recording", "Live: you said something, bot is responding…");
        currentTurnCard = onTranscriptStart ? onTranscriptStart(msg.text) : null;
      } else if (msg.type === "transcript_partial" && msg.role === "bot") {
        if (currentTurnCard) currentTurnCard.appendBotText(msg.text);
      } else if (msg.type === "interrupted") {
        stopAllPlayback();
      } else if (msg.type === "turn_metrics") {
        if (onTurnComplete) onTurnComplete(msg.data, currentTurnCard);
        if (onStatus) onStatus("listening", "Live: listening…");
        currentTurnCard = null;
      } else if (msg.type === "error") {
        if (onStatus) onStatus("error", "Live error: " + msg.message);
      }
    };
  }

  function stop() {
    if (workletNode) workletNode.port.onmessage = null;
    if (micStream) micStream.getTracks().forEach((t) => t.stop());
    if (captureCtx) captureCtx.close().catch(() => {});
    stopAllPlayback();
    if (playbackCtx) playbackCtx.close().catch(() => {});
    if (ws && ws.readyState === WebSocket.OPEN) ws.close();
    ws = null;
    micStream = null;
    captureCtx = null;
    workletNode = null;
    playbackCtx = null;
    sendBuffer = new Float32Array(0);
  }

  return { start, stop };
})();
