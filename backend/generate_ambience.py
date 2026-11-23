"""One-off generator for the office / call-centre background ambience loops
used by the "Background ambience" option (pipeline-stream.js). Run by hand
when the mixes change; not called at request time. Output goes to
frontend/ambience/ and is played from disk every call.

Each loop is built from layers rather than downloaded, so there is nothing
to license and every layer's level can be set exactly:
  - room tone: pink noise, low-passed like an air-conditioned room, plus a
    faint 50Hz mains hum (Indian mains frequency) and its 100Hz harmonic
  - distant colleagues: short call-centre lines synthesised with several
    Sarvam Bulbul v4 voices, then low-passed, smeared with a synthetic room
    reverb and placed at random times and levels, so they read as murmur,
    not words
  - keyboards: bursts of tiny filtered noise clicks at typing speed
  - (busier mixes) a faint, filtered phone ring somewhere on the floor

The end of each loop is cross-faded into its start, so it repeats without a
seam. Mono, 24kHz, 16-bit, same as the bot's own voice.

Usage:  python generate_ambience.py [--cache DIR]
"""
from __future__ import annotations

import argparse
import base64
import io
import os
import sys
import wave

import httpx
import numpy as np
from scipy import signal

sys.path.insert(0, os.path.dirname(__file__))
from dotenv import load_dotenv  # noqa: E402

load_dotenv(os.path.join(os.path.dirname(__file__), "..", ".env"))

SR = 16000  # ambience is all below ~6kHz; 16kHz halves the file size
OUT_DIR = os.path.join(os.path.dirname(__file__), "..", "frontend", "ambience")
FILE_TARGET_RMS_DB = -24  # loudest mix as stored; peaks stay under about -8 dBFS
LOOP_SECONDS = 90  # 45s was short enough for a listener to notice the repeat
XFADE_SECONDS = 3

VOICES = ["shubh_enhi_ads", "shubh_enhi_companion", "simran_enhi_customer", "simran_enhi_companion",
          "ishita_enhi_customer", "aayan_hi_conversational", "kavya_hi_conversational", "ritu_hi_conversation"]
LINES = [
    "जी सर, मैं आपकी पूरी मदद करूँगी, बस एक मिनट होल्ड कीजिए।",
    "आपका ऑर्डर नंबर बता दीजिए, मैं अभी चेक कर लेता हूँ।",
    "Thank you for calling, how may I help you today?",
    "जी मैम, आपका रिफंड तीन से पाँच दिन में आ जाएगा।",
    "Can you please confirm your registered mobile number?",
    "अच्छा अच्छा, मैं समझ गया, मैं इसे अभी अपडेट कर देता हूँ।",
    "हाँ जी, ये ऑफर आपके अकाउंट पर एक्टिव है।",
    "Sir, I am transferring your call to my senior, please stay on the line.",
    "जी, आपकी कंप्लेंट रजिस्टर हो गई है, टिकट नंबर नोट कर लीजिए।",
    "Okay ma'am, no problem, I will send you the details on WhatsApp.",
    "एक सेकंड सर, सिस्टम थोड़ा स्लो चल रहा है।",
    "आपका डिलीवरी एड्रेस वही है ना जो पिछली बार था?",
    "Is there anything else I can help you with today?",
    "जी बिल्कुल, मैं आपको अभी लिंक भेज देती हूँ।",
    "हैलो, क्या मेरी आवाज़ आ रही है? हैलो?",
    "Yes sir, your payment has been received successfully.",
    "मैम, आपको एक ओटीपी आया होगा, वो बता दीजिए प्लीज़।",
    "Sorry for the inconvenience sir, I completely understand.",
    "जी, आपका रिटर्न पिकअप कल सुबह तक हो जाएगा।",
    "Let me just check that for you, one moment please.",
    "आपने किस स्टोर से खरीदा था सर? लोकेशन बता दीजिए।",
    "हाँ हाँ, बिल्कुल, ये वाला साइज़ अभी स्टॉक में है।",
    "Could you spell your email address for me please?",
    "जी सर, मैं आपकी बात समझ रही हूँ, आप चिंता मत कीजिए।",
    "Your ticket has been escalated, you will get a call back.",
    "अच्छा, तो आपका नाम क्या है सर, पूरा नाम बताइए।",
    "मैम, ये ऑफर सिर्फ इस महीने के आखिर तक वैलिड है।",
    "Thank you so much for your patience, have a great day.",
]


# ------------------------------------------------------------------ helpers
def db(x: float) -> float:
    return 10 ** (x / 20)


def rms_db(x: np.ndarray) -> float:
    return 20 * np.log10(np.sqrt(np.mean(x ** 2)) + 1e-12)


def lowpass(x, hz, order=4):
    return signal.sosfilt(signal.butter(order, hz, "low", fs=SR, output="sos"), x)


def bandpass(x, lo, hi, order=3):
    return signal.sosfilt(signal.butter(order, [lo, hi], "band", fs=SR, output="sos"), x)


