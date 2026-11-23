"""Audio logic for phone calls: a Python port of what frontend/pipeline-stream.js
does around the realtime pipeline, so a phone call behaves like the browser
page. No network code in here, which keeps every piece testable.

The browser page does five things besides talking to /ws/pipeline-stream, and
each has a counterpart here, with the SAME constants (kept in step by hand):
  MicGate         send the caller's audio only around speech (cuts STT billing)
  BargeInDetector the caller talking over the bot (loud for 0.3 s)
  FillerController  "ji" / "hanji" while the caller talks and just after
  Playout         the bot's voice, paced in real time, with trail-off on an
                  interruption, the "heard" report, fillers held back for,
                  headset-voice filtering and the background ambience
  (voice tone)    ToneFilter, using the very coefficients voice-tone.js uses

Rates: a phone call is 8 kHz 16-bit mono in 20 ms frames (Asterisk AudioSocket).
The STT wants 16 kHz in 100 ms chunks; the bot's voice arrives at 24 kHz.
"""

from __future__ import annotations

import io
import json
import math
import os
import random
import wave
from collections import deque

import numpy as np
from scipy import signal

PHONE_RATE = 8000
BOT_RATE = 24000
STT_RATE = 16000
FRAME_SAMPLES = 160  # 20 ms at 8 kHz
CHUNK_SAMPLES = 800  # 100 ms at 8 kHz: one "mic chunk", the size the browser sends

# ---- the same numbers as frontend/pipeline-stream.js -----------------------------
BARGE_IN_DBFS = -35.0
BARGE_IN_SUSTAIN_CHUNKS = 3
TRAIL_OFF_S = 0.45
TRAIL_END_GAIN = 0.15
TRAIL_END_RATE = 0.9
MIC_GATE_DBFS = -45.0
MIC_GATE_HANGOVER_CHUNKS = 12
MIC_GATE_PREROLL_CHUNKS = 3
MIC_GATE_KEEPALIVE_S = 15.0
FILLER_MAX_PLAYS = 6
FILLER_VOLUME = 1.0
MID_SPEECH_FILLER_VOLUME = FILLER_VOLUME * 0.7
FILLER_END_WAIT_S = 0.5
SPEECH_DROP_SUSTAIN_CHUNKS = 3
POST_SPEECH_FILLER_DELAY_S = 1.2
MID_SPEECH_CHUNKS = 20
# Ambience level slider (0-100) -> gain, as in ambience.js
AMBIENCE_MIN_GAIN_DB = -40.0
AMBIENCE_MAX_GAIN_DB = 12.0
AMBIENCE_FADE_IN_S = 2.0


def dbfs(x: np.ndarray) -> float:
    """Loudness of a block of float samples in [-1, 1], as the browser computes it
    (RMS, 0 dBFS = full scale)."""
    x = np.asarray(x, dtype=np.float32)
    rms = float(np.sqrt(np.mean(x * x))) if len(x) else 0.0
    return 20.0 * math.log10(rms) if rms > 0 else -120.0


def dbfs16(pcm: np.ndarray) -> float:
    """Same, for 16-bit samples."""
    return dbfs(np.asarray(pcm, dtype=np.float32) / 32768.0)


# ---------------------------------------------------------------- resampling

class Upsampler2x:
    """8 kHz -> 16 kHz for the STT, linear, carrying one sample across blocks so
    block edges leave no click. A phone line has nothing above 4 kHz to alias."""

    def __init__(self) -> None:
        self.last = 0.0

    def process(self, x: np.ndarray) -> np.ndarray:
        x = x.astype(np.float32)
        if not len(x):
            return x
        prev = np.concatenate(([self.last], x[:-1]))
        out = np.empty(len(x) * 2, np.float32)
        out[0::2] = (prev + x) * 0.5
        out[1::2] = x
        self.last = float(x[-1])
        return out


