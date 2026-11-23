"""Gnani Timbre REST TTS client, matching SarvamClient/GeminiClient's
synthesize() shape. Different Gnani product from Prisma (STT, wired directly
into main.py's /ws/pipeline-stream) -- same vachana.ai account/API key, but
a separate REST endpoint with its own request/response shape.

Protocol per docs.gnani.ai/api/TTS/tts-inference.md: POST a JSON body, get
RAW BINARY audio back (not JSON/base64 like Gemini's TTS, not a WAV wrapped
in a JSON array like Sarvam's) -- Content-Type varies by requested container,
here always requesting "wav" so the response body IS the WAV file directly.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

import requests

from sarvam_client import SynthesizeResult

TTS_URL = "https://api.vachana.ai/api/v1/tts/inference"
TTS_SAMPLE_RATE = 24000  # matches the browser playback rate already used elsewhere in this app


class GnaniTTSAPIError(RuntimeError):
    pass


@dataclass
class GnaniTTSConfig:
    api_key: str
    model: str = "timbre-v2.5"
    voice: str = "Poorvi"  # the catalog's dedicated Hinglish voice -- the closest fit for this bot
    language: str = "hi-IN"
    timeout_seconds: float = 20.0


class GnaniTTSClient:
    def __init__(self, config: GnaniTTSConfig):
        self._config = config
        self._session = requests.Session()

    def synthesize(self, text: str, voice: str | None = None) -> SynthesizeResult:
        if not text:
            return SynthesizeResult(audio_wav=b"", audio_seconds=0.0, latency_ms=0.0)
        body = {
            "text": text,
            "model": self._config.model,
            "voice": voice or self._config.voice,
            "language": self._config.language,
            "audio_config": {
                "sample_rate": TTS_SAMPLE_RATE,
                "num_channels": 1,
                "sample_width": 2,
                "encoding": "pcm_s16le",
                "container": "wav",
            },
        }
        t0 = time.perf_counter()
        try:
            resp = self._session.post(
                TTS_URL,
                headers={"X-API-Key-ID": self._config.api_key, "Content-Type": "application/json"},
                json=body,
                timeout=self._config.timeout_seconds,
            )
            resp.raise_for_status()
        except requests.RequestException as exc:
            detail = getattr(exc.response, "text", "") if getattr(exc, "response", None) is not None else ""
            raise GnaniTTSAPIError(f"TTS request failed: {exc} -- {detail}") from exc
        latency_ms = (time.perf_counter() - t0) * 1000
        wav_bytes = resp.content  # raw binary body IS the wav file -- no unwrapping needed
        audio_seconds = _wav_duration_seconds(wav_bytes)
        return SynthesizeResult(audio_wav=wav_bytes, audio_seconds=audio_seconds, latency_ms=latency_ms)


_WAV_HEADER_BYTES = 44  # standard canonical WAV header size (RIFF/WAVE/fmt /data chunks, no extra chunks)


def _wav_duration_seconds(wav_bytes: bytes) -> float:
    """Confirmed live (2026-10-30): Gnani's "wav" container writes a
    streaming-style header with BOTH the RIFF chunk size and the data chunk
    size set to the placeholder 0xFFFFFFFF instead of the real byte count --
    Python's `wave` module reads that as ~2.1 billion frames and computes a
    multi-hour duration. We dictated mono/16-bit/TTS_SAMPLE_RATE in the
    request, so compute duration directly from the actual payload size
    instead of trusting the (bogus) header."""
    pcm_bytes = max(0, len(wav_bytes) - _WAV_HEADER_BYTES)
    return pcm_bytes / (TTS_SAMPLE_RATE * 2)  # 2 bytes/sample, mono
