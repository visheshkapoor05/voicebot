"""ElevenLabs text-to-speech over plain REST, matching GnaniTTSClient's synthesize() shape. Used by the
Announcement Bot and the filler-sound generator; live calls stream through main.py instead.

Flash v2.5 (eleven_flash_v2_5) is the model the app uses: low latency, Hindi, and the only low-latency
ElevenLabs model that the streaming endpoint accepts (checked 2026-11-20). Output is raw 24 kHz PCM, the
same format Sarvam sends, wrapped here in a WAV header.

Library voices (Tara, etc.) need a PAID ElevenLabs plan: on the free plan the API answers 402
"paid_plan_required". The error says so, because it looks like a bad key otherwise.
"""
from __future__ import annotations

import io
import time
import wave

import requests

from sarvam_client import SynthesizeResult

API = "https://api.elevenlabs.io"
TTS_SAMPLE_RATE = 24000


class ElevenLabsAPIError(RuntimeError):
    pass


def explain_error(status: int, body: str) -> str:
    if status == 402:
        return ("ElevenLabs: this voice needs a paid plan (library voices cannot be used from the API on the free plan). "
                "Upgrade the plan, or set ELEVENLABS_VOICE_ID to one of the account's premade voices.")
    if status in (401, 403):
        return f"ElevenLabs: the API key was refused or lacks a permission ({body[:160]})"
    return f"ElevenLabs HTTP {status}: {body[:200]}"


def pcm_to_wav(pcm: bytes, sample_rate: int = TTS_SAMPLE_RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(sample_rate); w.writeframes(pcm)
    return buf.getvalue()


class ElevenLabsClient:
    def __init__(self, api_key: str, voice_id: str, model: str = "eleven_flash_v2_5", timeout_seconds: float = 20.0):
        self.api_key, self.voice_id, self.model, self.timeout = api_key, voice_id, model, timeout_seconds
        self._session = requests.Session()

    def synthesize(self, text: str, voice: str | None = None, speed: float | None = None) -> SynthesizeResult:
        if not text:
            return SynthesizeResult(audio_wav=b"", audio_seconds=0.0, latency_ms=0.0)
        body = {"text": text, "model_id": self.model, "language_code": "hi"}
        if speed:
            body["voice_settings"] = {"speed": speed}
        t0 = time.perf_counter()
        try:
            resp = self._session.post(f"{API}/v1/text-to-speech/{voice or self.voice_id}",
                                      params={"output_format": f"pcm_{TTS_SAMPLE_RATE}"},
                                      headers={"xi-api-key": self.api_key}, json=body, timeout=self.timeout)
        except requests.RequestException as exc:
            raise ElevenLabsAPIError(f"ElevenLabs request failed: {exc}") from exc
        if resp.status_code != 200:
            raise ElevenLabsAPIError(explain_error(resp.status_code, resp.text))
        latency_ms = (time.perf_counter() - t0) * 1000
        return SynthesizeResult(audio_wav=pcm_to_wav(resp.content), audio_seconds=len(resp.content) / (TTS_SAMPLE_RATE * 2),
                                latency_ms=latency_ms)
