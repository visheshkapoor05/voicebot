"""One-off generator for the filler/backchannel audio clips used by the
"filler sounds" feature (pipeline-stream.js). Run manually whenever the set
of phrases or voices changes -- not called at request time, not part of the
running app. Output is committed as static files under
frontend/filler-sounds/ and reused forever, per the explicit ask: generate
once, play from disk every session from then on.

Generates FIVE voice options, so the filler-sounds toggle can offer any of:
  - Gnani Timbre's "Nalini" voice (female, Hindi, friendly -- same voice
    already offered in the app's own Gnani TTS voice picker) -- the
    original/default, written as ji.wav / hanji.wav (unchanged filenames,
    so nothing that already references them breaks).
  - Fonada Klone V2 Flash's share_id 0S4sYOHe ("Raj") -- written as
    fonada-ji.wav / fonada-hanji.wav.
  - Sarvam Bulbul v4 Flash's "Simran" voice, BOTH speaker tones
    (simran_enhi_companion and simran_enhi_customer, by request
    2026-11-06) -- written as simran-companion-ji.wav /
    simran-companion-hanji.wav and simran-customer-ji.wav /
    simran-customer-hanji.wav. Sarvam's REST TTS returns a proper WAV
    (correct RIFF/data sizes, confirmed live), same fade/header treatment
    as the others.

    Flagged live (2026-11-06) as "very enthusiastic" for this use --
    that's a listening acknowledgement, not a line someone's excited to
    say, so SARVAM_FILLER_PACE/SARVAM_FILLER_TEMPERATURE below turn down
    the two levers bulbul:v4-flash actually exposes for this: `pace`
    (0.5-2.0, default 1.0) and `temperature` (0.01-1.0, default 0.6,
    Sarvam's own doc wording: controls expressiveness/variability).
    `pitch` and `loudness` are both documented as bulbul:v2-only --
    confirmed live they're silently ignored on v4-flash, so they're not
    used here. Tried measuring the difference with a crude autocorrelation
    pitch estimator first; the numbers were too noisy to prove anything
    either way, so this is tuned by the documented knobs and intent, not
    a measured result -- give it a listen and nudge the two constants
    below if it still sounds too lively (or now undershoots into flat).
  - Speechify Simba 3.5's "Pooja" voice (voice_id "pooja") -- added
    2026-11-06, written as pooja-ji.mp3 / pooja-hanji.mp3. Speechify's
    streaming endpoint returns MP3 (see SPEECHIFY_STREAM_URL in main.py),
    and this machine has no ffmpeg/MP3 decoder available (confirmed:
    `which ffmpeg` finds nothing, no pydub installed), so these two clips
    are saved as-is -- no fade-in/out and no WAV-header fix applied,
    unlike the other four, which are all PCM. Worth a listen for
    click/cutoff artifacts at the start or end; if they're audible, the
    fix would need decoding the MP3 first (e.g. installing ffmpeg).
Picked specifically so the filler clips sound like one consistent voice per
option, rather than whichever TTS provider happens to be active for the
real replies that session.
"""
from __future__ import annotations

import array
import base64
import os
import struct
import sys

import httpx

sys.path.insert(0, os.path.dirname(__file__))

from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(__file__), "..", ".env"))

from gnani_tts_client import GnaniTTSClient, GnaniTTSConfig, TTS_SAMPLE_RATE as GNANI_TTS_SAMPLE_RATE  # noqa: E402
from sarvam_client import TTS_SAMPLE_RATE as SARVAM_TTS_SAMPLE_RATE  # noqa: E402

OUT_DIR = os.path.join(os.path.dirname(__file__), "..", "frontend", "filler-sounds")

FONADA_SHARE_ID = "0S4sYOHe"  # "Raj"
FONADA_SAMPLE_RATE = 24000

SARVAM_TTS_URL = "https://api.sarvam.ai/text-to-speech"
SARVAM_FILLER_SPEAKERS = {
    "companion": "simran_enhi_companion",
    "customer": "simran_enhi_customer",
}
# See the long comment above for why these two are turned down from
# bulbul:v4-flash's defaults (pace=1.0, temperature=0.6).
SARVAM_FILLER_PACE = 0.9
SARVAM_FILLER_TEMPERATURE = 0.25

SPEECHIFY_STREAM_URL = "https://api.speechify.ai/v1/audio/stream"
SPEECHIFY_FILLER_MODEL = "simba-3.5"
SPEECHIFY_FILLER_VOICE = "pooja"  # "Pooja"

# Natural Hindi backchannel words -- same spirit as what a human says while
# listening on a call, not a full reply. By request (2026-11-04), back to
# single words ("ji" instead of "ji ji") despite the pitch issue found
# CONFIRMED LIVE on 2026-11-03 (an isolated "ji" came back from Gnani with
# an unnaturally high, questioning-sounding pitch -- a known TTS weak spot,
# very short inputs give the model no prosodic context to work with). Worth
# a listen after regenerating -- if the pitch issue resurfaces, the
# two-word-phrase fix is the known way back out of it.
PHRASES = {
    "ji": "जी",
    "hanji": "हाँ जी",
}


