"use strict";

// Realtime-streaming Pipeline mode: continuous mic capture (same approach as
// live.js) relayed to Sarvam's realtime STT via the backend, instead of the
// record-full-utterance-then-POST flow in app.js's Pipeline logic. LLM and
// TTS are still regular calls -- each turn's TTS reply arrives as ONE
// complete WAV file (not a stream of raw PCM chunks like Gemini Live), so
// playback here is a plain Audio element, not gapless chunk scheduling.

// Sarvam and Gnani both have a verified per-sentence streaming TTS WebSocket
// delivering raw PCM chunks as they're synthesized -- played via the
// gapless AudioBufferSourceNode scheduler (playChunk()). Speechify streams
// too, but over chunked HTTP, and what arrives per WS message here is one
// complete small MP3 file per sentence (confirmed live 2026-11-04; see
// main.py's speechify_tts_consumer() for why), not a raw PCM chunk -- played
// via a queued <audio> element per sentence instead (playQueuedBlob()).
// Gemini's TTS has no streaming endpoint at all, so it always falls back to
// one non-streaming WAV for the whole turn (playTurnAudio()).
const STREAMING_PCM_PROVIDERS = new Set(["sarvam", "gnani", "fonada", "elevenlabs"]); // ElevenLabs Flash v2.5: raw PCM16 mono 24 kHz, same as Sarvam (added 2026-11-20; without this the page tried to decode the PCM as a WAV file and played nothing). // Fonada confirmed live 2026-11-05: raw PCM16 headerless mono 24kHz, same format as Sarvam -- no blob-queue workaround needed like Speechify
const STREAMING_BLOB_PROVIDERS = new Set(["speechify"]);