def pink(n, rng):
    # Voss-McCartney approximation via FFT 1/f shaping
    spec = np.fft.rfft(rng.standard_normal(n))
    f = np.fft.rfftfreq(n, 1 / SR)
    f[0] = f[1]
    spec /= np.sqrt(f)
    x = np.fft.irfft(spec, n)
    return x / np.max(np.abs(x))


def room_ir(rng, seconds=0.45, decay=0.12):
    """Synthetic small-office reverb: decaying noise, darker as it decays."""
    n = int(SR * seconds)
    t = np.arange(n) / SR
    ir = rng.standard_normal(n) * np.exp(-t / decay)
    ir = lowpass(ir, 3000)
    ir[0] = 1.0  # direct sound
    return ir / np.sqrt(np.sum(ir ** 2))


def tts(text, speaker, cache):
    os.makedirs(cache, exist_ok=True)
    key = f"{speaker}_{stable_hash_seed(text)}.wav"
    path = os.path.join(cache, key)
    if not os.path.exists(path):
        r = httpx.post("https://api.sarvam.ai/text-to-speech",
                       headers={"api-subscription-key": os.environ["SARVAM_API_KEY"]},
                       json={"text": text, "language_code": "hi-IN", "speaker": speaker, "model": "bulbul:v4-flash",
                             "speech_sample_rate": SR, "output_audio_codec": "wav"}, timeout=60)
        r.raise_for_status()
        with open(path, "wb") as fh:
            fh.write(base64.b64decode(r.json()["audios"][0]))
    with wave.open(path) as w:
        pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768
    return pcm


def stable_hash_seed(text):
    return sum(ord(c) * (i + 1) for i, c in enumerate(text)) % (2 ** 31)


# ------------------------------------------------------------------ layers
def room_tone(n, rng, level_db):
    x = lowpass(pink(n, rng), 900) + 0.2 * lowpass(rng.standard_normal(n), 180)  # AC rumble
    t = np.arange(n) / SR
    hum = 0.06 * np.sin(2 * np.pi * 50 * t) + 0.03 * np.sin(2 * np.pi * 100 * t + 0.7)
    x = x / np.sqrt(np.mean(x ** 2)) + hum / 0.05
    x *= 1 + 0.08 * np.sin(2 * np.pi * t / 11.0)  # very slow breathing of the AC
    return x / np.sqrt(np.mean(x ** 2)) * db(level_db)


def _clips(cache):
    return [tts(line, VOICES[i % len(VOICES)], cache) for i, line in enumerate(LINES)]


def _place(out, c, start):
    n = len(out)
    end = min(n, start + len(c))
    out[start:end] += c[: end - start]
    if start + len(c) > n:  # wrap so the loop stays dense at the seam
        rest = c[end - start:]
        out[: len(rest)] += rest


def _vary(c, rng):
    """A different-sounding person: speed (and with it pitch) +/- 12%."""
    rate = rng.uniform(0.88, 1.12)
    return signal.resample(c, int(len(c) / rate))


def _presence_cut(x, rng):
    # soften 600Hz-1kHz boxiness and the 2-4kHz band that makes words readable
    x = x - 0.35 * bandpass(x, 600, 1000)
    return x - 0.6 * bandpass(x, 1800, 4000)