def _apply_fade(pcm_bytes: bytes, sample_rate: int, fade_in_ms: float = 8, fade_out_ms: float = 70) -> bytes:
    """Linear in/out fade applied directly to the 16-bit mono PCM samples.
    Without this, short-utterance synthesis starts and (especially) ends on
    a hard sample-value jump -- audible as an abrupt click/cutoff rather
    than a natural trail-off, flagged directly after the first listen on
    Gnani's clips; applied uniformly to both voices now for the same
    reason. fade_out is the dominant fix; fade_in is cheap insurance
    against the same click at onset. Pure Python (array module, no numpy)
    since these clips are tiny (well under a second) and this only ever
    runs once, manually, not at request time."""
    samples = array.array("h")
    samples.frombytes(pcm_bytes)
    n = len(samples)
    fade_in_n = min(n, int(sample_rate * fade_in_ms / 1000))
    fade_out_n = min(n, int(sample_rate * fade_out_ms / 1000))
    for i in range(fade_in_n):
        samples[i] = int(samples[i] * (i / fade_in_n))
    for i in range(fade_out_n):
        idx = n - 1 - i
        samples[idx] = int(samples[idx] * (i / fade_out_n))
    return samples.tobytes()


def _fix_wav_header(wav_bytes: bytes) -> bytes:
    """Gnani's REST TTS response has the RIFF chunk size and data chunk
    size fields both set to the placeholder 0xFFFFFFFF instead of the real
    byte count (confirmed live 2026-10-30 -- see gnani_tts_client.py's
    _wav_duration_seconds(), which works around it by computing duration
    from payload size rather than trusting the header). That workaround is
    fine for the realtime pipeline, where nothing else reads this file back
    -- but these clips get written to disk once and loaded by a browser
    <audio> element every session from then on, so patch the header with
    the real sizes here rather than ship a file with technically-invalid
    RIFF/data chunk sizes and hope every browser is lenient about it.
    Fonada's /chunks WAV already has correct sizes (confirmed live
    2026-11-05), so this is a no-op for that voice -- harmless to run on
    both rather than branching on provider."""
    if len(wav_bytes) < 44:
        return wav_bytes
    data_size = len(wav_bytes) - 44
    fixed = bytearray(wav_bytes)
    struct.pack_into("<I", fixed, 4, 36 + data_size)  # RIFF chunk size
    struct.pack_into("<I", fixed, 40, data_size)  # data chunk size
    return bytes(fixed)


def _write_clip(name: str, wav_bytes: bytes, sample_rate: int, seconds: float) -> None:
    if len(wav_bytes) >= 44:
        header, pcm = wav_bytes[:44], wav_bytes[44:]
        wav_bytes = header + _apply_fade(pcm, sample_rate)
    wav_bytes = _fix_wav_header(wav_bytes)
    out_path = os.path.join(OUT_DIR, f"{name}.wav")
    with open(out_path, "wb") as f:
        f.write(wav_bytes)
    print(f"wrote {out_path} ({seconds:.2f}s, {len(wav_bytes)} bytes)")


def _write_mp3_clip(name: str, mp3_bytes: bytes, seconds: float) -> None:
    """No fade, no header fix -- see the MP3-specific note in the module
    docstring (no decoder available on this machine to touch the samples)."""
    out_path = os.path.join(OUT_DIR, f"{name}.mp3")
    with open(out_path, "wb") as f:
        f.write(mp3_bytes)
    print(f"wrote {out_path} ({seconds:.2f}s, {len(mp3_bytes)} bytes, unfaded)")


def generate_gnani() -> None:
    api_key = os.environ.get("GNANI_API_KEY") or os.environ.get("GNANI_STT_API_KEY", "")
    if not api_key:
        print("skipping Gnani Nalini filler clips -- GNANI_API_KEY (or GNANI_STT_API_KEY) not set")
        return
    client = GnaniTTSClient(GnaniTTSConfig(api_key=api_key, voice="Nalini"))
    for name, text in PHRASES.items():
        result = client.synthesize(text)
        _write_clip(name, result.audio_wav, GNANI_TTS_SAMPLE_RATE, result.audio_seconds)


def generate_fonada() -> None:
    api_key = os.environ.get("FONADA_API_KEY", "")
    if not api_key:
        print("skipping Fonada Raj filler clips -- FONADA_API_KEY not set")
        return
    for name, text in PHRASES.items():
        resp = httpx.post(
            "https://api.fonada.ai/v1/voice-clone/chunks",
            headers={"Authorization": f"Bearer {api_key}"},
            data={"model": "klone_v2_flash", "text": text, "language": "hi", "share_id": FONADA_SHARE_ID},
            timeout=30.0,
        )
        if resp.status_code != 200:
            print(f"Fonada TTS failed for {name!r}: {resp.status_code} {resp.text[:200]!r}")
            continue
        wav_bytes = resp.content
        seconds = max(0, len(wav_bytes) - 44) / (FONADA_SAMPLE_RATE * 2)
        _write_clip(f"fonada-{name}", wav_bytes, FONADA_SAMPLE_RATE, seconds)