class Downsampler24to8:
    """24 kHz -> 8 kHz for the phone: a steep low-pass, then every third sample,
    with filter state and sample phase carried across blocks (no clicks where the
    TTS chunks join)."""

    def __init__(self) -> None:
        self.sos = signal.butter(8, 3600, "low", fs=BOT_RATE, output="sos")
        self.zi = np.zeros((self.sos.shape[0], 2))
        self.phase = 0

    def process(self, x: np.ndarray) -> np.ndarray:
        if not len(x):
            return x.astype(np.float32)
        y, self.zi = signal.sosfilt(self.sos, x.astype(np.float64), zi=self.zi)
        idx = np.arange(self.phase, len(y), 3)
        self.phase = (int(idx[-1]) + 3 - len(y)) if len(idx) else self.phase - len(y)
        return y[idx].astype(np.float32)


def decode_bot_audio(data: bytes) -> np.ndarray:
    """One binary message from the pipeline -> int16 samples at 24 kHz. Raw PCM for
    Sarvam/Gnani/Fonada; a whole WAV for the Gemini TTS fallback. (Speechify sends
    MP3, which this machine cannot decode: the page refuses that choice for calls.)"""
    if data[:4] == b"RIFF":
        w = wave.open(io.BytesIO(data))
        pcm = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2")
        if w.getnchannels() > 1:
            pcm = pcm[:: w.getnchannels()]
        rate = w.getframerate()
        if rate != BOT_RATE:
            g = math.gcd(rate, BOT_RATE)
            pcm = signal.resample_poly(pcm.astype(np.float32), BOT_RATE // g, rate // g).astype(np.int16)
        return pcm
    return np.frombuffer(data[: len(data) // 2 * 2], dtype="<i2")


# ---------------------------------------------------------------- headset voice

def load_tone_presets(path: str) -> dict:
    """The presets (filter coefficients) voice-tone.js carries, so a phone call
    sounds like the browser: single source, generated by generate_voice_tone.py."""
    text = open(path, encoding="utf-8").read()
    start = text.index("const PRESETS = ") + len("const PRESETS = ")
    return json.JSONDecoder().raw_decode(text[start:])[0]


class ToneFilter:
    """voice-tone.js's processor(): biquads, soft saturation, make-up gain; at 24 kHz."""

    def __init__(self, preset: dict) -> None:
        self.sos = np.array(preset["sos"], dtype=np.float64)
        self.drive = float(preset["drive"])
        self.makeup = float(preset["makeup"])
        self.zi = np.zeros((self.sos.shape[0], 2))

    def process(self, x: np.ndarray) -> np.ndarray:
        y, self.zi = signal.sosfilt(self.sos, x.astype(np.float64), zi=self.zi)
        if self.drive > 0:
            y = np.tanh(self.drive * y) / math.tanh(self.drive)
        return (y * self.makeup).astype(np.float32)


# ---------------------------------------------------------------- caller side

class MicGate:
    """sendMicChunk() in pipeline-stream.js: Sarvam bills every second it receives,
    so only audio around speech goes up. Loud chunk -> send, and keep sending for
    12 chunks (1.2 s: it has to outlast the STT's end-of-speech silence); quieter
    chunks wait in a 3-chunk pre-roll so a first syllable is not clipped; a
    keep-alive goes up every 15 s."""

    def __init__(self, enabled: bool, now: float) -> None:
        self.enabled = enabled
        self.hangover = 0
        self.preroll: deque[bytes] = deque(maxlen=MIC_GATE_PREROLL_CHUNKS)
        self.last_send = now

    def process(self, chunk: bytes, level_dbfs: float, now: float) -> tuple[list[bytes], bool]:
        """-> (binary messages to send, whether to send a keep-alive)."""
        if not self.enabled:
            return [chunk], False
        if level_dbfs > MIC_GATE_DBFS:
            self.hangover = MIC_GATE_HANGOVER_CHUNKS
        if self.hangover > 0:
            self.hangover -= 1
            out = list(self.preroll) + [chunk]
            self.preroll.clear()
            self.last_send = now
            return out, False
        self.preroll.append(chunk)
        if now - self.last_send >= MIC_GATE_KEEPALIVE_S:
            self.last_send = now
            return [], True
        return [], False


class BargeInDetector:
    """handleMicLevel(): the bot is speaking and the caller is louder than
    -35 dBFS for 3 chunks in a row (0.3 s)."""

    def __init__(self, threshold: float = BARGE_IN_DBFS) -> None:
        self.threshold = threshold
        self.streak = 0

    def update(self, level_dbfs: float, bot_speaking: bool) -> bool:
        if not bot_speaking or level_dbfs <= self.threshold:
            self.streak = 0
            return False
        self.streak += 1
        if self.streak < BARGE_IN_SUSTAIN_CHUNKS:
            return False
        self.streak = 0
        return True


class FillerController:
    """handleUserSpeechLevel() + playOneFiller(): while the caller talks, a quieter
    filler every 2 s (20 loud chunks); 1.2 s after they stop (3 quiet chunks), one at
    full volume. Clips strictly alternate, at most 6 per cycle, never two at once,
    and nothing while the bot is speaking."""

    def __init__(self, enabled: bool, clip_count: int, threshold: float = BARGE_IN_DBFS) -> None:
        self.enabled = enabled and clip_count > 0
        self.clip_count = clip_count
        self.threshold = threshold
        self.play_count = 0
        self.last_clip = -1
        self.user_speaking = False
        self.quiet_streak = 0
        self.loud_chunks = 0
        self.mid_fired = 0
        self.post_deadline: float | None = None

    def reset_cycle(self) -> None:
        self.play_count = 0
        self.loud_chunks = 0
        self.mid_fired = 0

    def cancel_timer(self) -> None:
        self.post_deadline = None

    def _play(self, volume: float, filler_active: bool) -> tuple[int, float] | None:
        if self.play_count >= FILLER_MAX_PLAYS or filler_active:
            return None
        self.play_count += 1
        self.last_clip = (self.last_clip + 1) % self.clip_count
        return self.last_clip, volume

    def on_chunk(self, level_dbfs: float, bot_speaking: bool, now: float, filler_active: bool) -> tuple[int, float] | None:
        if bot_speaking:
            return None  # about the gap before the reply; barge-in covers the rest
        if level_dbfs > self.threshold:
            self.quiet_streak = 0
            if not self.user_speaking:
                self.mid_fired = 0
            self.loud_chunks += 1
            self.user_speaking = True
            self.cancel_timer()  # still mid-utterance: a pending post-drop filler does not fire
            if self.enabled:
                due = self.loud_chunks // MID_SPEECH_CHUNKS
                if due > self.mid_fired:
                    self.mid_fired = due
                    return self._play(MID_SPEECH_FILLER_VOLUME, filler_active)
            return None
        if not self.user_speaking:
            return None
        self.quiet_streak += 1
        if self.quiet_streak < SPEECH_DROP_SUSTAIN_CHUNKS:
            return None
        self.quiet_streak = 0
        self.user_speaking = False
        self.loud_chunks = 0
        if self.enabled:
            self.post_deadline = now + POST_SPEECH_FILLER_DELAY_S
        return None

    def due(self, now: float, filler_active: bool) -> tuple[int, float] | None:
        """The post-drop filler, once its 1.2 s are up."""
        if self.post_deadline is not None and now >= self.post_deadline:
            self.post_deadline = None
            return self._play(FILLER_VOLUME, filler_active)
        return None


# ---------------------------------------------------------------- bot side

def build_trail(src: np.ndarray) -> np.ndarray:
    """What the caller hears after interrupting the bot: not a dead stop but about
    one more word, its volume falling to 15% and its pace and pitch to 0.9 (resampled,
    like the browser's playbackRate ramp), then a 30 ms fade to silence."""
    sr = PHONE_RATE
    T, r_end, ramp = TRAIL_OFF_S, TRAIL_END_RATE, 0.03
    n_out = int((T + ramp) * sr)
    t = np.arange(n_out) / sr
    pos = np.where(t <= T, t - (1 - r_end) * t * t / (2 * T), (T - (1 - r_end) * T / 2) + r_end * (t - T))
    idx = pos * sr
    idx = idx[idx <= len(src) - 1]
    n = len(idx)
    if n == 0:
        return np.zeros(0, np.float32)
    out = np.interp(idx, np.arange(len(src)), src)
    tt = t[:n]
    gain = np.where(tt <= T, 1 - (1 - TRAIL_END_GAIN) * tt / T, TRAIL_END_GAIN * np.clip(1 - (tt - T) / ramp, 0, 1))
    return (out * gain).astype(np.float32)


def soft_limit(x: np.ndarray, knee: float = 0.8) -> np.ndarray:
    a = np.abs(x)
    over = a > knee
    if not np.any(over):
        return x
    y = x.copy()
    y[over] = np.sign(x[over]) * (knee + (1 - knee) * np.tanh((a[over] - knee) / (1 - knee)))
    return y


def ambience_gain(level: float) -> float:
    if level <= 0:
        return 0.0
    level = min(100.0, level)
    return 10 ** ((AMBIENCE_MIN_GAIN_DB + (AMBIENCE_MAX_GAIN_DB - AMBIENCE_MIN_GAIN_DB) * level / 100) / 20)


class AmbienceLoop:
    """The office / call-centre bed (frontend/ambience/*.wav), mixed into the
    outgoing audio for the whole call. On a phone call it is part of what the bot
    sends, so it never reaches the caller's microphone: no ducking needed."""

    def __init__(self, wav_path: str, level: float, rng: random.Random | None = None) -> None:
        w = wave.open(wav_path)
        x = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
        rate = w.getframerate()
        g = math.gcd(rate, PHONE_RATE)
        self.loop = signal.resample_poly(x, PHONE_RATE // g, rate // g).astype(np.float32)
        self.gain = ambience_gain(level)
        self.pos = (rng or random).randrange(len(self.loop))  # a random start, as in the browser
        self.fade_total = int(AMBIENCE_FADE_IN_S * PHONE_RATE)
        self.fade_done = 0

    def next(self, n: int = FRAME_SAMPLES) -> np.ndarray:
        idx = (self.pos + np.arange(n)) % len(self.loop)
        self.pos = int((self.pos + n) % len(self.loop))
        out = self.loop[idx] * self.gain
        if self.fade_done < self.fade_total:
            ramp = np.clip((self.fade_done + np.arange(n)) / self.fade_total, 0, 1)
            out = out * ramp
            self.fade_done += n
        return out.astype(np.float32)


class Playout:
    """The phone's speaker: one 20 ms frame per tick(), forever, at real-time pace.
    Mixes the bot's voice (queued, so a burst from the TTS plays out at speaking
    speed), a filler clip, and the ambience. Tracks how much of the reply has been
    played, for the "heard" report (main.py's _heard_prefix)."""

    def __init__(self, tone: ToneFilter | None = None, ambience: AmbienceLoop | None = None, natural: bool = False,
                 lag_s: float = 0.25) -> None:
        self.tone = tone
        self.ambience = ambience
        self.natural = natural
        self.lag_samples24 = int(lag_s * BOT_RATE)  # time the audio spends in Asterisk, the network, the phone's buffer
        self.down = Downsampler24to8()
        self.fifo = np.zeros(0, np.float32)
        self.trailing = False
        self.emitted_8k = 0  # bot samples sent to the phone in this reply
        self.filler = np.zeros(0, np.float32)
        self.filler_pos = 0
        self.filler_volume = 1.0
        self.held_since: float | None = None

    # -- bot voice
    def push_bot(self, pcm24k: np.ndarray, now: float) -> None:
        if not len(pcm24k):
            return
        x = pcm24k.astype(np.float32) / 32768.0
        if self.tone:
            x = self.tone.process(x)
        self.fifo = np.concatenate((self.fifo, self.down.process(x)))
        self.trailing = False
        if self.filler_active() and self.held_since is None:
            self.held_since = now  # a filler is still playing: hold the reply back for it (max 0.5 s)

    def bot_speaking(self) -> bool:
        return len(self.fifo) > 0 and not self.trailing

    def reset_reply(self) -> None:
        self.emitted_8k = 0

    def heard_report(self) -> dict | None:
        """How much of the reply the caller has heard, in 24 kHz samples, trail-off
        included: the faded words are still heard."""
        trail = 0.0
        if self.natural:
            trail = min(TRAIL_OFF_S * (1 + TRAIL_END_RATE) / 2, len(self.fifo) / PHONE_RATE)
        played = max(0, self.emitted_8k * 3 - self.lag_samples24)
        return {"played_samples": int(played + trail * BOT_RATE)}

    def interrupt(self) -> None:
        """Stop the bot: the trail-off if natural interruptions are on, else at once."""
        if self.natural and len(self.fifo):
            self.fifo = build_trail(self.fifo)
            self.trailing = True
        else:
            self.fifo = np.zeros(0, np.float32)

    # -- filler
    def start_filler(self, samples8k: np.ndarray, volume: float) -> None:
        self.filler = samples8k.astype(np.float32)
        self.filler_pos = 0
        self.filler_volume = volume

    def filler_active(self) -> bool:
        return self.filler_pos < len(self.filler)

    # -- the clock
    def tick(self, now: float) -> tuple[bytes, bytes]:
        """-> (the frame to send to the phone, the bot's voice alone for the recording)."""
        bot = np.zeros(FRAME_SAMPLES, np.float32)
        holding = self.filler_active() and self.held_since is not None and (now - self.held_since) < FILLER_END_WAIT_S
        if not holding:
            self.held_since = None
            if len(self.fifo):
                n = min(FRAME_SAMPLES, len(self.fifo))
                bot[:n] = self.fifo[:n]
                self.fifo = self.fifo[n:]
                self.emitted_8k += n
                if not len(self.fifo):
                    self.trailing = False
        mixed = bot.copy()
        if self.filler_active():
            seg = self.filler[self.filler_pos:self.filler_pos + FRAME_SAMPLES] * self.filler_volume
            mixed[: len(seg)] += seg
            self.filler_pos += FRAME_SAMPLES
        if self.ambience:
            mixed += self.ambience.next()
        mixed = soft_limit(mixed)
        to_int16 = lambda a: (np.clip(a, -1, 1) * 32767).astype("<i2").tobytes()
        return to_int16(mixed), to_int16(bot)


def load_clip8k(wav_path: str) -> np.ndarray:
    """A filler clip (24 kHz WAV) as float 8 kHz samples."""
    w = wave.open(wav_path)
    x = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
    g = math.gcd(w.getframerate(), PHONE_RATE)
    return signal.resample_poly(x, PHONE_RATE // g, w.getframerate() // g).astype(np.float32)


FILLER_CLIP_FILES = {
    "gnani": ["ji.wav", "hanji.wav"],
    "fonada": ["fonada-ji.wav", "fonada-hanji.wav"],
    "sarvam-companion": ["simran-companion-ji.wav", "simran-companion-hanji.wav"],
    "sarvam-customer": ["simran-customer-ji.wav", "simran-customer-hanji.wav"],
    "elevenlabs": ["elevenlabs-ji.wav", "elevenlabs-hanji.wav"],
    # "speechify" (Pooja) is MP3: not available on calls
}
