// Background ambience (opt-in): a quiet office / call-centre bed that plays
// from the moment a call starts until it ends, under everything else, so the
// bot sounds like a person sitting on a support floor rather than in a
// studio. The loops are pre-made by backend/generate_ambience.py (room tone,
// unintelligible distant colleagues, keyboards, a far-off phone) and live in
// frontend/ambience/. Each is 90s and cross-faded at the seam, so it loops
// without a jump; every call starts at a random point in it.
//
// Deliberately separate from the bot's voice: its own AudioContext and gain,
// never routed through pipeline-stream.js's playback, so isBotSpeaking(), the
// barge-in detector and the fillers never see it, and it is not written to
// the exported call recording (which stays exactly what was said).
//
// Levels: the files are stored loud (RMS below, as printed by the
// generator) and the page's 0-100 level slider maps onto a 52 dB range of
// gain, from practically silent (0) to louder than the bot itself (100).
// Bulbul's speech sits around -14 dBFS RMS. The first version played at
// -45 to -51 dBFS and was inaudible on laptop speakers (flagged 2026-11-12);
// the default is now about 15 dB louder. A limiter after the gain keeps the
// loud end from clipping. Through laptop speakers the mic can pick it up --
// echoCancellation should remove it, but if the mic gate stays open or
// barge-in misfires, turn it down or use headphones.
const Ambience = (() => {
  const FADE_IN_S = 2.0;
  const FADE_OUT_S = 0.6;
  const MIN_GAIN_DB = -40; // slider 0
  const MAX_GAIN_DB = 12; // slider 100
  const BOT_SPEECH_DBFS = -14;
  const FILE_RMS_DBFS = { "quiet-office": -29.2, "call-centre": -26.9, "busy-floor": -24.0 };
  // Ducking: through laptop speakers the mic hears the ambience, and it is
  // made of distant VOICES, so Sarvam's voice detector never heard the 0.3s
  // of silence that ends the caller's turn (reported 2026-11-13). While the
  // caller is talking, and until the bot's reply starts, the ambience drops
  // by DUCK_DB; it comes back up under the bot's voice. On a real phone call
  // this isn't needed (the ambience would be mixed into the bot's outgoing
  // audio, never played into the caller's room), and with headphones neither.
  const DUCK_DB = -24;
  const DUCK_DOWN_S = 0.05; // fast: the end-of-turn silence must already be quiet
  const DUCK_UP_S = 0.35; // gentle return under the bot's voice
  const DUCK_FAILSAFE_MS = 8000; // if no reply comes, don't stay quiet forever
  let ctx = null;
  let gain = null;
  let duckNode = null;
  let ducked = false;
  let failsafe = null;
  let limiter = null;
  let src = null;
  let current = null;
  let target = 1.0;
  const cache = {};

  function gainDb(level) {
    return MIN_GAIN_DB + (MAX_GAIN_DB - MIN_GAIN_DB) * Math.min(100, Math.max(0, level)) / 100;
  }

  // For the label: how far under the bot's voice this sound sits at `level`.
  function dbUnderBot(name, level) {
    return BOT_SPEECH_DBFS - ((FILE_RMS_DBFS[name] ?? -27) + gainDb(level));
  }

  function levelToGain(level) {
    return level <= 0 ? 0 : Math.pow(10, gainDb(level) / 20);
  }

  async function load(name) {
    if (cache[name]) return cache[name];
    const resp = await fetch(`ambience/${name}.wav`);
    if (!resp.ok) throw new Error(`Could not load ambience "${name}"`);
    cache[name] = await ctx.decodeAudioData(await resp.arrayBuffer());
    return cache[name];
  }

  // Call synchronously from the Start click (before any await) so the
  // browser's autoplay rules allow the context to run.
  function prime() {
    if (!ctx) ctx = new (window.AudioContext || window.webkitAudioContext)();
    if (ctx.state === "suspended") ctx.resume().catch(() => {});
  }

  // level: 0-100 from the page's slider (see gainDb()).
  async function start(name, level) {
    stop(true);
    prime();
    const buffer = await load(name);
    current = name;
    target = levelToGain(level);
    if (!limiter) {
      limiter = ctx.createDynamicsCompressor();
      limiter.threshold.value = -6;
      limiter.knee.value = 0;
      limiter.ratio.value = 20;
      limiter.attack.value = 0.003;
      limiter.release.value = 0.1;
      limiter.connect(ctx.destination);
    }
    gain = ctx.createGain();
    gain.gain.setValueAtTime(0, ctx.currentTime);
    gain.gain.linearRampToValueAtTime(target, ctx.currentTime + FADE_IN_S);
    duckNode = ctx.createGain();
    duckNode.gain.value = 1;
    ducked = false;
    gain.connect(duckNode);
    duckNode.connect(limiter);
    src = ctx.createBufferSource();
    src.buffer = buffer;
    src.loop = true;
    src.connect(gain);
    src.start(0, Math.random() * buffer.duration);
  }

  function setLevel(level) {
    target = levelToGain(level);
    if (gain && ctx) gain.gain.setTargetAtTime(target, ctx.currentTime, 0.1);
  }

  function stop(immediate = false) {
    if (!src || !ctx) return;
    const s = src, g = gain;
    src = null; gain = null; duckNode = null; ducked = false;
    clearTimeout(failsafe);
    const t = ctx.currentTime;
    const end = immediate ? t + 0.02 : t + FADE_OUT_S;
    g.gain.cancelScheduledValues(t);
    g.gain.setValueAtTime(g.gain.value, t);
    g.gain.linearRampToValueAtTime(0, end);
    s.stop(end + 0.01);
    s.onended = () => g.disconnect();
  }

  // Called on every sign the caller is talking (cheap to call repeatedly:
  // it only re-arms the failsafe).
  function duck() {
    if (!duckNode || !ctx) return;
    if (!ducked) {
      ducked = true;
      duckNode.gain.cancelScheduledValues(ctx.currentTime);
      duckNode.gain.setTargetAtTime(Math.pow(10, DUCK_DB / 20), ctx.currentTime, DUCK_DOWN_S / 3);
    }
    clearTimeout(failsafe);
    failsafe = setTimeout(unduck, DUCK_FAILSAFE_MS);
  }

  // Called when the bot's reply starts playing.
  function unduck() {
    clearTimeout(failsafe);
    failsafe = null;
    if (!duckNode || !ctx || !ducked) return;
    ducked = false;
    duckNode.gain.cancelScheduledValues(ctx.currentTime);
    duckNode.gain.setTargetAtTime(1, ctx.currentTime, DUCK_UP_S / 3);
  }

  function isDucked() {
    return ducked;
  }

  function isPlaying() {
    return src !== null;
  }

  return { prime, start, stop, setLevel, isPlaying, dbUnderBot, duck, unduck, isDucked };
})();