def generate_sarvam() -> None:
    api_key = os.environ.get("SARVAM_API_KEY", "")
    if not api_key:
        print("skipping Sarvam Simran filler clips -- SARVAM_API_KEY not set")
        return
    for tone, speaker in SARVAM_FILLER_SPEAKERS.items():
        for name, text in PHRASES.items():
            resp = httpx.post(
                SARVAM_TTS_URL,
                headers={"api-subscription-key": api_key, "Content-Type": "application/json"},
                json={
                    "text": text,
                    "language_code": "hi-IN",
                    "speaker": speaker,
                    "model": "bulbul:v4-flash",
                    "speech_sample_rate": SARVAM_TTS_SAMPLE_RATE,
                    "output_audio_codec": "wav",
                    "pace": SARVAM_FILLER_PACE,
                    "temperature": SARVAM_FILLER_TEMPERATURE,
                },
                timeout=30.0,
            )
            if resp.status_code != 200:
                print(f"Sarvam TTS failed for {tone}/{name!r}: {resp.status_code} {resp.text[:200]!r}")
                continue
            wav_bytes = base64.b64decode((resp.json().get("audios") or [""])[0])
            if not wav_bytes:
                print(f"Sarvam TTS returned no audio for {tone}/{name!r}")
                continue
            seconds = max(0, len(wav_bytes) - 44) / (SARVAM_TTS_SAMPLE_RATE * 2)
            _write_clip(f"simran-{tone}-{name}", wav_bytes, SARVAM_TTS_SAMPLE_RATE, seconds)


def generate_speechify() -> None:
    api_key = os.environ.get("SPEECHIFY_API_KEY", "")
    if not api_key:
        print("skipping Speechify Pooja filler clips -- SPEECHIFY_API_KEY not set")
        return
    for name, text in PHRASES.items():
        resp = httpx.post(
            SPEECHIFY_STREAM_URL,
            headers={"Authorization": f"Bearer {api_key}"},
            json={"input": text, "voice_id": SPEECHIFY_FILLER_VOICE, "model": SPEECHIFY_FILLER_MODEL},
            timeout=30.0,
        )
        if resp.status_code != 200:
            print(f"Speechify TTS failed for {name!r}: {resp.status_code} {resp.content[:200]!r}")
            continue
        mp3_bytes = resp.content
        # Bitrate-estimated duration, same assumption used live in main.py
        # (SPEECHIFY_ASSUMED_BITRATE_BYTES_PER_SEC) -- MP3 bytes don't map to
        # duration the simple way raw PCM does, and nothing here decodes it.
        seconds = len(mp3_bytes) / (128_000 / 8)
        _write_mp3_clip(f"pooja-{name}", mp3_bytes, seconds)


def generate_elevenlabs() -> None:
    """ElevenLabs Flash v2.5, in the voice set by ELEVENLABS_VOICE_ID (Tara, once the account is on a
    paid plan: library voices are refused with HTTP 402 on the free plan). Written as
    elevenlabs-ji.wav / elevenlabs-hanji.wav, so re-running this after changing the voice replaces them."""
    from elevenlabs_client import ElevenLabsAPIError, ElevenLabsClient, TTS_SAMPLE_RATE as EL_RATE
    api_key = os.environ.get("ELEVENLABS_API_KEY", "")
    voice = os.environ.get("ELEVENLABS_VOICE_ID", "3ASzHLgF5ivYU8p8b79n")
    if not api_key:
        print("skipping ElevenLabs filler clips -- ELEVENLABS_API_KEY not set")
        return
    client = ElevenLabsClient(api_key, voice)
    for name, text in PHRASES.items():
        try:
            result = client.synthesize(text)
        except ElevenLabsAPIError as exc:
            print(f"ElevenLabs TTS failed for {name!r} (voice {voice}): {exc}")
            return
        _write_clip(f"elevenlabs-{name}", result.audio_wav, EL_RATE, result.audio_seconds)
    print(f"ElevenLabs filler clips written in voice {voice}")


def main() -> None:
    os.makedirs(OUT_DIR, exist_ok=True)
    if len(sys.argv) > 1 and sys.argv[1] == "elevenlabs":
        generate_elevenlabs()  # only this voice: `python generate_filler_sounds.py elevenlabs`
        return
    generate_gnani()
    generate_fonada()
    generate_sarvam()
    generate_speechify()
    generate_elevenlabs()


if __name__ == "__main__":
    main()