const PipelineStream = (() => {
  // A page served from another origin may set window.VB_BACKEND to the Python server's address and
  // window.VB_API_KEYS to per-call keys. The pages served by the server itself leave both unset.
  function backendWs(path) {
    const base = window.VB_BACKEND || "";
    if (base) return base.replace(/^http/, "ws").replace(/\/$/, "") + path;
    const protocol = location.protocol === "https:" ? "wss:" : "ws:";
    return `${protocol}//${location.host}${path}`;
  }
  // Live loudness for the web app's orb: the microphone (dBFS per 100 ms chunk) and the bot's
  // voice as it actually plays (an analyser on the playback chain).
  let lastMicDb = -100;
  let playbackAnalyser = null;
  let analyserBuf = null;
  function levels() {
    let bot = -100;
    if (playbackAnalyser) {
      if (!analyserBuf || analyserBuf.length !== playbackAnalyser.fftSize) analyserBuf = new Float32Array(playbackAnalyser.fftSize);
      playbackAnalyser.getFloatTimeDomainData(analyserBuf);
      let sum = 0;
      for (let i = 0; i < analyserBuf.length; i++) sum += analyserBuf[i] * analyserBuf[i];
      const rms = Math.sqrt(sum / analyserBuf.length);
      bot = rms > 0 ? 20 * Math.log10(rms) : -100;
    }
    return { mic: lastMicDb, bot };
  }
  let ws = null;
  let micStream = null;
  let captureCtx = null;
  let workletNode = null;
  let sendBuffer = new Float32Array(0);
  let currentBotAudio = null;
  let blobQueue = []; // pending per-sentence blobs for STREAMING_BLOB_PROVIDERS (Speechify) -- see playQueuedBlob()
  let currentTurnCard = null;
  let onTurnComplete = null;
  let onStatus = null;
  let onTranscriptStart = null;
  let ttsProvider = "sarvam";

  // Chunked PCM playback (sarvam TTS streaming) -- same gapless scheduling
  // approach as live.js, since Sarvam's streaming TTS sends raw 24kHz PCM16
  // chunks as they're synthesized rather than one complete WAV per turn.
  let playbackCtx = null;
  let playbackNextTime = 0;
  let scheduledSources = [];

  // Local, zero-round-trip barge-in detection: while the bot is audibly
  // speaking, if the mic's own level crosses a "that's real speech, not
  // background noise" threshold for a short sustained stretch, cut
  // playback RIGHT HERE instead of waiting for a realtime STT provider's
  // own VAD to notice and round-trip a speech_start back over the
  // WebSocket. -35 dBFS and 3 consecutive ~100ms chunks (~300ms sustained)
  // are a starting point, not a tuned constant -- loud rooms or a mic with
  // high ambient gain will want a less sensitive (more negative) threshold.
  // NOTE: echoCancellation (see setupMicCapture() below) usually keeps the
  // bot's own voice out of this, but not perfectly on bare laptop speakers
  // without headphones -- same caveat as the STT-side false-barge-in risk
  // documented in README. This only ever stops the BOT; it never fabricates
  // a user transcript, so a false trigger costs a dropped sentence, not a
  // wrong one.
  const BARGE_IN_DBFS_THRESHOLD = -35;
  const BARGE_IN_SUSTAIN_CHUNKS = 3;
  let bargeInLoudStreak = 0;
  // Even after a barge-in stops playback here, a few audio WS messages for
  // the interrupted sentence can already be in flight from the backend (or,
  // worse, delivered before the backend's own barge-in handling catches up
  // -- see main.py's tts_receiver()/gnani_tts_consumer() for the matching
  // server-side fix). Without this, those stray chunks get scheduled by
  // playChunk() same as any other audio and the bot appears to "resume"
  // speaking right after the brief interruption -- which is exactly what
  // was reported. Dropped instead of played until the NEXT turn's
  // transcript confirms new, legitimate audio is on the way.
  let suppressIncomingAudio = false;
  // Natural interruption (opt-in): when someone talks over a person, the
  // speaker doesn't stop dead mid-syllable -- they finish a word or two while
  // their voice drops in volume and pitch. Flagged in a real call recording
  // (2026-11-12): the bot "hard-cuts mid-sentence" on every barge-in. So
  // instead of stop(), whatever audio is already buffered keeps playing for
  // TRAIL_OFF_MS while volume ramps down and playbackRate ramps down (which
  // lowers pitch and slows pace together, like trailing off), then stops.
  // Only already-received audio is used -- the backend still stops TTS the
  // instant it hears about the barge-in.
  const TRAIL_OFF_MS = 450; // ~1-2 Hindi words at normal pace
  const TRAIL_OFF_END_GAIN = 0.15;
  const TRAIL_OFF_END_RATE = 0.9; // ~10% lower pitch and pace by the end
  let naturalInterruptEnabled = false;
  // Headset voice (opt-in, voice-tone.js): muffles the bot like an agent on a
  // call-centre headset. Raw PCM chunks are filtered here before playing (so
  // the call recording gets it too); <audio> paths are routed through
  // VoiceTone's Web Audio chain.
  let toneProcessor = null;
  let playbackGain = null; // one per reply; replaced after a trail-off so the next reply starts at full volume

  // Filler/backchannel sounds (opt-in, see the UI checkbox): pure UX
  // latency-masking, doesn't reduce actual latency, just fills the dead air
  // between "user stopped talking" and "bot's first audio" with a short
  // acknowledgement word -- "ji" or "hanji" -- the way a human listener
  // backchannels on a call. Single words, by request (2026-11-04) --
  // CONFIRMED LIVE on 2026-11-03 that an isolated "ji" can come back from
  // Gnani with an unnaturally high, questioning pitch (a known TTS weak
  // spot with no surrounding prosodic context for very short inputs); a
  // re-generated "ji" measured lower-pitched than "hanji" this time around
  // (crude autocorrelation check, not a real listen), so it may or may not
  // still be an issue -- worth listening to directly. Pre-recorded once via
  // backend/generate_filler_sounds.py (Gnani Timbre's "Nalini" voice, with
  // a linear in/out fade baked into the samples so they don't start/end on
  // an audible click -- run manually, not at request time) and reused
  // forever from frontend/filler-sounds/. Played through their own plain
  // <audio> element, deliberately NOT through playbackCtx/scheduledSources,
  // so they can never be mistaken for the bot actually speaking by
  // isBotSpeaking()/the barge-in detector, and never touch CallRecorder, so
  // the exported call recording stays exactly what was really said. The
  // only way these can interfere with anything is the same acoustic
  // speaker->mic leakage risk the bot's real voice already has (see
  // echoCancellation below) -- they never touch the WebSocket, the mic
  // pipeline, or STT in any other way.
  //
  // TWO rules per listening/thinking cycle:
  //   1. Mid-speech, PERIODIC: every MID_SPEECH_CHUNKS_THRESHOLD (~2s) of
  //      continuous talking, fire another filler -- not just once (3s of
  //      talking crosses the 2s line once, 4.2s crosses it twice, etc).
  //      Tracked via a per-segment counter
  //      (`midSpeechFillersFiredThisSegment`, how many are "due" so far),
  //      not a one-shot latch. Plays at MID_SPEECH_FILLER_VOLUME (70% of
  //      the normal volume, by request -- quieter since it's layered under
  //      the user's own still-ongoing speech).
  //   2. Post-drop: POST_SPEECH_FILLER_DELAY_MS (1.2s) after the mic's
  //      level drops from sustained-loud to sustained-quiet --
  //      unconditional, every confirmed drop gets one, no minimum-length
  //      requirement (rule 1 above already covers "was it a long
  //      thought"). Plays at the normal FILLER_VOLUME (matches the bot's
  //      real voice).
  // Both funnel through the same playOneFiller(), so the shared cap, the
  // alternating-clip-selection (never the same clip twice in a row -- see
  // lastFillerClipIndex), and the no-two-fillers-stacked guard all apply
  // uniformly regardless of which rule fired. FILLER_MAX_PLAYS is a safety
  // ceiling for pathologically long input (not a number either rule's
  // behavior was specified around) -- picked generously enough that it
  // won't cut off what the two rules above would otherwise produce for any
  // realistic utterance length.
  // Four voice options -- generate_filler_sounds.py writes all four sets of
  // clips from the same two phrases: "gnani" (Nalini, ~0.6-0.8s), "fonada"
  // (Raj, share_id 0S4sYOHe, ~1.0-1.2s), "sarvam-companion" and
  // "sarvam-customer" (Simran, both speaker tones, by request 2026-11-06 --
  // pace/temperature turned down from bulbul:v4-flash's defaults since the
  // default rendering came across as too enthusiastic for a listening
  // acknowledgement -- see generate_filler_sounds.py for the exact
  // values and the caveat that this wasn't provable with a pitch
  // measurement, only tuned by the documented knobs), and "speechify"
  // (Pooja, voice_id "pooja", added 2026-11-06 -- MP3, not WAV like the
  // other four, and unfaded since this machine has no MP3 decoder to
  // apply the fade with). Worth listening to all five before picking a
  // default.
  const FILLER_CLIP_SETS = {
    gnani: ["filler-sounds/ji.wav", "filler-sounds/hanji.wav"],
    fonada: ["filler-sounds/fonada-ji.wav", "filler-sounds/fonada-hanji.wav"],
    "sarvam-companion": ["filler-sounds/simran-companion-ji.wav", "filler-sounds/simran-companion-hanji.wav"],
    "sarvam-customer": ["filler-sounds/simran-customer-ji.wav", "filler-sounds/simran-customer-hanji.wav"],
    elevenlabs: ["filler-sounds/elevenlabs-ji.wav", "filler-sounds/elevenlabs-hanji.wav"],
    speechify: ["filler-sounds/pooja-ji.mp3", "filler-sounds/pooja-hanji.mp3"],
  };
  let FILLER_CLIPS = FILLER_CLIP_SETS.gnani;
  const FILLER_MAX_PLAYS = 6;
  const FILLER_VOLUME = 1.0; // post-drop (rule 2) volume -- same as the bot's real voice
  const MID_SPEECH_FILLER_VOLUME = FILLER_VOLUME * 0.7; // rule 1 (mid-speech) plays quieter, by request -- 70% of the above
  const FILLER_END_WAIT_MS = 500; // cap on how long to hold the bot's real audio back waiting for a filler to finish -- see routeBotAudioChunk()
  const SPEECH_DROP_SUSTAIN_CHUNKS = 3; // ~300ms of sustained quiet before calling it "stopped talking" -- still needed so an ordinary mid-word breath doesn't count as a drop
  const POST_SPEECH_FILLER_DELAY_MS = 1200;
  const MID_SPEECH_CHUNKS_THRESHOLD = 20; // ~2s of continuous loud speech (each chunk here is ~100ms) -- rule 1's repeat interval
  // Mic gate: Sarvam bills every second of audio it receives, including
  // silence and the whole time the bot is talking (confirmed 2026-11-05), and
  // this page used to stream the mic for the entire call. Only audio around
  // actual speech is sent now. Simulated on 30 real call recordings: 35% of
  // call audio sent, 0.5% of speech-like chunks missed. Sarvam STT only --
  // other STT providers may close the stream if the audio stops, and the
  // pre-roll exists so a first syllable isn't clipped.
  const MIC_GATE_DBFS = -45;
  const MIC_GATE_HANGOVER_CHUNKS = 12; // ~1.2s kept after the last loud chunk -- has to outlast Sarvam's silence_duration_ms so end-of-turn still fires
  const MIC_GATE_PREROLL_CHUNKS = 3; // ~300ms
  const MIC_GATE_KEEPALIVE_MS = 15000; // sent from the capture loop, so a dead mic still trips the backend's 45s no-audio check
  let micGateEnabled = false;
  // ElevenLabs Scribe transcribes even the faint echo of the bot's own voice coming back through laptop
  // speakers (Sarvam's VAD ignores it), which made the bot interrupt itself after a word or two and start
  // phantom turns (seen 2026-11-20). So with that STT, while the bot is talking, and for ECHO_TAIL_MS after,
  // only chunks loud enough to be a real interruption (the barge-in threshold) are sent.
  let echoGateEnabled = false;
  let botAudioEndedAt = -1e9;
  const ECHO_TAIL_MS = 700;
  let micGateHangover = 0;
  let micPreroll = [];
  let lastMicSendAt = 0;
  let fillerSoundsEnabled = false;
  let fillerAudioEl = null;
  let fillerPlayCount = 0;
  let pendingBotAudioChunks = [];
  let waitingForFillerToFinish = false;
  let userIsSpeaking = false;
  let quietStreak = 0;
  let loudChunkCount = 0; // how long (in ~100ms chunks) the CURRENT speech segment has run
  let midSpeechFillersFiredThisSegment = 0; // how many of rule 1's periodic fires have already happened for the current segment
  let postSpeechFillerTimer = null;
  let lastFillerClipIndex = -1; // alternates clips, by request -- never the same one twice in a row, across the whole session

  function stopFillerTimer() {
    if (postSpeechFillerTimer) {
      clearTimeout(postSpeechFillerTimer);
      postSpeechFillerTimer = null;
    }
  }

  function stopFillerLoop() {
    // Hard stop -- cuts a playing clip off mid-word. Only used where that's
    // actually correct: barge-in, an error, or the session ending. NOT used
    // when the bot's real reply starts arriving normally; see
    // routeBotAudioChunk() below for why that needs a softer stop instead.
    stopFillerTimer();
    if (fillerAudioEl) {
      fillerAudioEl.pause();
      fillerAudioEl = null;
    }
    pendingBotAudioChunks = [];
    waitingForFillerToFinish = false;
  }

  function playOneFiller(volume) {
    if (fillerPlayCount >= FILLER_MAX_PLAYS) return;
    if (fillerAudioEl && !fillerAudioEl.ended) return; // something's already playing -- don't stack two fillers on top of each other
    fillerPlayCount += 1;
    // Alternates, by request -- never the same clip twice in a row. With
    // exactly 2 clips this is just "the other one"; generalizes cleanly if
    // more get added later.
    lastFillerClipIndex = (lastFillerClipIndex + 1) % FILLER_CLIPS.length;
    const clip = FILLER_CLIPS[lastFillerClipIndex];
    fillerAudioEl = new Audio(clip);
    // Same headset sound as the bot's voice, so the "ji" is clearly the same person.
    if (!VoiceTone.routeElement(fillerAudioEl, volume)) fillerAudioEl.volume = volume;
    fillerAudioEl.play().catch(() => {});
  }

  // Implements both rules above. Called on every ~100ms mic chunk; tracks
  // loud/quiet transitions and how long the current segment has been loud.
  function handleUserSpeechLevel(dbfs) {
    if (isBotSpeaking()) return; // this is about the pre-reply gap, not the barge-in case handleMicLevel() already covers
    const loud = dbfs > BARGE_IN_DBFS_THRESHOLD;
    if (loud) {
      duckAmbience(); // the caller is talking: get the background out of the way of the STT's end-of-speech detection
      quietStreak = 0;
      if (!userIsSpeaking) midSpeechFillersFiredThisSegment = 0; // a new segment is starting
      loudChunkCount += 1;
      userIsSpeaking = true;
      stopFillerTimer(); // still mid-utterance -- a pending post-drop filler from a too-brief pause doesn't get to fire
      // Rule 1: still talking -- fire again every time this segment crosses
      // ANOTHER multiple of MID_SPEECH_CHUNKS_THRESHOLD (1.5s, 3.0s, 4.5s,
      // ...), not just the first time.
      if (fillerSoundsEnabled) {
        const fillersDue = Math.floor(loudChunkCount / MID_SPEECH_CHUNKS_THRESHOLD);
        if (fillersDue > midSpeechFillersFiredThisSegment) {
          midSpeechFillersFiredThisSegment = fillersDue;
          playOneFiller(MID_SPEECH_FILLER_VOLUME);
        }
      }
      return;
    }
    if (!userIsSpeaking) return;
    quietStreak += 1;
    if (quietStreak < SPEECH_DROP_SUSTAIN_CHUNKS) return;
    quietStreak = 0;
    userIsSpeaking = false;
    loudChunkCount = 0;
    if (!fillerSoundsEnabled) return;
    // Rule 2: just stopped talking -- fire POST_SPEECH_FILLER_DELAY_MS
    // later, unconditionally (no minimum-length check here; rule 1 above
    // already covers "was this a long thought").
    stopFillerTimer();
    postSpeechFillerTimer = setTimeout(() => {
      postSpeechFillerTimer = null;
      playOneFiller(FILLER_VOLUME);
    }, POST_SPEECH_FILLER_DELAY_MS);
  }

  // Called for every incoming bot-audio chunk instead of playing it
  // directly. CONFIRMED issue, flagged directly: a filler clip getting cut
  // off mid-word right as the bot's real voice starts ("haa" + bot voice on
  // top) sounds unnatural -- two voices colliding. So: stop scheduling any
  // MORE fillers immediately (no new ones once the real reply has started),
  // but if one is still playing, hold incoming chunks in a queue until it
  // finishes on its own (or FILLER_END_WAIT_MS elapses, whichever comes
  // first -- bounded so a stuck/never-firing `ended` event can't hang the
  // real reply indefinitely) instead of forwarding them straight to
  // playback on top of it.
  function routeBotAudioChunk(chunk, playFn) {
    stopFillerTimer();
    if (typeof Ambience !== "undefined" && Ambience.isDucked()) Ambience.unduck(); // the bot is replying: background back up under its voice
    if (!fillerAudioEl || fillerAudioEl.ended) {
      playFn(chunk);
      return;
    }
    pendingBotAudioChunks.push(chunk);
    if (waitingForFillerToFinish) return;
    waitingForFillerToFinish = true;
    let settled = false;
    const flush = () => {
      if (settled) return;
      settled = true;
      waitingForFillerToFinish = false;
      fillerAudioEl = null;
      const queued = pendingBotAudioChunks;
      pendingBotAudioChunks = [];
      for (const c of queued) playFn(c);
    };
    fillerAudioEl.addEventListener("ended", flush, { once: true });
    setTimeout(flush, FILLER_END_WAIT_MS);
  }

  function dbfsOf(float32Arr) {
    let sumSq = 0;
    for (let i = 0; i < float32Arr.length; i++) sumSq += float32Arr[i] * float32Arr[i];
    const rms = Math.sqrt(sumSq / float32Arr.length);
    return rms > 0 ? 20 * Math.log10(rms) : -Infinity;
  }

  function isBotSpeaking() {
    return scheduledSources.length > 0 || currentBotAudio !== null;
  }

  // What the caller has actually HEARD of the current reply. Only the browser
  // knows: the server finishes synthesising a long reply long before it has
  // finished playing (Bulbul makes 28s of speech in ~6s), so it cannot tell
  // how far playback got, and it used to save the whole reply as said. Found
  // in a real call (2026-11-13): 3 of 7 sentences heard, then the bot talked
  // as if the surprise and the offer had been heard. This is reported with
  // client_barge_in; main.py's _heard_prefix() turns it into the sentence and
  // word where the caller was cut off.
  //   PCM voices (Sarvam/Gnani/Fonada): replyEntries holds every chunk
  //     scheduled for this reply, so samples played = sum over chunks of how
  //     far each has got. Reported as played_samples (24kHz).
  //   <audio> voices (Speechify, Gemini TTS): replyBlobs.ended whole sentence
  //     files finished, plus how far into the current one.
  let replyEntries = [];
  let replyBlobs = { ended: 0 };

  function resetReplyLog() {
    replyEntries = [];
    replyBlobs = { ended: 0 };
  }

  function computeHeardReport() {
    const avgRate = (1 + TRAIL_OFF_END_RATE) / 2;
    const trailSec = naturalInterruptEnabled ? (TRAIL_OFF_MS / 1000) * avgRate : 0; // the faded words are still heard
    if (STREAMING_PCM_PROVIDERS.has(ttsProvider)) {
      if (!playbackCtx || replyEntries.length === 0) return null;
      const t = playbackCtx.currentTime;
      let played = 0;
      for (const e of replyEntries) played += Math.min(e.float32.length, Math.max(0, (t - e.startAt) * 24000));
      return { played_samples: Math.round(played + trailSec * 24000) };
    }
    const cur = currentBotAudio;
    let fraction = 0;
    if (cur && Number.isFinite(cur.duration) && cur.duration > 0) {
      fraction = Math.min(1, (cur.currentTime + trailSec) / cur.duration);
    }
    return { sentences: replyBlobs.ended, fraction };
  }

  // The one place a barge-in is reported to the server. Called by both
  // triggers (local mic level, STT speech_start). The playback report is taken
  // FIRST: stopping or fading the audio changes what it measures. Only sent
  // while the bot is actually speaking, so a stray speech_start while idle
  // does not touch the server's turn.
  // Background ambience (ambience.js) ducks while the caller talks; see there.
  function duckAmbience() {
    if (typeof Ambience !== "undefined" && Ambience.isPlaying()) Ambience.duck(); // a top-level const is not on window
  }

  function reportBargeIn() {
    duckAmbience();
    const heard = isBotSpeaking() ? computeHeardReport() : null;
    const wasSpeaking = isBotSpeaking();
    interruptBotPlayback();
    suppressIncomingAudio = true;
    fillerPlayCount = 0; // a fresh cycle starts here
    loudChunkCount = 0;
    midSpeechFillersFiredThisSegment = 0;
    if (onStatus) onStatus("listening", "Listening…");
    if (wasSpeaking && ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: "client_barge_in", heard }));
    }
  }

  function handleMicLevel(dbfs) {
    if (!isBotSpeaking()) {
      bargeInLoudStreak = 0;
      return;
    }
    if (dbfs <= BARGE_IN_DBFS_THRESHOLD) {
      bargeInLoudStreak = 0;
      return;
    }
    bargeInLoudStreak += 1;
    if (bargeInLoudStreak < BARGE_IN_SUSTAIN_CHUNKS) return;
    bargeInLoudStreak = 0;
    // Stop audibly first -- this is the part the user actually experiences,
    // and it doesn't need the network round trip to happen. Tells the backend
    // to stop feeding the TTS pipeline and what the caller really heard, so
    // history keeps only that (see main.py's _heard_prefix()).
    reportBargeIn();
  }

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
    // echoCancellation matters a lot more here than it did for the REST
    // pipeline: the mic stays live continuously, including while the bot's
    // own reply is playing out of the speakers, so without it the bot's
    // voice can loop back into the mic and get picked up by STT's VAD as a
    // (false) barge-in, cutting the reply off mid-sentence. Only mitigates
    // it -- headphones are the reliable fix for local laptop-speaker testing
    // specifically; a real phone call has no such acoustic path at all since
    // the bot's audio and the caller's mic are on physically separate lines.
    micStream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
    // Fires when the OS/browser actually ends the track -- permission
    // revoked mid-call, device unplugged, or some hardware mute switches
    // that cut the signal before it ever reaches the worklet (as opposed to
    // a soft/OS mute, which usually still delivers silent samples). Without
    // this, that case looked identical to "user is just being quiet": no
    // error, status stuck on "Listening...", nothing to tell the user
    // their mic actually stopped working. The backend's own 45s no-audio
    // timeout (main.py's browser_to_stt()) is the fallback for the case
    // where the track doesn't end but genuinely stops delivering anything.
    const micTrack = micStream.getAudioTracks()[0];
    if (micTrack) {
      micTrack.onended = () => {
        if (onStatus) onStatus("error", "Microphone disconnected or access was lost -- start a new conversation.");
      };
    }
    captureCtx = new (window.AudioContext || window.webkitAudioContext)();
    await captureCtx.audioWorklet.addModule((window.VB_ENGINE_BASE || "") + "live-worklet.js"); // same continuous-capture worklet as Live mode
    const source = captureCtx.createMediaStreamSource(micStream);
    workletNode = new AudioWorkletNode(captureCtx, "capture-processor");
    source.connect(workletNode);

    const nativeRate = captureCtx.sampleRate;
    const chunkSamples = Math.floor(nativeRate * 0.1);

    workletNode.port.onmessage = (e) => {
      const chunk = e.data;
      const combined = new Float32Array(sendBuffer.length + chunk.length);
      combined.set(sendBuffer);
      combined.set(chunk, sendBuffer.length);
      sendBuffer = combined;

      while (sendBuffer.length >= chunkSamples) {
        const toSend = sendBuffer.slice(0, chunkSamples);
        sendBuffer = sendBuffer.slice(chunkSamples);
        const dbfs = dbfsOf(toSend);
        lastMicDb = dbfs;
        handleMicLevel(dbfs);
        handleUserSpeechLevel(dbfs);
        const resampled = resampleTo16k(toSend, nativeRate);
        CallRecorder.recordUserPCM(resampled, 16000);
        const pcm16 = floatTo16BitPCM(resampled);
        sendMicChunk(pcm16.buffer, dbfs);
      }
    };
  }

  function sendMicChunk(buffer, dbfs) {
    if (!ws || ws.readyState !== WebSocket.OPEN) return;
    if (echoGateEnabled && dbfs <= BARGE_IN_DBFS_THRESHOLD &&
        (scheduledSources.length > 0 || performance.now() - botAudioEndedAt < ECHO_TAIL_MS)) {
      const t = performance.now();
      if (t - lastMicSendAt >= MIC_GATE_KEEPALIVE_MS) {
        ws.send(JSON.stringify({ type: "keepalive" }));
        lastMicSendAt = t;
      }
      return;
    }
    if (!micGateEnabled) {
      ws.send(buffer);
      return;
    }
    const now = performance.now();
    if (dbfs > MIC_GATE_DBFS) micGateHangover = MIC_GATE_HANGOVER_CHUNKS;
    if (micGateHangover > 0) {
      micGateHangover -= 1;
      micPreroll.forEach((chunk) => ws.send(chunk));
      micPreroll = [];
      ws.send(buffer);
      lastMicSendAt = now;
      return;
    }
    micPreroll.push(buffer);
    if (micPreroll.length > MIC_GATE_PREROLL_CHUNKS) micPreroll.shift();
    if (now - lastMicSendAt >= MIC_GATE_KEEPALIVE_MS) {
      ws.send(JSON.stringify({ type: "keepalive" }));
      lastMicSendAt = now;
    }
  }

  function playTurnAudio(arrayBuffer) {
    if (currentBotAudio) {
      currentBotAudio.pause();
      currentBotAudio = null;
    }
    const blob = new Blob([arrayBuffer], { type: "audio/wav" });
    CallRecorder.recordBotBlob(blob);
    const audioEl = new Audio(URL.createObjectURL(blob));
    VoiceTone.routeElement(audioEl);
    currentBotAudio = audioEl;
    if (onStatus) onStatus("speaking", "Bot is speaking…");
    audioEl.addEventListener("ended", () => {
      if (currentBotAudio === audioEl) {
        currentBotAudio = null;
        if (onStatus) onStatus("listening", "Listening…");
      }
    });
    audioEl.play().catch(() => {
      currentBotAudio = null;
    });
  }

  // For STREAMING_BLOB_PROVIDERS (Speechify): each WS binary message is one
  // complete, already-whole small MP3 file for one sentence (confirmed live
  // 2026-11-04 -- see main.py's speechify_tts_consumer()), not a raw PCM
  // chunk, so this queues and plays them back-to-back via plain <audio>
  // elements -- one sentence at a time, starting the next the instant the
  // current one's `ended` fires -- rather than the gapless
  // AudioBufferSourceNode scheduling playChunk() does for Sarvam/Gnani.
  // Reuses currentBotAudio for whichever sentence is actively playing, same
  // as playTurnAudio() above, so isBotSpeaking() and the barge-in detector
  // work for this path with no extra wiring.
  function playQueuedBlob(arrayBuffer) {
    const blob = new Blob([arrayBuffer], { type: "audio/mpeg" });
    blobQueue.push(blob);
    if (!currentBotAudio) playNextQueuedBlob();
  }

  function playNextQueuedBlob() {
    if (blobQueue.length === 0) {
      currentBotAudio = null;
      if (onStatus) onStatus("listening", "Listening…");
      return;
    }
    const blob = blobQueue.shift();
    const audioEl = new Audio(URL.createObjectURL(blob));
    VoiceTone.routeElement(audioEl);
    currentBotAudio = audioEl;
    if (onStatus) onStatus("speaking", "Bot is speaking…");
    audioEl.addEventListener("ended", () => {
      // Recorded here, on natural completion -- not up front when the blob
      // arrived. Same fix as stopAllPlayback()/playChunk() on the raw-PCM
      // path: recording eagerly on arrival means an interrupted sentence
      // still ends up in the exported call recording even though the user
      // never actually heard it. An interrupted blob (stopQueuedBlobPlayback()
      // below) is simply dropped, not partially recorded -- unlike raw PCM
      // samples, a compressed MP3 can't be cleanly trimmed to "however much
      // had played."
      CallRecorder.recordBotBlob(blob);
      replyBlobs.ended += 1; // one whole sentence heard
      if (currentBotAudio === audioEl) playNextQueuedBlob();
    });
    audioEl.play().catch(() => {
      if (currentBotAudio === audioEl) playNextQueuedBlob();
    });
  }

  function stopQueuedBlobPlayback() {
    blobQueue = [];
    if (currentBotAudio) {
      currentBotAudio.pause();
      currentBotAudio = null;
    }
  }

  // The one place a barge-in stops the bot, from either trigger (the local
  // mic-level detector or the STT provider's speech_start). If a trail-off is
  // already running, the second trigger finds nothing left to stop and leaves
  // the trail alone.
  function interruptBotPlayback() {
    if (STREAMING_PCM_PROVIDERS.has(ttsProvider)) {
      if (naturalInterruptEnabled) trailOffAllPlayback();
      else stopAllPlayback();
      return;
    }
    if (STREAMING_BLOB_PROVIDERS.has(ttsProvider)) blobQueue = [];
    if (currentBotAudio) {
      const audioEl = currentBotAudio;
      currentBotAudio = null; // the bot counts as interrupted right away, even while it trails off
      if (naturalInterruptEnabled) trailOffAudioElement(audioEl);
      else audioEl.pause();
    }
  }

  function currentPlaybackGain() {
    if (!playbackGain) {
      playbackGain = playbackCtx.createGain();
      playbackGain.connect(playbackCtx.destination);
      playbackAnalyser = playbackCtx.createAnalyser();
      playbackAnalyser.fftSize = 1024;
      playbackGain.connect(playbackAnalyser);
    }
    return playbackGain;
  }

  function trailOffAllPlayback() {
    if (!playbackCtx || scheduledSources.length === 0) {
      stopAllPlayback();
      return;
    }
    const t0 = playbackCtx.currentTime;
    const trailSec = TRAIL_OFF_MS / 1000;
    const tEnd = t0 + trailSec;
    const gain = currentPlaybackGain().gain;
    gain.cancelScheduledValues(t0);
    gain.setValueAtTime(gain.value, t0);
    gain.linearRampToValueAtTime(TRAIL_OFF_END_GAIN, tEnd);
    gain.linearRampToValueAtTime(0, tEnd + 0.03);
    const avgRate = (1 + TRAIL_OFF_END_RATE) / 2;
    for (const entry of scheduledSources) {
      const rate = entry.src.playbackRate;
      rate.cancelScheduledValues(t0);
      rate.setValueAtTime(1, t0);
      rate.linearRampToValueAtTime(TRAIL_OFF_END_RATE, tEnd);
      try {
        entry.src.stop(tEnd + 0.03); // chunks scheduled to start after tEnd never sound at all
      } catch (e) {
        /* already finished */
      }
      if (!entry.recorded) {
        // Record only what was audible, faded the same way, so the exported
        // call recording matches what the caller heard.
        entry.recorded = true;
        const before = Math.max(0, t0 - entry.startAt);
        const during = Math.max(0, tEnd - Math.max(entry.startAt, t0)) * avgRate;
        const keep = Math.min(entry.float32.length, Math.round((before + during) * 24000));
        if (keep > 0) {
          const heard = entry.float32.slice(0, keep);
          for (let i = Math.round(before * 24000); i < keep; i++) {
            const progress = Math.min(1, (entry.startAt + i / 24000 - t0) / trailSec);
            heard[i] *= 1 - (1 - TRAIL_OFF_END_GAIN) * Math.max(0, progress);
          }
          CallRecorder.recordBotPCM(heard, 24000);
        }
      }
    }
    scheduledSources = [];
    playbackGain = null; // the faded node goes with the trailing audio; the next reply gets a fresh one
    playbackNextTime = playbackCtx.currentTime;
  }

  function trailOffAudioElement(audioEl) {
    // <audio> playback (Speechify blobs, non-streaming TTS): same idea, done
    // by hand. preservesPitch=false makes playbackRate lower the pitch too.
    try {
      audioEl.preservesPitch = false;
      audioEl.mozPreservesPitch = false;
      audioEl.webkitPreservesPitch = false;
    } catch (e) {
      /* not supported -- pace still drops, pitch doesn't */
    }
    const routed = typeof audioEl.setToneVolume === "function";
    const startVolume = routed ? audioEl.toneVolume : audioEl.volume;
    const t0 = performance.now();
    const timer = setInterval(() => {
      const progress = Math.min(1, (performance.now() - t0) / TRAIL_OFF_MS);
      const v = Math.max(0, startVolume * (1 - (1 - TRAIL_OFF_END_GAIN) * progress));
      if (routed) audioEl.setToneVolume(v);
      else audioEl.volume = v;
      audioEl.playbackRate = 1 - (1 - TRAIL_OFF_END_RATE) * progress;
      if (progress >= 1 || audioEl.paused || audioEl.ended) {
        clearInterval(timer);
        audioEl.pause();
      }
    }, 30);
  }

  function stopAllPlayback() {
    // Each entry records itself to CallRecorder only ONCE -- either here
    // (trimmed to what actually played before being cut off) or in its own
    // onended (full chunk, on natural completion). Previously recordBotPCM()
    // ran unconditionally and up front in playChunk(), the instant a chunk
    // arrived, regardless of whether stop() below later cut its audible
    // playback short -- so an interrupted turn's exported call recording
    // kept the FULL chunk duration even though the user only heard part of
    // it. Reported live: "the audio stops... but the recorder still
    // captures it."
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
        // keepSamples === 0 means this chunk hadn't started playing at all
        // yet (still queued ahead in the gapless schedule) -- correctly
        // recorded as nothing, since nothing of it was ever heard.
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
    // Created lazily here, inside a WebSocket message handler -- outside the
    // direct call stack of the "Start Conversation" click -- so some browsers
    // hand back a context in "suspended" state under autoplay policy. A
    // suspended context's clock never advances: scheduled sources never
    // actually play, and onended never fires, so the UI gets stuck on
    // "Bot is speaking..." forever with no audible sound. resume() on an
    // already-running context is a harmless no-op, so just always call it.
    if (playbackCtx.state === "suspended") {
      playbackCtx.resume().catch(() => {});
    }
    if (scheduledSources.length === 0 && onStatus) onStatus("speaking", "Bot is speaking…");
    const int16 = new Int16Array(arrayBuffer);
    let float32 = new Float32Array(int16.length);
    for (let i = 0; i < int16.length; i++) float32[i] = int16[i] / 32768;
    if (toneProcessor) float32 = toneProcessor.process(float32);
    const buffer = playbackCtx.createBuffer(1, float32.length, 24000);
    buffer.getChannelData(0).set(float32);
    const src = playbackCtx.createBufferSource();
    src.buffer = buffer;
    src.connect(currentPlaybackGain());
    const startAt = Math.max(playbackNextTime, playbackCtx.currentTime);
    src.start(startAt);
    playbackNextTime = startAt + buffer.duration;
    const entry = { src, startAt, float32, recorded: false };
    scheduledSources.push(entry);
    replyEntries.push(entry);
    src.onended = () => {
      // Recorded here, on natural (uninterrupted) completion -- not up
      // front at scheduling time. See stopAllPlayback() above for the
      // interrupted case and why this moved.
      if (!entry.recorded) {
        entry.recorded = true;
        CallRecorder.recordBotPCM(entry.float32, 24000);
      }
      scheduledSources = scheduledSources.filter((e) => e !== entry);
      botAudioEndedAt = performance.now();
      if (scheduledSources.length === 0 && onStatus) onStatus("listening", "Listening…");
    };
  }

  async function start({ systemPrompt, llmProvider, ttsProvider: ttsProviderArg, sttProvider, ttsVoice, ttsModel, speculativeLlm, fillerSounds, fillerVoice, micGate, naturalInterrupt, casualSpeech, numbersInEnglish, callbackBooking, offTopicHandling, voiceTone, callbacks }) {
    onTurnComplete = callbacks.onTurnComplete;
    onStatus = callbacks.onStatus;
    onTranscriptStart = callbacks.onTranscriptStart;
    ttsProvider = ttsProviderArg;
    suppressIncomingAudio = false;
    bargeInLoudStreak = 0;
    blobQueue = [];
    fillerSoundsEnabled = !!fillerSounds;
    FILLER_CLIPS = FILLER_CLIP_SETS[fillerVoice] || FILLER_CLIP_SETS.gnani;
    micGateEnabled = !!micGate && sttProvider === "sarvam";
    echoGateEnabled = sttProvider === "elevenlabs";
    botAudioEndedAt = -1e9;
    naturalInterruptEnabled = !!naturalInterrupt;
    toneProcessor = voiceTone ? VoiceTone.processor(voiceTone) : null; // fresh filter state per call
    resetReplyLog();
    VoiceTone.prime(voiceTone || null); // runs inside the Start click, so autoplay rules allow it
    micGateHangover = 0;
    micPreroll = [];
    lastMicSendAt = performance.now();
    stopFillerLoop();
    fillerPlayCount = 0;
    userIsSpeaking = false;
    quietStreak = 0;
    loudChunkCount = 0;
    midSpeechFillersFiredThisSegment = 0;
    lastFillerClipIndex = -1;

    ws = new WebSocket(backendWs("/ws/pipeline-stream"));
    ws.binaryType = "arraybuffer";

    ws.onopen = () => {
      ws.send(JSON.stringify({
        system_prompt: systemPrompt,
        llm_provider: llmProvider,
        tts_provider: ttsProvider,
        stt_provider: sttProvider,
        tts_voice: ttsVoice,
        tts_model: ttsModel,
        speculative_llm: !!speculativeLlm,
        casual_speech: !!casualSpeech,
        numbers_in_english: !!numbersInEnglish,
        callback_booking: !!callbackBooking,
        off_topic_handling: !!offTopicHandling,
        api_keys: window.VB_API_KEYS || undefined,
      }));
    };

    ws.onerror = () => {
      if (onStatus) onStatus("error", "Pipeline-stream connection error");
    };

    ws.onclose = () => {
      if (onStatus) onStatus("idle", "Disconnected");
    };

    ws.onmessage = async (event) => {
      if (event.data instanceof ArrayBuffer) {
        if (suppressIncomingAudio) return; // stray tail from the turn we just interrupted -- see suppressIncomingAudio above
        // PCM streaming providers: pipelined, each frame is a raw 24kHz
        // PCM16 chunk to schedule gaplessly. Blob streaming providers
        // (Speechify): each message is one complete small MP3 per sentence,
        // queued and played via <audio> elements. Gemini TTS: non-streaming
        // fallback, one complete WAV per turn, played as a plain Audio
        // element. Routed through routeBotAudioChunk() so a filler clip
        // still playing gets to finish cleanly instead of being cut off
        // right as the bot's real voice starts.
        const playFn = STREAMING_PCM_PROVIDERS.has(ttsProvider)
          ? playChunk
          : STREAMING_BLOB_PROVIDERS.has(ttsProvider)
            ? playQueuedBlob
            : playTurnAudio;
        routeBotAudioChunk(event.data, playFn);
        return;
      }
      const msg = JSON.parse(event.data);
      if (msg.type === "ready") {
        await setupMicCapture();
        if (onStatus) onStatus("listening", "Listening…");
      } else if (msg.type === "speech_start") {
        // None of the realtime STT providers have a native "interrupted"
        // concept the way Gemini Live does -- any speech_start while the bot
        // is mid-reply is treated here as a barge-in.
        // Reported to the server too: before 2026-11-13 only the local
        // mic-level trigger told it, so a barge-in caught by the STT's own
        // VAD left the server believing the whole reply had been heard.
        reportBargeIn();
      } else if (msg.type === "transcript" && msg.role === "user") {
        suppressIncomingAudio = false; // a new turn's audio is legitimate again
        resetReplyLog(); // the next reply starts a fresh playback log
        currentTurnCard = onTranscriptStart ? onTranscriptStart(msg.text) : null;
        if (onStatus) onStatus("processing", "Thinking…");
      } else if (msg.type === "transcript_partial" && msg.role === "bot") {
        if (currentTurnCard) currentTurnCard.appendBotText(msg.text);
      } else if (msg.type === "turn_metrics") {
        if (onTurnComplete) onTurnComplete(msg.data, currentTurnCard);
        currentTurnCard = null;
      } else if (msg.type === "error") {
        stopFillerLoop();
        if (onStatus) onStatus("error", "Error: " + msg.message);
      }
    };
  }

  function stop() {
    stopFillerLoop();
    if (workletNode) workletNode.port.onmessage = null;
    if (micStream) micStream.getTracks().forEach((t) => t.stop());
    if (captureCtx) captureCtx.close().catch(() => {});
    if (currentBotAudio) {
      currentBotAudio.pause();
      currentBotAudio = null;
    }
    blobQueue = [];
    stopAllPlayback();
    if (playbackCtx) playbackCtx.close().catch(() => {});
    playbackCtx = null;
    playbackGain = null;
    playbackAnalyser = null;
    lastMicDb = -100;
    resetReplyLog();
    if (ws && ws.readyState === WebSocket.OPEN) ws.close();
    ws = null;
    micStream = null;
    captureCtx = null;
    workletNode = null;
    sendBuffer = new Float32Array(0);
  }

  return { start, stop, levels };
})();
