"use strict";

// Records every audio chunk (user mic + bot reply) from any mode into one
// timeline, timestamped relative to call start, so the whole call can be
// exported as a single stereo WAV (user on the left channel, bot on the
// right) regardless of which architecture/transport produced the audio.

const CallRecorder = (() => {
  let callStartMs = null;
  let events = []; // {role: "user"|"bot", tMs, pcm: Float32Array, sampleRate}
  let decodeCtx = null;

  // Streaming TTS/Live audio arrives in bursts faster than real-time (a
  // reply's chunks can all land within ~800ms even though they represent
  // several seconds of audio) -- stamping each chunk with its network
  // arrival time, as this used to do, packs them on top of each other in
  // the mix and clips badly. Instead, each role gets a running cursor: a
  // chunk continues right after the previous one of the same role unless
  // there's a real pause (> GAP_THRESHOLD_MS), in which case it re-syncs to
  // the actual wall-clock position -- so turn-taking gaps stay real but
  // same-turn chunks stay back-to-back instead of overlapping.
  const GAP_THRESHOLD_MS = 400;
  let userCursorMs = null;
  let botCursorMs = null;

  function start() {
    callStartMs = performance.now();
    events = [];
    userCursorMs = null;
    botCursorMs = null;
  }

  function reset() {
    callStartMs = null;
    events = [];
    userCursorMs = null;
    botCursorMs = null;
  }

  function hasAudio() {
    return events.length > 0;
  }

  function recordUserPCM(float32, sampleRate) {
    if (callStartMs === null) return;
    const nowMs = performance.now() - callStartMs;
    const tMs = userCursorMs === null || nowMs - userCursorMs > GAP_THRESHOLD_MS ? nowMs : userCursorMs;
    events.push({ role: "user", tMs, pcm: float32, sampleRate });
    userCursorMs = tMs + (float32.length / sampleRate) * 1000;
  }

  function recordBotPCM(float32, sampleRate) {
    if (callStartMs === null) return;
    const nowMs = performance.now() - callStartMs;
    const tMs = botCursorMs === null || nowMs - botCursorMs > GAP_THRESHOLD_MS ? nowMs : botCursorMs;
    events.push({ role: "bot", tMs, pcm: float32, sampleRate });
    botCursorMs = tMs + (float32.length / sampleRate) * 1000;
  }

  function getDecodeCtx() {
    if (!decodeCtx) decodeCtx = new (window.AudioContext || window.webkitAudioContext)();
    return decodeCtx;
  }

  // For REST pipeline mode, where user speech arrives as one encoded blob
  // per utterance (webm/opus) rather than a raw PCM stream. durationSeconds
  // positions it at when the utterance started, not when it finished. "Now"
  // is captured synchronously, before the async decode -- otherwise decode
  // latency would shift the position later than when it actually happened.
  async function recordUserBlob(blob, durationSeconds) {
    if (callStartMs === null) return;
    const tMs = Math.max(0, performance.now() - callStartMs - durationSeconds * 1000);
    try {
      const buf = await decodeBlob(blob);
      events.push({ role: "user", tMs, pcm: buf.getChannelData(0), sampleRate: buf.sampleRate });
      userCursorMs = tMs + (buf.length / buf.sampleRate) * 1000;
    } catch (e) {
      /* best-effort -- a failed decode shouldn't break the call */
    }
  }

  // For REST pipeline / Gemini-TTS-fallback bot replies, which arrive as one
  // complete WAV per turn rather than a PCM chunk stream.
  async function recordBotBlob(blob) {
    if (callStartMs === null) return;
    const tMs = performance.now() - callStartMs;
    try {
      const buf = await decodeBlob(blob);
      events.push({ role: "bot", tMs, pcm: buf.getChannelData(0), sampleRate: buf.sampleRate });
      botCursorMs = tMs + (buf.length / buf.sampleRate) * 1000;
    } catch (e) {
      /* best-effort */
    }
  }

  async function decodeBlob(blob) {
    const arrayBuffer = await blob.arrayBuffer();
    return await getDecodeCtx().decodeAudioData(arrayBuffer);
  }

  function resampleTo(float32Arr, fromRate, toRate) {
    if (fromRate === toRate) return float32Arr;
    const ratio = fromRate / toRate;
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

  function buildWavBlob(outSampleRate = 24000) {
    if (events.length === 0) return null;
    let totalSamples = 0;
    for (const e of events) {
      const endSample = Math.round((e.tMs / 1000) * outSampleRate) + Math.ceil((e.pcm.length / e.sampleRate) * outSampleRate);
      if (endSample > totalSamples) totalSamples = endSample;
    }
    totalSamples += Math.round(outSampleRate * 0.2); // trailing padding

    const left = new Float32Array(totalSamples); // user
    const right = new Float32Array(totalSamples); // bot

    for (const e of events) {
      const target = e.role === "user" ? left : right;
      const startSample = Math.round((e.tMs / 1000) * outSampleRate);
      const resampled = resampleTo(e.pcm, e.sampleRate, outSampleRate);
      for (let i = 0; i < resampled.length; i++) {
        const idx = startSample + i;
        if (idx >= 0 && idx < target.length) target[idx] += resampled[i];
      }
    }

    return encodeWavStereo(left, right, outSampleRate);
  }

  function encodeWavStereo(left, right, sampleRate) {
    const numSamples = left.length;
    const blockAlign = 4; // 2 channels * 16-bit
    const byteRate = sampleRate * blockAlign;
    const dataSize = numSamples * blockAlign;
    const buffer = new ArrayBuffer(44 + dataSize);
    const view = new DataView(buffer);

    function writeString(offset, str) {
      for (let i = 0; i < str.length; i++) view.setUint8(offset + i, str.charCodeAt(i));
    }

    writeString(0, "RIFF");
    view.setUint32(4, 36 + dataSize, true);
    writeString(8, "WAVE");
    writeString(12, "fmt ");
    view.setUint32(16, 16, true);
    view.setUint16(20, 1, true); // PCM
    view.setUint16(22, 2, true); // stereo
    view.setUint32(24, sampleRate, true);
    view.setUint32(28, byteRate, true);
    view.setUint16(32, blockAlign, true);
    view.setUint16(34, 16, true);
    writeString(36, "data");
    view.setUint32(40, dataSize, true);

    let offset = 44;
    for (let i = 0; i < numSamples; i++) {
      const l = Math.max(-1, Math.min(1, left[i]));
      const r = Math.max(-1, Math.min(1, right[i]));
      view.setInt16(offset, l < 0 ? l * 0x8000 : l * 0x7fff, true);
      offset += 2;
      view.setInt16(offset, r < 0 ? r * 0x8000 : r * 0x7fff, true);
      offset += 2;
    }
    return new Blob([buffer], { type: "audio/wav" });
  }

  return { start, reset, hasAudio, recordUserPCM, recordBotPCM, recordUserBlob, recordBotBlob, buildWavBlob };
})();
