"""Generic client for any provider speaking the OpenAI /chat/completions
dialect -- Groq's hosted API, or a self-hosted OpenAI-compatible inference
server (vLLM, TGI, etc.) serving open weights like Gnani Evon v3.3. Matches
SarvamClient.chat()/chat_stream()'s shapes so main.py can dispatch across
providers without different branching logic per vendor.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass

import httpx
import requests

import call_http

from sarvam_client import ChatResult


class OpenAICompatAPIError(RuntimeError):
    pass


@dataclass
class OpenAICompatConfig:
    base_url: str  # e.g. "https://api.groq.com/openai/v1", or a self-hosted server's "http://host:port/v1"
    model: str
    api_key: str = ""  # self-hosted servers often don't require one
    temperature: float = 0.3
    max_tokens: int = 150
    timeout_seconds: float = 20.0


class OpenAICompatClient:
    def __init__(self, config: OpenAICompatConfig):
        self._config = config
        self._session = requests.Session()

    def _headers(self) -> dict:
        headers = {"Content-Type": "application/json"}
        if self._config.api_key:
            headers["Authorization"] = f"Bearer {self._config.api_key}"
        return headers

    def chat(self, messages: list[dict], model: str | None = None) -> ChatResult:
        body = {
            "model": model or self._config.model,
            "messages": messages,
            "temperature": self._config.temperature,
            "max_tokens": self._config.max_tokens,
        }
        t0 = time.perf_counter()
        try:
            resp = self._session.post(
                f"{self._config.base_url}/chat/completions", headers=self._headers(), json=body,
                timeout=self._config.timeout_seconds,
            )
            resp.raise_for_status()
        except requests.RequestException as exc:
            detail = getattr(exc.response, "text", "") if getattr(exc, "response", None) is not None else ""
            raise OpenAICompatAPIError(f"Chat request failed: {exc} -- {detail}") from exc
        latency_ms = (time.perf_counter() - t0) * 1000
        payload = resp.json()
        choices = payload.get("choices") or []
        if not choices:
            raise OpenAICompatAPIError("Chat response had no choices")
        content = (choices[0].get("message", {}).get("content") or "").strip()
        usage = payload.get("usage") or {}
        return ChatResult(
            reply=content,
            input_tokens=int(usage.get("prompt_tokens", 0)),
            output_tokens=int(usage.get("completion_tokens", 0)),
            latency_ms=latency_ms,
        )

    async def chat_stream(self, messages: list[dict], model: str | None = None):
        """Streams (delta_text, usage) pairs via SSE -- same OpenAI-compatible
        `data: {...}` / `data: [DONE]` framing as sarvam_client.chat_stream().
        `stream_options.include_usage` asks for a final usage-only chunk, same
        as OpenAI's own API; providers that ignore the option just never send
        one, in which case the caller gets token counts of 0 for that turn."""
        body = {
            "model": model or self._config.model,
            "messages": messages,
            "temperature": self._config.temperature,
            "max_tokens": self._config.max_tokens,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        async with call_http.client() as client:  # the call's warm connection (call_http.py)
            try:
                async with client.stream(
                    "POST", f"{self._config.base_url}/chat/completions", headers=self._headers(), json=body,
                    timeout=self._config.timeout_seconds,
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
                raise OpenAICompatAPIError(f"Chat stream failed: {exc}") from exc
