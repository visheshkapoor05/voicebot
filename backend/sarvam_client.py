"""Sarvam STT / chat / TTS clients, instrumented with latency + usage so the
caller can compute cost per call. See costs.py for the pricing itself.
"""

from __future__ import annotations

import io
import json
import time
import wave
from dataclasses import dataclass

import httpx

import call_http
import requests

STT_URL = "https://api.sarvam.ai/speech-to-text"
TTS_URL = "https://api.sarvam.ai/text-to-speech"
CHAT_URL = "https://api.sarvam.ai/v1/chat/completions"

TTS_SAMPLE_RATE = 24000  # browser playback quality, not telephony-constrained here


class SarvamAPIError(RuntimeError):
    pass


@dataclass
class SarvamConfig:
    api_key: str
    stt_model: str = "saaras:v4"
    stt_language: str = "hi-IN"
    chat_model: str = "sarvam-105b-conversations"
    chat_temperature: float = 0.3
    chat_max_tokens: int = 150
    tts_model: str = "bulbul:v4-flash"
    tts_language: str = "hi-IN"
    tts_speaker: str = "shubh_enhi_ads"
    timeout_seconds: float = 20.0


@dataclass
class TranscribeResult:
    transcript: str
    latency_ms: float


@dataclass
class ChatResult:
    reply: str
    input_tokens: int
    output_tokens: int
    latency_ms: float


@dataclass
class SynthesizeResult:
    audio_wav: bytes
    audio_seconds: float
    latency_ms: float
    input_tokens: int = 0  # only populated for token-billed providers (Gemini)
    output_tokens: int = 0


class SarvamClient:
    def __init__(self, config: SarvamConfig):
        self._config = config
        self._session = requests.Session()

    def _headers(self, json_body: bool) -> dict:
        headers = {"api-subscription-key": self._config.api_key}
        if json_body:
            headers["Content-Type"] = "application/json"
        return headers

    def transcribe(self, audio_bytes: bytes, filename: str, content_type: str) -> TranscribeResult:
        if not audio_bytes:
            return TranscribeResult(transcript="", latency_ms=0.0)
        # Browsers send e.g. "audio/webm;codecs=opus" -- Sarvam's multipart parser
        # wants a bare mime type, no codec parameter.
        clean_content_type = content_type.split(";")[0].strip() or "audio/webm"
        files = {"file": (filename, audio_bytes, clean_content_type)}
        data = {
            "model": self._config.stt_model,
            "mode": "transcribe",
            "language_code": self._config.stt_language,
        }
        t0 = time.perf_counter()
        try:
            resp = self._session.post(
                STT_URL, headers=self._headers(False), files=files, data=data,
                timeout=self._config.timeout_seconds,
            )
            resp.raise_for_status()
        except requests.RequestException as exc:
            detail = getattr(exc.response, "text", "") if getattr(exc, "response", None) is not None else ""
            raise SarvamAPIError(f"STT request failed: {exc} -- {detail}") from exc
        latency_ms = (time.perf_counter() - t0) * 1000
        transcript = (resp.json().get("transcript") or "").strip()
        return TranscribeResult(transcript=transcript, latency_ms=latency_ms)

    def chat(self, messages: list[dict]) -> ChatResult:
        body = {
            "model": self._config.chat_model,
            "messages": messages,
            "temperature": self._config.chat_temperature,
            "max_tokens": self._config.chat_max_tokens,
        }
        t0 = time.perf_counter()
        try:
            resp = self._session.post(
                CHAT_URL, headers=self._headers(True), json=body,
                timeout=self._config.timeout_seconds,
            )
            resp.raise_for_status()
        except requests.RequestException as exc:
            detail = getattr(exc.response, "text", "") if getattr(exc, "response", None) is not None else ""
            raise SarvamAPIError(f"Chat request failed: {exc} -- {detail}") from exc
        latency_ms = (time.perf_counter() - t0) * 1000
        payload = resp.json()
        choices = payload.get("choices") or []
        if not choices:
            raise SarvamAPIError("Chat response had no choices")
        content = (choices[0].get("message", {}).get("content") or "").strip()
        usage = payload.get("usage") or {}
        return ChatResult(
            reply=content,
            input_tokens=int(usage.get("prompt_tokens", 0)),
            output_tokens=int(usage.get("completion_tokens", 0)),
            latency_ms=latency_ms,
        )

    async def chat_stream(self, messages: list[dict]):
        """Streams (delta_text, usage) pairs via SSE. usage is None on every
        chunk except the last, which has empty choices and the real counts
        (verified live: Sarvam's chat/completions stream is OpenAI-compatible --
        `data: {...}` lines ending in `data: [DONE]`)."""
        body = {
            "model": self._config.chat_model,
            "messages": messages,
            "temperature": self._config.chat_temperature,
            "max_tokens": self._config.chat_max_tokens,
            "stream": True,
        }
        async with call_http.client() as client:  # the call's warm connection (call_http.py)
            try:
                async with client.stream(
                    "POST", CHAT_URL, headers=self._headers(True), json=body, timeout=self._config.timeout_seconds
                ) as resp:
                    resp.raise_for_status()
                    done = False
                    async for line in resp.aiter_lines():
                        # After [DONE], keep reading to the end of the body instead of breaking:
                        # an unfinished response makes httpx drop the connection, so the next
                        # turn would pay for a new TCP + TLS handshake (measured ~0.1-0.4 s).
                        if done or not line or not line.startswith("data: "):
                            continue
                        payload = line[len("data: ") :]
                        if payload == "[DONE]":
                            done = True
                            continue
                        chunk = json.loads(payload)
                        choices = chunk.get("choices") or []
                        delta = choices[0].get("delta", {}).get("content") or "" if choices else ""
                        yield delta, chunk.get("usage")
            except httpx.HTTPError as exc:
                raise SarvamAPIError(f"Chat stream failed: {exc}") from exc

    def synthesize(self, text: str, speaker: str | None = None) -> SynthesizeResult:
        if not text:
            return SynthesizeResult(audio_wav=b"", audio_seconds=0.0, latency_ms=0.0)
        body = {
            "text": text,
            "language_code": self._config.tts_language,
            "speaker": speaker or self._config.tts_speaker,
            "model": self._config.tts_model,
            "speech_sample_rate": TTS_SAMPLE_RATE,
            "output_audio_codec": "wav",
        }
        t0 = time.perf_counter()
        try:
            resp = self._session.post(
                TTS_URL, headers=self._headers(True), json=body,
                timeout=self._config.timeout_seconds,
            )
            resp.raise_for_status()
        except requests.RequestException as exc:
            detail = getattr(exc.response, "text", "") if getattr(exc, "response", None) is not None else ""
            raise SarvamAPIError(f"TTS request failed: {exc} -- {detail}") from exc
        latency_ms = (time.perf_counter() - t0) * 1000
        import base64

        audios = resp.json().get("audios") or []
        if not audios:
            raise SarvamAPIError("TTS response had no audio")
        wav_bytes = base64.b64decode(audios[0])
        audio_seconds = _wav_duration_seconds(wav_bytes)
        return SynthesizeResult(audio_wav=wav_bytes, audio_seconds=audio_seconds, latency_ms=latency_ms)


def _wav_duration_seconds(wav_bytes: bytes) -> float:
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wav_file:
            return wav_file.getnframes() / float(wav_file.getframerate())
    except Exception:
        return 0.0
