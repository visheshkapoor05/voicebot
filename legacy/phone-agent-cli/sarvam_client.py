"""Thin HTTP clients for the three Sarvam APIs used in the call loop: Saaras
(speech-to-text), chat completions (LLM), and Bulbul (text-to-speech).

Endpoints and payload shapes are per https://docs.sarvam.ai/api-reference-docs/
as of 2026-10. Sarvam's model catalog changes fairly often -- if calls start
failing with 4xx on `model`, check that page before anything else.
"""

from __future__ import annotations

import base64
import io
import logging
import wave
from dataclasses import dataclass

import requests

logger = logging.getLogger("ai_phone_agent.sarvam")

STT_URL = "https://api.sarvam.ai/speech-to-text"
TTS_URL = "https://api.sarvam.ai/text-to-speech"
CHAT_URL = "https://api.sarvam.ai/v1/chat/completions"

SAMPLE_RATE = 8000  # matches AudioSocket's fixed slin16 8kHz mono format
SAMPLE_WIDTH = 2
CHANNELS = 1


class SarvamAPIError(RuntimeError):
    """Raised on any non-2xx response or transport failure. Never includes the API key."""


@dataclass
class SarvamConfig:
    api_key: str
    stt_model: str = "saaras:v4"
    stt_language: str = "hi-IN"
    chat_model: str = "sarvam-105b-conversations"
    chat_temperature: float = 0.2
    chat_max_tokens: int = 120
    tts_model: str = "bulbul:v4-flash"
    tts_language: str = "hi-IN"
    tts_speaker: str = "shubh_enhi_ads"
    timeout_seconds: float = 15.0


def _pcm_to_wav_bytes(pcm: bytes, sample_rate: int = SAMPLE_RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav_file:
        wav_file.setnchannels(CHANNELS)
        wav_file.setsampwidth(SAMPLE_WIDTH)
        wav_file.setframerate(sample_rate)
        wav_file.writeframes(pcm)
    return buf.getvalue()


def _extract_pcm_from_wav(data: bytes) -> tuple[bytes, int]:
    """Return (raw_pcm_bytes, sample_rate) from a WAV container."""
    with wave.open(io.BytesIO(data), "rb") as wav_file:
        return wav_file.readframes(wav_file.getnframes()), wav_file.getframerate()


class SarvamClient:
    def __init__(self, config: SarvamConfig):
        self._config = config
        self._session = requests.Session()

    def _headers(self, json_body: bool) -> dict:
        headers = {"api-subscription-key": self._config.api_key}
        if json_body:
            headers["Content-Type"] = "application/json"
        return headers

    def transcribe(self, pcm_audio: bytes, sample_rate: int = SAMPLE_RATE) -> str:
        """Transcribe raw 16-bit PCM audio via Saaras STT. Returns "" on empty audio."""
        if not pcm_audio:
            return ""
        wav_bytes = _pcm_to_wav_bytes(pcm_audio, sample_rate)
        files = {"file": ("utterance.wav", wav_bytes, "audio/wav")}
        data = {
            "model": self._config.stt_model,
            "mode": "transcribe",
            "language_code": self._config.stt_language,
        }
        try:
            resp = self._session.post(
                STT_URL,
                headers=self._headers(json_body=False),
                files=files,
                data=data,
                timeout=self._config.timeout_seconds,
            )
            resp.raise_for_status()
        except requests.RequestException as exc:
            raise SarvamAPIError(f"STT request failed: {exc}") from exc
        payload = resp.json()
        return (payload.get("transcript") or "").strip()

    def chat(self, messages: list[dict]) -> str:
        """Generate the next assistant reply given the full message list."""
        body = {
            "model": self._config.chat_model,
            "messages": messages,
            "temperature": self._config.chat_temperature,
            "max_tokens": self._config.chat_max_tokens,
        }
        try:
            resp = self._session.post(
                CHAT_URL,
                headers=self._headers(json_body=True),
                json=body,
                timeout=self._config.timeout_seconds,
            )
            resp.raise_for_status()
        except requests.RequestException as exc:
            raise SarvamAPIError(f"Chat request failed: {exc}") from exc
        payload = resp.json()
        choices = payload.get("choices") or []
        if not choices:
            raise SarvamAPIError("Chat response had no choices")
        content = choices[0].get("message", {}).get("content")
        if not content:
            raise SarvamAPIError("Chat response had empty content")
        return content.strip()

    def synthesize(self, text: str) -> bytes:
        """Synthesize speech and return raw 16-bit PCM at SAMPLE_RATE, mono."""
        if not text:
            return b""
        body = {
            "text": text,
            "language_code": self._config.tts_language,
            "speaker": self._config.tts_speaker,
            "model": self._config.tts_model,
            "speech_sample_rate": SAMPLE_RATE,
            "output_audio_codec": "linear16",
        }
        try:
            resp = self._session.post(
                TTS_URL,
                headers=self._headers(json_body=True),
                json=body,
                timeout=self._config.timeout_seconds,
            )
            resp.raise_for_status()
        except requests.RequestException as exc:
            raise SarvamAPIError(f"TTS request failed: {exc}") from exc
        payload = resp.json()
        audios = payload.get("audios") or []
        if not audios:
            raise SarvamAPIError("TTS response had no audio")
        raw = base64.b64decode(audios[0])
        return self._normalize_to_pcm(raw)

    def _normalize_to_pcm(self, raw: bytes) -> bytes:
        """linear16 output may or may not be wrapped in a WAV container depending on
        model/version; unwrap and resample to SAMPLE_RATE if a WAV header is present."""
        if raw[:4] != b"RIFF":
            return raw
        pcm, rate = _extract_pcm_from_wav(raw)
        if rate == SAMPLE_RATE:
            return pcm
        import audioop

        converted, _ = audioop.ratecv(pcm, SAMPLE_WIDTH, CHANNELS, rate, SAMPLE_RATE, None)
        return converted


if __name__ == "__main__":
    # Quick standalone smoke test, per the project's implementation-order step 4
    # ("Test Sarvam STT, LLM and TTS independently"):
    #   python sarvam_client.py tts "नमस्ते, kaise ho?" out.wav
    #   python sarvam_client.py chat "aap kaise ho?"
    import os
    import sys

    logging.basicConfig(level=logging.INFO)
    key = os.environ.get("SARVAM_API_KEY", "")
    if not key:
        print("Set SARVAM_API_KEY in the environment first.")
        raise SystemExit(1)
    client = SarvamClient(SarvamConfig(api_key=key))

    if len(sys.argv) < 2:
        print("usage: python sarvam_client.py [tts <text> <out.wav> | chat <text>]")
        raise SystemExit(1)

    cmd = sys.argv[1]
    if cmd == "tts":
        text, out_path = sys.argv[2], sys.argv[3]
        pcm = client.synthesize(text)
        with wave.open(out_path, "wb") as wav_file:
            wav_file.setnchannels(CHANNELS)
            wav_file.setsampwidth(SAMPLE_WIDTH)
            wav_file.setframerate(SAMPLE_RATE)
            wav_file.writeframes(pcm)
        print(f"wrote {len(pcm)} bytes of PCM to {out_path}")
    elif cmd == "chat":
        reply = client.chat([{"role": "user", "content": sys.argv[2]}])
        print(reply)
    else:
        print(f"unknown command: {cmd}")
        raise SystemExit(1)