def chatter(n, rng, cache, *, bed_voices, bed_db, near_voices, near_db, near_spread, cutoff_hz):
    """Distant colleagues on their own calls: clearly people, never words.
    The bed is many reversed, speed-shifted lines (reversed speech keeps the
    rhythm and tone of talk but has no words); the 'near' voices are a few
    forward lines, darker and quieter, so the room has some movement."""
    clips = _clips(cache)
    ir = room_ir(rng)
    avg_len = np.mean([len(c) for c in clips])
    bed = np.zeros(n)
    for _ in range(int(bed_voices * n / avg_len * 1.1)):
        c = _vary(clips[rng.integers(len(clips))][::-1], rng)
        c = lowpass(c, 1100 * rng.uniform(0.9, 1.1))
        c = signal.fftconvolve(c, ir)[: len(c) + len(ir) // 2]
        c *= db(rng.uniform(-6, 0)) / (np.sqrt(np.mean(c ** 2)) + 1e-9)
        _place(bed, c, rng.integers(0, n))
    bed *= db(bed_db) / (np.sqrt(np.mean(bed ** 2)) + 1e-9)
    near = np.zeros(n)
    for _ in range(int(near_voices * n / avg_len)):
        c = _vary(clips[rng.integers(len(clips))], rng)
        c = lowpass(c, cutoff_hz * rng.uniform(0.85, 1.15))
        c = signal.fftconvolve(c, ir)[: len(c) + len(ir) // 2]
        c *= db(near_db + rng.uniform(-near_spread, 0)) / (np.sqrt(np.mean(c ** 2)) + 1e-9)
        _place(near, c, rng.integers(0, n))
    return _presence_cut(bed + near, rng)


def keyboards(n, rng, typists, level_db):
    out = np.zeros(n)
    click_len = int(SR * 0.012)
    for _ in range(typists):
        pos = rng.integers(0, int(SR * 3))
        gain = db(level_db + rng.uniform(-8, 0))
        bright = rng.uniform(2500, 5000)
        while pos < n:
            burst_keys = rng.integers(5, 40)
            for _ in range(burst_keys):
                if pos + click_len >= n:
                    break
                k = rng.standard_normal(click_len) * np.exp(-np.arange(click_len) / (SR * rng.uniform(0.0015, 0.004)))
                k = bandpass(k, 900, bright)
                out[pos:pos + click_len] += k / (np.max(np.abs(k)) + 1e-9) * gain * rng.uniform(0.5, 1.0)
                pos += int(SR * rng.uniform(0.07, 0.22))
            pos += int(SR * rng.uniform(1.5, 7.0))
    return lowpass(out, 6000)


def phone_ring(n, rng, level_db, rings=1):
    """Indian-style ring (400+450Hz, 0.4s on / 0.2s off / 0.4s on / 2s off), far away."""
    out = np.zeros(n)
    t = np.arange(int(SR * 0.4)) / SR
    tone = np.sin(2 * np.pi * 400 * t) + np.sin(2 * np.pi * 450 * t)
    tone *= np.minimum(1, np.minimum(t, t[::-1]) / 0.02)
    ir = room_ir(rng, 0.6, 0.18)
    for _ in range(rings):
        pos = rng.integers(int(SR * 4), n - int(SR * 8))
        for _ in range(int(rng.integers(2, 4))):
            for off in (0, 0.6):
                s = pos + int(SR * off)
                out[s:s + len(tone)] += tone
            pos += int(SR * 3.0)
    out = signal.fftconvolve(bandpass(out, 350, 1800), ir)[:n]
    return out / (np.max(np.abs(out)) + 1e-9) * db(level_db)


def make_loop(seed, cache, *, room_db, bed_voices, bed_db, near_voices, near_db, near_spread, cutoff, typists, key_db, ring_db=None):
    rng = np.random.default_rng(seed)
    n = int(SR * (LOOP_SECONDS + XFADE_SECONDS))
    mix = room_tone(n, rng, room_db)
    mix += chatter(n, rng, cache, bed_voices=bed_voices, bed_db=bed_db, near_voices=near_voices,
                   near_db=near_db, near_spread=near_spread, cutoff_hz=cutoff)
    if typists:
        mix += keyboards(n, rng, typists, key_db)
    if ring_db is not None:
        mix += phone_ring(n, rng, ring_db)
    # seamless loop: cross-fade the extra tail into the head
    x = int(SR * XFADE_SECONDS)
    ramp = np.linspace(0, 1, x)
    body = mix[: n - x].copy()
    body[:x] = body[:x] * ramp + mix[n - x:] * (1 - ramp)
    return body


def write_wav(path, x):
    pcm = np.clip(x, -1, 1)
    pcm = (pcm * 32767).astype(np.int16)
    with wave.open(path, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR); w.writeframes(pcm.tobytes())


# Overall levels are deliberately far below the bot's voice (Bulbul speech
# sits around -20 dBFS RMS): ambience should be noticed, not listened to.
MIXES = {
    # a few people on calls, mostly typing; the sparsest, faintest option
    "quiet-office": dict(seed=11, room_db=-53, bed_voices=3, bed_db=-55, near_voices=0.6, near_db=-58, near_spread=5,
                         cutoff=1300, typists=2, key_db=-47),
    # a working support floor: steady murmur, the odd nearer agent, keyboards, a distant ring
    "call-centre": dict(seed=23, room_db=-52, bed_voices=7, bed_db=-52, near_voices=1.5, near_db=-56, near_spread=6,
                        cutoff=1400, typists=3, key_db=-47, ring_db=-57),
    # a packed floor: dense murmur (Gemini's pick of the first round, now less boxy)
    "busy-floor": dict(seed=37, room_db=-51, bed_voices=12, bed_db=-48, near_voices=2.5, near_db=-54, near_spread=7,
                       cutoff=1400, typists=5, key_db=-48, ring_db=-57),
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache", default=os.path.join(os.path.dirname(__file__), ".ambience_cache"))
    ap.add_argument("--out", default=OUT_DIR)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    loops = {name: make_loop(cache=args.cache, **cfg) for name, cfg in MIXES.items()}
    # The mixes above were too quiet to hear on laptop speakers (-45 to -51
    # dBFS). Files are now stored loud, all raised by the SAME amount so the
    # loudest sits at FILE_TARGET_RMS_DB and the three keep their relative
    # levels; the page's level slider turns them down (or up) from there.
    boost = FILE_TARGET_RMS_DB - max(rms_db(x) for x in loops.values())
    for name, x in loops.items():
        x = x * db(boost)
        path = os.path.join(args.out, f"{name}.wav")
        write_wav(path, x)
        print(f"{name}: {len(x)/SR:.0f}s, overall {rms_db(x):.1f} dBFS RMS, peak {20*np.log10(np.max(np.abs(x))):.1f} dBFS -> {path}")


if __name__ == "__main__":
    main()
