"""Gemini chat + TTS clients, matching SarvamClient's return shapes so the
backend can swap providers without branching logic elsewhere.

Both chat() and synthesize() are verified against a live key: chat uses
gemini-3.1-flash-lite, synthesize uses gemini-3.8-flash-lite-tts (cheapest of
Gemini's TTS tiers). Standard Gemini REST conventions (generateContent,
systemInstruction/speechConfig, usageMetadata, inlineData). If either 4xxs
after this, check https://ai.google.dev/gemini-api/docs for catalog drift --
exactly what happened to Sarvam's TTS model/speaker earlier in this project.
"""

from __future__ import annotations

import base64
import io
import json
import time
import wave
from dataclasses import dataclass

import httpx

import call_http
import requests

from sarvam_client import ChatResult, SynthesizeResult  # reuse the same result shapes

GEMINI_URL_TEMPLATE = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
GEMINI_STREAM_URL_TEMPLATE = (
    "https://generativelanguage.googleapis.com/v1beta/models/{model}:streamGenerateContent?alt=sse"
)


class GeminiAPIError(RuntimeError):
    pass


@dataclass
class GeminiConfig:
    api_key: str
    model: str = "gemini-3.1-flash-lite"
    temperature: float = 0.3
    max_output_tokens: int = 150
    tts_model: str = "gemini-3.8-flash-lite-tts"
    tts_voice: str = "Kore"
    timeout_seconds: float = 20.0


class GeminiClient:
    def __init__(self, config: GeminiConfig):
        self._config = config
        self._session = requests.Session()

    def chat(self, messages: list[dict]) -> ChatResult:
        """messages: [{"role": "system"|"user"|"assistant", "content": str}, ...]
        (same shape conversation.py already builds for Sarvam)."""
        system_text = None
        contents = []
        for msg in messages:
            if msg["role"] == "system":
                system_text = msg["content"]
                continue
            role = "model" if msg["role"] == "assistant" else "user"
            contents.append({"role": role, "parts": [{"text": msg["content"]}]})

        body = {
            "contents": contents,
            "generationConfig": {
                "temperature": self._config.temperature,
                "maxOutputTokens": self._config.max_output_tokens,
            },
        }
        if system_text:
            body["systemInstruction"] = {"parts": [{"text": system_text}]}

        url = GEMINI_URL_TEMPLATE.format(model=self._config.model)
        t0 = time.perf_counter()
        try:
            resp = self._session.post(
                url,
                headers={"x-goog-api-key": self._config.api_key, "Content-Type": "application/json"},
                json=body,
                timeout=self._config.timeout_seconds,
            )
            resp.raise_for_status()
        except requests.RequestException as exc:
            detail = getattr(exc.response, "text", "") if hasattr(exc, "response") and exc.response is not None else ""
            raise GeminiAPIError(f"Gemini request failed: {exc} {detail}") from exc
        latency_ms = (time.perf_counter() - t0) * 1000

        payload = resp.json()
        candidates = payload.get("candidates") or []
        if not candidates:
            raise GeminiAPIError("Gemini response had no candidates")
        parts = candidates[0].get("content", {}).get("parts", [])
        reply = "".join(p.get("text", "") for p in parts).strip()
        usage = payload.get("usageMetadata") or {}
        return ChatResult(
            reply=reply,
            input_tokens=int(usage.get("promptTokenCount", 0)),
            output_tokens=int(usage.get("candidatesTokenCount", 0)),
            latency_ms=latency_ms,
        )

    async def chat_stream(self, messages: list[dict]):
        """Streams (delta_text, usage_metadata) pairs via SSE. usageMetadata
        is cumulative on every chunk (verified live), so the caller just
        needs the last non-None one for final counts."""
        system_text = None
        contents = []
        for msg in messages:
            if msg["role"] == "system":
                system_text = msg["content"]
                continue
            role = "model" if msg["role"] == "assistant" else "user"
            contents.append({"role": role, "parts": [{"text": msg["content"]}]})

        body = {
            "contents": contents,
            "generationConfig": {
                "temperature": self._config.temperature,
                "maxOutputTokens": self._config.max_output_tokens,
            },
        }
        if system_text:
            body["systemInstruction"] = {"parts": [{"text": system_text}]}

        url = GEMINI_STREAM_URL_TEMPLATE.format(model=self._config.model)
        async with call_http.client() as client:  # the call's warm connection (call_http.py)
            try:
                async with client.stream(
                    "POST", url, headers={"x-goog-api-key": self._config.api_key}, json=body,
                    timeout=self._config.timeout_seconds,
                ) as resp:
                    resp.raise_for_status()
                    async for line in resp.aiter_lines():
                        if not line or not line.startswith("data: "):
                            continue
                        chunk = json.loads(line[len("data: ") :])
                        candidates = chunk.get("candidates") or []
                        delta = ""
                        if candidates:
                            parts = candidates[0].get("content", {}).get("parts", [])
                            delta = "".join(p.get("text", "") for p in parts if "text" in p)
                        yield delta, chunk.get("usageMetadata")
            except httpx.HTTPError as exc:
                raise GeminiAPIError(f"Gemini stream failed: {exc}") from exc

    def synthesize(self, text: str, voice: str | None = None) -> SynthesizeResult:
        if not text:
            return SynthesizeResult(audio_wav=b"", audio_seconds=0.0, latency_ms=0.0)

        body = {
            "contents": [{"parts": [{"text": text}]}],
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice or self._config.tts_voice}}},
            },
        }
        url = GEMINI_URL_TEMPLATE.format(model=self._config.tts_model)
        t0 = time.perf_counter()
        try:
            resp = self._session.post(
                url,
                headers={"x-goog-api-key": self._config.api_key, "Content-Type": "application/json"},
                json=body,
                timeout=self._config.timeout_seconds,
            )
            resp.raise_for_status()
        except requests.RequestException as exc:
            detail = getattr(exc.response, "text", "") if hasattr(exc, "response") and exc.response is not None else ""
            raise GeminiAPIError(f"Gemini TTS request failed: {exc} {detail}") from exc
        latency_ms = (time.perf_counter() - t0) * 1000

        payload = resp.json()
        candidates = payload.get("candidates") or []
        if not candidates:
            raise GeminiAPIError("Gemini TTS response had no candidates")
        parts = candidates[0].get("content", {}).get("parts", [])
        inline = next((p["inlineData"] for p in parts if "inlineData" in p), None)
        if inline is None:
            raise GeminiAPIError("Gemini TTS response had no audio")

        wav_bytes = base64.b64decode(inline["data"])
        audio_seconds = _wav_duration_seconds(wav_bytes)
        usage = payload.get("usageMetadata") or {}
        return SynthesizeResult(
            audio_wav=wav_bytes,
            audio_seconds=audio_seconds,
            latency_ms=latency_ms,
            input_tokens=int(usage.get("promptTokenCount", 0)),
            output_tokens=int(usage.get("candidatesTokenCount", 0)),
        )


def _wav_duration_seconds(wav_bytes: bytes) -> float:
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wav_file:
            return wav_file.getnframes() / float(wav_file.getframerate())
    except Exception:
        return 0.0
