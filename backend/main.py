"""FastAPI backend for the local voicebot UI: a live conversation bot (STT ->
LLM -> TTS, user picks Sarvam or Gemini for the LLM) and a script-to-audio
announcement bot (TTS only). Every response carries full per-stage cost and
latency metrics -- see costs.py for the pricing model.

Run: uvicorn main:app --reload --port 8000
"""

from __future__ import annotations

import array
import asyncio
import base64
import json
import logging
import os
import random
import re
import time
import uuid

import httpx
import websockets
from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, HTTPException, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from google import genai
from google.genai import types as genai_types
from pydantic import BaseModel

import call_behaviour
import call_http
import call_store
import costs
from conversation import DEFAULT_SYSTEM_PROMPT, Conversation
import phone_bridge
import speech_style
from gemini_client import GeminiAPIError, GeminiClient, GeminiConfig
from gnani_tts_client import TTS_SAMPLE_RATE as GNANI_TTS_SAMPLE_RATE
from elevenlabs_client import ElevenLabsAPIError, ElevenLabsClient, explain_error as elevenlabs_explain_error
from gnani_tts_client import GnaniTTSAPIError, GnaniTTSClient, GnaniTTSConfig
from openai_compat_client import OpenAICompatAPIError, OpenAICompatClient, OpenAICompatConfig
from sarvam_client import TTS_SAMPLE_RATE as SARVAM_TTS_SAMPLE_RATE
from sarvam_client import SarvamAPIError, SarvamClient, SarvamConfig

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("voicebot")

SARVAM_API_KEY = os.environ.get("SARVAM_API_KEY", "")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.1-flash-lite")
GEMINI_LIVE_MODEL = os.environ.get("GEMINI_LIVE_MODEL", "gemini-3.8-live")
SARVAM_REALTIME_STT_URL = "wss://api.sarvam.ai/speech-to-text-realtime/ws"
SARVAM_REALTIME_STT_MODEL = os.environ.get("SARVAM_REALTIME_STT_MODEL", "saaras:v3-realtime")
# How long Sarvam waits in silence before calling end-of-turn. The biggest
# single latency cut found (2026-11-05, 14 real utterances from true end of
# speech to transcript.final): unset 1,056ms p50, 350ms 438ms, 250ms 326ms,
# 150ms 227ms. Lower is faster but cuts people off mid-pause: utterances
# wrongly split were 0/14 unset, 1/14 at 250-350ms, 3/14 at 150ms. None of
# this time appears in the call reports, whose clock starts at vad.speech_end.
SARVAM_STT_SILENCE_MS = int(os.environ.get("SARVAM_STT_SILENCE_MS", "300"))

# Deepgram Nova-3 Multilingual: a second realtime streaming STT option
# alongside Sarvam's, selectable per-call in Pipeline mode's "Realtime
# streaming" transport only (same scoping as Sarvam's realtime STT -- the
# REST transport always uses Sarvam's batch STT, no Deepgram equivalent
# wired there).
DEEPGRAM_API_KEY = os.environ.get("DEEPGRAM_API_KEY", "")
DEEPGRAM_REALTIME_STT_URL = "wss://api.deepgram.com/v1/listen"
DEEPGRAM_REALTIME_STT_MODEL = os.environ.get("DEEPGRAM_REALTIME_STT_MODEL", "nova-3")

# Gnani Prisma (STT) and Timbre (TTS): a third STT option and a third TTS
# option, both on the same vachana.ai account -- hence one shared
# GNANI_API_KEY rather than separate keys per product. (Kept reading the
# older GNANI_STT_API_KEY name too, so a .env set before Timbre was added
# keeps working unchanged.) This is a completely different Gnani product
# from Evon v3.3 further below -- Prisma/Timbre have a real hosted API
# (api.vachana.ai); Evon (the LLM) does not. Naming is deliberately
# GNANI_* (STT/TTS) vs GNANI_EVON_* to keep the two unrelated product lines
# from colliding in .env.
GNANI_API_KEY = os.environ.get("GNANI_API_KEY") or os.environ.get("GNANI_STT_API_KEY", "")

# Prisma (STT) protocol per docs.gnani.ai/api/STT/stt-websocket.md: all
# config (auth, language, model, sample rate) goes in WebSocket *upgrade
# headers*, not a query string or a config message -- unlike both Sarvam
# and Deepgram.
GNANI_REALTIME_STT_URL = "wss://api.vachana.ai/stt/v3/stream"
GNANI_STT_MODEL = os.environ.get("GNANI_STT_MODEL", "prisma-v3.0")
GNANI_STT_FORMAT = os.environ.get("GNANI_STT_FORMAT", "codemix")  # "codemix" is Prisma's mode for code-mixed Hindi-English output, the closest documented fit for a Hinglish bot
GNANI_STT_FRAME_BYTES = 1024  # protocol requires EXACTLY 1024-byte PCM16LE mono frames per binary message (512 samples @ 16kHz) -- the browser's own chunk size doesn't match this, so browser_to_stt() re-buffers into exact frames below

# Timbre (TTS) protocol per docs.gnani.ai/api/TTS/tts-inference.md: plain
# REST POST, raw binary WAV back (not JSON/base64) -- see gnani_tts_client.py.
GNANI_TTS_MODEL = os.environ.get("GNANI_TTS_MODEL", "timbre-v2.5")
GNANI_TTS_VOICE = os.environ.get("GNANI_TTS_VOICE", "Poorvi")
# Timbre also has a realtime WebSocket mode (docs.gnani.ai/api/TTS/tts-websocket.md),
# confirmed live (2026-10-30): auth is a connection-level upgrade header, but
# unlike Sarvam there's no separate upfront "config" frame -- voice/model/
# language/audio_config all ride inside each synthesis request message, sent
# fresh per sentence on the same connection (start -> audio x N -> complete).
GNANI_TTS_REALTIME_URL = "wss://api.vachana.ai/api/v1/tts"

# Groq: two more LLM swap options (OpenAI-compatible /chat/completions).
# NOTE (checked 2026-10-30): on Groq's own current docs, Llama 4 Maverick is
# deprecated (replaced by openai/gpt-oss-120b) and Llama 3.1 8B moved to
# Enterprise/"Contact Sales" pricing -- see costs.py's comment for sources.
# Both model ids are still wired here as requested (a pay-as-you-go key may
# simply 4xx on either one right now); override via env if your account uses
# different ids.
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "")
GROQ_MAVERICK_MODEL = os.environ.get("GROQ_MAVERICK_MODEL", "meta-llama/llama-4-maverick-17b-128e-instruct")
GROQ_LLAMA31_MODEL = os.environ.get("GROQ_LLAMA31_MODEL", "llama-3.1-8b-instant")

# Cerebras: two more LLM options, this time genuinely "realtime streaming"
# positioned -- wafer-scale inference chips, the fastest tokens/sec of any
# provider in this app (see costs.py for the real numbers and sources).
# These two are the only models on Cerebras's standard pay-as-you-go tier
# as of 2026-11-03; everything else needs their separate Dedicated
# (reserved-capacity) product.
CEREBRAS_API_KEY = os.environ.get("CEREBRAS_API_KEY", "")
CEREBRAS_GPTOSS_MODEL = os.environ.get("CEREBRAS_GPTOSS_MODEL", "gpt-oss-120b")
CEREBRAS_QWEN_MODEL = os.environ.get("CEREBRAS_QWEN_MODEL", "qwen-3.8-27b")

# Gnani Evon v3.3 (30B MoE): no hosted API as of this check -- open weights
# only (Apache 2.0, via Hugging Face). This points at a self-hosted
# OpenAI-compatible server (vLLM, TGI, etc.) serving those weights; it's only
# usable once GNANI_EVON_BASE_URL is set to that server's address.
GNANI_EVON_BASE_URL = os.environ.get("GNANI_EVON_BASE_URL", "")
GNANI_EVON_API_KEY = os.environ.get("GNANI_EVON_API_KEY", "")
GNANI_EVON_MODEL = os.environ.get("GNANI_EVON_MODEL", "gnani/evon-v3.3")
# Streaming TTS WS (Bulbul v4 Flash). Raw protocol verified live -- not fully
# documented: config->text->flush message pattern, audio arrives as base64
# "audio/pcm" chunks, and send_completion_event=true (query param, NOT inside
# the config payload) is required to get an explicit per-flush "final" event;
# without it the server just goes silent after the last chunk with no signal.
SARVAM_TTS_STREAM_URL = "wss://api.sarvam.ai/text-to-speech/ws"

# Speechify TTS: a fourth TTS option, streaming. CONFIRMED LIVE (2026-11-04):
# its streaming endpoint is a plain HTTP POST with a CHUNKED response body of
# raw MP3 bytes (Content-Type: audio/mpeg, first bytes an ID3v2 tag) -- not a
# persistent WebSocket like Sarvam, and not raw PCM like any of the other
# three TTS providers here. Architecturally closest to Gnani's "fresh
# connection per sentence, queue + single consumer" pattern, just over HTTP
# instead of a socket -- see speechify_tts_consumer() in pipeline_stream().
# Each sentence's complete small MP3 gets forwarded to the browser as one
# binary WS message; the browser queues and plays them with a plain <audio>
# element per sentence (pipeline-stream.js's playQueuedBlob()), not the raw-
# PCM AudioBufferSourceNode scheduler Sarvam/Gnani use. Both selectable
# models support hi-IN -- confirmed live by paginating the full GET
# /v1/voices catalog (1108 voices, 51 locales): all 40 hi-IN voices list
# BOTH simba-3.0 and simba-3.5 under their "models" array, which actually
# contradicts Speechify's own docs page (claims simba-3.0 is English +5
# European languages only, no Hindi) -- live data wins over docs here, same
# as every other provider quirk found in this project. simba-3.5 is the
# default since it's the newer, "streaming-native" model per the docs.
SPEECHIFY_API_KEY = os.environ.get("SPEECHIFY_API_KEY", "")
SPEECHIFY_MODEL = os.environ.get("SPEECHIFY_MODEL", "simba-3.5")
SPEECHIFY_MODELS = {"simba-3.0", "simba-3.5"}
SPEECHIFY_VOICE = os.environ.get("SPEECHIFY_VOICE", "aadi")
SPEECHIFY_STREAM_URL = "https://api.speechify.ai/v1/audio/stream"
# Bitrate-based estimate for the "output_audio_seconds" diagnostic field
# only -- MP3 bytes don't map to duration the simple way raw PCM
# bytes/sample_rate does for the other providers, and nothing here decodes
# the MP3 to get a real duration (billing uses character count, same as
# Sarvam/Gnani, not this). 128kbps is a common MP3 default; Speechify's own
# docs mention "mp3_24000_128" as an example output_format, so used as a
# reasonable assumption, not a confirmed rate for the stream endpoint
# specifically.
SPEECHIFY_ASSUMED_BITRATE_BYTES_PER_SEC = 128_000 / 8
# Observed live: response headers included `ratelimit-limit: 10` with
# `ratelimit-reset: 1` -- the reset window's unit isn't stated anywhere in
# what was checked, so this could be a tight per-second cap or something
# looser; not confirmed either way. Worth knowing about if Speechify starts
# erroring out under real multi-sentence-per-turn load.

# Fonada Labs Klone V2 Flash: a 5th TTS option, streaming. CONFIRMED LIVE
# (2026-11-05): wss://api.fonada.ai/v1/voice-clone/ws sends raw PCM16
# headerless, mono, 24kHz by default (X-Sample-Rate/X-Channels headers on
# the HTTPS /stream variant confirm the same) -- the SAME format Sarvam
# uses, so this reuses the exact tts_ws/tts_receiver architecture Sarvam
# already has (see fonada_tts_receiver() in pipeline_stream()), not a new
# consumer pattern like Gnani/Speechify needed. Also confirmed live: unlike
# Gnani's docs (which falsely claimed connection reuse works), Fonada's one
# connection really DOES handle multiple sequential utterances correctly --
# tested two utterances back to back on one socket, both came back with
# real audio (107520 and 168960 bytes). TTFB measured 293-616ms on this
# network, no ffmpeg or MP3-buffering workaround needed like Speechify.
#
# Klone V2 is a voice-CLONE API, not a plain preset-voice TTS -- every
# request needs a voice reference via `share_id` (a catalog "Voice Arena"
# voice) since `audio`/`audio_url` (your own reference clip) is enterprise-
# tier only (confirmed live: this key's tier returned
# {"error":"enterprise_only","current_tier":"free"} on audio_url). There is
# no public API to browse the Voice Arena catalog for other share_ids --
# they're only visible inside Fonada's own dashboard (login-walled), so the
# default below is the one share_id confirmed live by hand, not a curated
# catalog like the other providers' voice pickers.
FONADA_API_KEY = os.environ.get("FONADA_API_KEY", "")
FONADA_MODEL = os.environ.get("FONADA_MODEL", "klone_v2_flash")  # klone_v2_pro doesn't stream at all -- not usable here
FONADA_SHARE_ID = os.environ.get("FONADA_SHARE_ID", "0S4sYOHe")
FONADA_WS_URL = "wss://api.fonada.ai/v1/voice-clone/ws"
FONADA_TTS_SAMPLE_RATE = 24000

# ElevenLabs: a 6th TTS option and a 4th realtime STT option (added 2026-11-20).
#  - TTS: Flash v2.5, one streamed HTTP request per sentence (raw 24 kHz PCM, the same format Sarvam
#    sends). Measured from India on a warm connection: first audio 210-290 ms per sentence. The
#    WebSocket endpoint was measured too (208-243 ms) but sends no end-of-sentence marker on a
#    shared connection, which this pipeline needs; and it rejects v3/v4 models (HTTP 400).
#  - STT: Scribe realtime over WebSocket, 16 kHz PCM, ending turns itself with commit_strategy=vad. It
#    has no speech-start/end events, so the first partial transcript stands in for speech_start.
#    Measured: the final transcript arrives ~0.50 s after the caller stops at a 0.3 s silence setting
#    (Sarvam: ~0.38 s). An idle connection is closed by the server after ~25 s, so the mic gate's
#    keepalive sends a short stretch of silence.
#  - Library voices (e.g. Tara) are refused with HTTP 402 on ElevenLabs' free plan; premade voices work.
ELEVENLABS_API_KEY = os.environ.get("ELEVENLABS_API_KEY", "")
ELEVENLABS_API = "https://api.elevenlabs.io"
ELEVENLABS_STT_URL = "wss://api.elevenlabs.io/v1/speech-to-text/realtime"
ELEVENLABS_STT_MODEL = os.environ.get("ELEVENLABS_STT_MODEL", "scribe_v3_live")  # or scribe_v2_realtime
ELEVENLABS_STT_SILENCE_S = float(os.environ.get("ELEVENLABS_STT_SILENCE_S", "0.3"))
ELEVENLABS_TTS_MODEL = os.environ.get("ELEVENLABS_TTS_MODEL", "eleven_flash_v2_5")
ELEVENLABS_VOICE_ID = os.environ.get("ELEVENLABS_VOICE_ID", "3ASzHLgF5ivYU8p8b79n")  # Tara - Warm, Responsive AI Assistant (needs a paid plan; Sarah EXAVITQu4vr4xnSDxMaL is the free-plan fallback)
ELEVENLABS_TTS_SAMPLE_RATE = 24000

# ---------------------------------------------------------------- per-call API keys
# Optional per-call keys: a client may send them ("api_keys" in the init message, or in a request
# body); the bundled web app does not, so everything uses this server's .env. They apply to that
# call only, through a context variable: tasks started inside the call inherit it, other calls
# never see it. Anything a client does not send falls back to .env. Clients are built per key and cached.
import contextvars as _contextvars

_SESSION_KEYS: "_contextvars.ContextVar[dict]" = _contextvars.ContextVar("session_keys", default={})
_ENV_KEYS = {
    "sarvam": SARVAM_API_KEY, "gemini": GEMINI_API_KEY, "elevenlabs": ELEVENLABS_API_KEY, "gnani": GNANI_API_KEY,
    "deepgram": DEEPGRAM_API_KEY, "fonada": FONADA_API_KEY, "speechify": SPEECHIFY_API_KEY,
    "groq": GROQ_API_KEY, "cerebras": CEREBRAS_API_KEY,
}


def use_keys(keys: dict | None) -> None:
    """Sets the keys for the current call (and every task it starts)."""
    clean = {k: v.strip() for k, v in (keys or {}).items() if k in _ENV_KEYS and isinstance(v, str) and v.strip()}
    _SESSION_KEYS.set(clean)


class _Keys:
    def __getattr__(self, name: str) -> str:
        if name not in _ENV_KEYS:
            raise AttributeError(name)
        return _SESSION_KEYS.get().get(name) or _ENV_KEYS[name]


K = _Keys()
_CLIENTS: dict = {}
_CLIENT_KEY = {"sarvam": "sarvam", "gemma": "sarvam", "gemini": "gemini", "genai": "gemini", "groq": "groq",
               "cerebras": "cerebras", "gnani_tts": "gnani", "elevenlabs_tts": "elevenlabs"}


def _client(kind: str):
    """The API client of this kind for the current call's key, or None if there is no key."""
    key = getattr(K, _CLIENT_KEY[kind])
    if not key:
        return None
    if (kind, key) not in _CLIENTS:
        if kind == "sarvam":
            c = SarvamClient(SarvamConfig(api_key=key))
        elif kind == "gemma":
            c = OpenAICompatClient(OpenAICompatConfig(base_url="https://api.sarvam.ai/v2", model="gemma4", api_key=key))
        elif kind == "gemini":
            c = GeminiClient(GeminiConfig(api_key=key, model=GEMINI_MODEL))
        elif kind == "genai":
            c = genai.Client(api_key=key)
        elif kind == "groq":
            c = OpenAICompatClient(OpenAICompatConfig(base_url="https://api.groq.com/openai/v1", model=GROQ_MAVERICK_MODEL, api_key=key))
        elif kind == "cerebras":
            c = OpenAICompatClient(OpenAICompatConfig(base_url="https://api.cerebras.ai/v1", model=CEREBRAS_GPTOSS_MODEL, api_key=key))
        elif kind == "gnani_tts":
            c = GnaniTTSClient(GnaniTTSConfig(api_key=key, model=GNANI_TTS_MODEL, voice=GNANI_TTS_VOICE))
        else:
            c = ElevenLabsClient(key, ELEVENLABS_VOICE_ID, ELEVENLABS_TTS_MODEL)
        _CLIENTS[(kind, key)] = c
    return _CLIENTS[(kind, key)]

# Scribe sometimes "hears" a hum from near-silence ("हम्म।", seen on a quiet phone line right after a reply)
# and a phone bridge reads that as the caller interrupting. Short real answers ("हाँ", "जी") are kept.
_ELEVENLABS_HUM_ONLY = {"", "hmm", "hm", "mm", "mmm", "umm", "um", "uh", "ah", "huh", "हम्म", "हम", "हं", "हूं", "अं", "आं", "अम्म"}


def _elevenlabs_core(text: str) -> str:
    return re.sub(r"[\s।.,?!…\-]+", " ", text).strip().lower()


def _elevenlabs_is_speech(text: str) -> bool:
    """A partial transcript counts as the caller speaking only if it is real words, not a hum."""
    core = _elevenlabs_core(text)
    return core not in _ELEVENLABS_HUM_ONLY and (len(core.split()) >= 2 or len(core) >= 5)


# A voice that has not been used for a while can take SECONDS on its first request (measured 2.4-16 s on the
# first request of each of six Tara voices, 0.2-0.3 s after). Warming means a one-word request, ~Rs 0.004.
ELEVENLABS_KEEPWARM_S = float(os.environ.get("ELEVENLABS_KEEPWARM_S", "300"))  # 0 turns the keep-warm loop off


async def _elevenlabs_warm_voice(client: "httpx.AsyncClient", voice: str) -> None:
    try:
        async with client.stream(
            "POST", f"{ELEVENLABS_API}/v1/text-to-speech/{voice}/stream",
            params={"output_format": f"pcm_{ELEVENLABS_TTS_SAMPLE_RATE}"}, headers={"xi-api-key": K.elevenlabs},
            json={"text": "हाँ।", "model_id": ELEVENLABS_TTS_MODEL, "language_code": "hi"},
        ) as resp:
            async for _ in resp.aiter_bytes():
                pass
    except Exception:
        pass  # a failed warm-up only means the first real sentence pays for it


async def _elevenlabs_keepwarm_loop() -> None:
    async with httpx.AsyncClient(timeout=30.0) as client:
        while True:
            await _elevenlabs_warm_voice(client, ELEVENLABS_VOICE_ID)
            await asyncio.sleep(ELEVENLABS_KEEPWARM_S)


_ELEVENLABS_STT_ERRORS = {"error", "auth_error", "quota_exceeded", "rate_limited", "queue_overflow", "resource_exhausted",
                          "session_time_limit_exceeded", "input_error", "invalid_request", "chunk_size_exceeded",
                          "transcriber_error", "unaccepted_terms"}

if not K.sarvam:
    logger.warning("SARVAM_API_KEY is not set -- calls need a Sarvam key from the browser (web app Settings)")

SARVAM_CONFIG = SarvamConfig(api_key=K.sarvam)
# Gemma 4 31B on Sarvam's open-weight endpoint. It lives on /v2 only -- /v1
# rejects every model except sarvam-105b*. Compared with Gemini 3.1 Flash-Lite
# on the real prompt and replayed real turns (2026-11-05): first sentence
# ~265ms vs ~820ms (p50, 95 paced calls; p90 ~850ms), similar reply behaviour,
# same LLM cost per turn, and replies ~25% shorter, which cuts TTS cost.
# Sarvam rate-limits it hard on bursts (429, retry-after 19s) and one call
# stalled past a 20s timeout. There is no automatic fallback to another LLM
# for now: a failed turn shows an error. GEMMA_SCRIPT_RULE exists because Gemma,
# given a Roman-script name, wrote the customer's name partly in Thai letters
# on the opening turn.
GEMMA_SCRIPT_RULE = "\n\nWhen you reply in Hindi, use only Devanagari script, including for names."
gnani_client = (
    OpenAICompatClient(OpenAICompatConfig(base_url=GNANI_EVON_BASE_URL, model=GNANI_EVON_MODEL, api_key=GNANI_EVON_API_KEY))
    if GNANI_EVON_BASE_URL
    else None
)

_LLM_PROVIDERS = {"sarvam", "gemini", "gemma4", "groq_maverick", "groq_llama31", "gnani_evon", "cerebras_gptoss", "cerebras_qwen"}
_TTS_PROVIDERS = {"sarvam", "gemini", "gnani", "speechify", "fonada", "elevenlabs"}
_STT_PROVIDERS = {"sarvam", "deepgram", "gnani", "elevenlabs"}
_GROQ_MODEL_BY_PROVIDER = {"groq_maverick": GROQ_MAVERICK_MODEL, "groq_llama31": GROQ_LLAMA31_MODEL}
_CEREBRAS_MODEL_BY_PROVIDER = {"cerebras_gptoss": CEREBRAS_GPTOSS_MODEL, "cerebras_qwen": CEREBRAS_QWEN_MODEL}


def _llm_provider_error(provider: str) -> str | None:
    """None if this llm_provider is usable right now, else the reason it isn't."""
    if provider not in _LLM_PROVIDERS:
        return f"Unknown llm_provider: {provider}"
    if provider == "gemini" and _client("gemini") is None:
        return "No Gemini API key: set GEMINI_API_KEY in the server's .env"
    if provider == "gemma4" and _client("gemma") is None:
        return "No Sarvam API key: set SARVAM_API_KEY in the server's .env"
    if provider in _GROQ_MODEL_BY_PROVIDER and _client("groq") is None:
        return "No Groq API key: set GROQ_API_KEY in the server's .env"
    if provider in _CEREBRAS_MODEL_BY_PROVIDER and _client("cerebras") is None:
        return "No Cerebras API key: set CEREBRAS_API_KEY in the server's .env"
    if provider == "gnani_evon" and gnani_client is None:
        return "GNANI_EVON_BASE_URL is not configured -- Evon v3.3 has no hosted API, point this at your own self-hosted inference server"
    return None


def _with_gemma_script_rule(messages: list[dict]) -> list[dict]:
    return [{**m, "content": m["content"] + GEMMA_SCRIPT_RULE} if m["role"] == "system" else m for m in messages]


def _llm_chat(provider: str, messages: list[dict]):
    """Dispatches a non-streaming chat call to whichever LLM provider was picked."""
    if provider == "gemini":
        return _client("gemini").chat(messages)
    if provider == "gemma4":
        return _client("gemma").chat(_with_gemma_script_rule(messages))
    if provider in _GROQ_MODEL_BY_PROVIDER:
        return _client("groq").chat(messages, model=_GROQ_MODEL_BY_PROVIDER[provider])
    if provider in _CEREBRAS_MODEL_BY_PROVIDER:
        return _client("cerebras").chat(messages, model=_CEREBRAS_MODEL_BY_PROVIDER[provider])
    if provider == "gnani_evon":
        return gnani_client.chat(messages)
    return _client("sarvam").chat(messages)


def _llm_chat_stream(provider: str, messages: list[dict]):
    """Dispatches a streaming chat call. Returns an async generator of (delta, usage)."""
    if provider == "gemini":
        return _client("gemini").chat_stream(messages)
    if provider == "gemma4":
        return _client("gemma").chat_stream(_with_gemma_script_rule(messages))
    if provider in _GROQ_MODEL_BY_PROVIDER:
        return _client("groq").chat_stream(messages, model=_GROQ_MODEL_BY_PROVIDER[provider])
    if provider in _CEREBRAS_MODEL_BY_PROVIDER:
        return _client("cerebras").chat_stream(messages, model=_CEREBRAS_MODEL_BY_PROVIDER[provider])
    if provider == "gnani_evon":
        return gnani_client.chat_stream(messages)
    return _client("sarvam").chat_stream(messages)


API_DESCRIPTION = """
One server runs the web app, this API and the call WebSockets.

**What is here**
- **Calls**: saved calls for the Dashboard (transcript, cost, latency, recording).
- **Announcement**: turn a script into speech.
- **Phone**: incoming-call settings, phone status, recordings.
- **System**: health and configured keys.
- **Earlier REST bot**: the request/response (non-streaming) pipeline used by `/classic/`.

**WebSockets are not shown in Swagger.** Live calls use `/ws/pipeline-stream` (browser call),
`/ws/phone-call` (phone call placed from the page) and `/ws/live` (Gemini Live). Their messages are
described in `docs/api.md`.

API keys live in the server's `.env`; no endpoint needs a login (keep the server on a private
network or behind the proxy's authentication).
"""
app = FastAPI(
    title="Voicebot API",
    description=API_DESCRIPTION,
    version="1.0",
    openapi_tags=[
        {"name": "Calls", "description": "Saved calls for the Dashboard."},
        {"name": "Announcement", "description": "Script to speech."},
        {"name": "Phone", "description": "Phone calls through Asterisk: incoming-call settings, status, recordings."},
        {"name": "System", "description": "Health and configuration."},
        {"name": "Earlier REST bot", "description": "Non-streaming pipeline used by the plain test page at /classic/."},
        {"name": "Notes and reports", "description": "Call notes and the Excel report."},
    ],
)
app.add_middleware(
    CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"],
    allow_private_network=True,  # Chrome private-network preflight, for a page on another origin calling a local backend
)


class _DemoPasswordGate:
    """Optional single-password gate (HTTP Basic) for a publicly reachable demo.
    Active only when DEMO_PASSWORD is set in .env. Covers pages, API and WebSockets
    (browsers resend the Basic credentials on same-origin WebSocket handshakes).
    DEMO_USER defaults to "demo". CORS preflight (OPTIONS) passes through."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        password = os.getenv("DEMO_PASSWORD", "")
        if not password or scope["type"] not in ("http", "websocket") or scope.get("method") == "OPTIONS":
            return await self.app(scope, receive, send)
        import base64, hmac
        want = base64.b64encode(f"{os.getenv('DEMO_USER', 'demo')}:{password}".encode())
        got = b""
        for k, v in scope.get("headers", []):
            if k == b"authorization" and v[:6].lower() == b"basic ":
                got = v[6:].strip()
        if hmac.compare_digest(got, want):
            return await self.app(scope, receive, send)
        if scope["type"] == "websocket":
            await receive()
            return await send({"type": "websocket.close", "code": 1008})
        await send({"type": "http.response.start", "status": 401, "headers": [
            (b"www-authenticate", b'Basic realm="Voicebot demo"'), (b"content-type", b"text/plain")]})
        await send({"type": "http.response.body", "body": b"Login required"})


app.add_middleware(_DemoPasswordGate)  # added last = outermost, so it runs before everything else


@app.middleware("http")
async def _no_cache_everything(request, call_next):
    """This is a local dev tool, not a production deployment. Frontend JS
    (pipeline-stream.js, live.js, app.js...) has no build step/hashed
    filenames -- edits here land immediately but the browser has no way to
    know that on its own, and a plain reload doesn't reliably revalidate a
    <script src>'d file the way it does the top-level HTML navigation. That
    repeatedly made backend fixes look like they "didn't work" when the real
    issue was the browser still running a stale cached script. Bandwidth
    doesn't matter for a single local user -- every response says never
    cache, never silently reuse a prior copy, always refetch from the
    server. (Still needs an actual reload to pick up changes -- this only
    removes the browser's cache as a second, invisible reason a reload
    might not be enough.)"""
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    # Lets the deployed web app (an https page) call this server on localhost: Chrome asks the
    # server to opt in to requests from a public site to a private address.
    response.headers["Access-Control-Allow-Private-Network"] = "true"
    return response

# session_id -> {"conversation": Conversation, "llm_provider": str, "tts_provider": str}
SESSIONS: dict[str, dict] = {}


def _validate_provider(kind: str, provider: str) -> None:
    if kind == "llm":
        reason = _llm_provider_error(provider)
        if reason:
            raise HTTPException(400, reason)
        return
    if provider not in _TTS_PROVIDERS:
        raise HTTPException(400, f"Unknown {kind}_provider: {provider}")
    if provider == "gemini" and _client("gemini") is None:
        raise HTTPException(400, "No Gemini API key: set GEMINI_API_KEY in the server's .env")
    if provider == "gnani" and _client("gnani_tts") is None:
        raise HTTPException(400, "No Gnani API key: set GNANI_API_KEY in the server's .env")
    if provider == "elevenlabs" and _client("elevenlabs_tts") is None:
        raise HTTPException(400, "No ElevenLabs API key: set ELEVENLABS_API_KEY in the server's .env")


def _synthesize(provider: str, text: str, voice: str | None = None) -> tuple:
    """Returns (SynthesizeResult, StageMetrics) for whichever TTS provider is picked."""
    client = {"gemini": _client("gemini"), "gnani": _client("gnani_tts"), "elevenlabs": _client("elevenlabs_tts")}.get(provider, _client("sarvam"))
    try:
        result = client.synthesize(text, voice)
    except (SarvamAPIError, GeminiAPIError, GnaniTTSAPIError, ElevenLabsAPIError) as exc:
        raise HTTPException(502, f"TTS ({provider}) failed: {exc}") from exc

    cost = costs.tts_cost_inr(provider, len(text), result.input_tokens, result.output_tokens)
    cost_after_cutover = costs.tts_cost_after_cutover_inr(provider, len(text), result.input_tokens, result.output_tokens)
    extra = {
        "provider": provider,
        "input_chars": len(text),
        "output_audio_seconds": round(result.audio_seconds, 2),
        "cost_after_cutover_inr": round(cost_after_cutover, 5),
        "cutover_date": costs.tts_cutover_date_str(provider),
    }
    if provider == "gemini":
        extra["input_tokens"] = result.input_tokens
        extra["output_tokens"] = result.output_tokens
    metrics = costs.StageMetrics(stage="tts", latency_ms=result.latency_ms, cost_inr=cost, extra=extra)
    return result, metrics


_STREAMING_TTS_PROVIDERS = {"sarvam", "gnani", "speechify", "fonada", "elevenlabs"}  # these four have a verified per-sentence streaming path (Sarvam/Gnani/Fonada over WebSocket, Speechify over chunked HTTP -- see SPEECHIFY_STREAM_URL above); Gemini's TTS does not, so it always falls back to one non-streaming REST call per turn


def _tts_stream_connect_info(provider: str) -> tuple[str, dict]:
    """(uri, headers) to open this provider's realtime TTS WebSocket."""
    if provider == "gnani":
        return GNANI_TTS_REALTIME_URL, {"X-API-Key-ID": K.gnani}
    return (
        f"{SARVAM_TTS_STREAM_URL}?model={SARVAM_CONFIG.tts_model}&send_completion_event=true",
        {"api-subscription-key": K.sarvam},
    )


def _tts_stream_sentence_frames(provider: str, sentence: str, voice: str | None) -> list[str]:
    """JSON text frames to send for one sentence's worth of synthesis. Gnani
    takes the whole request (text+voice+model+language+audio_config) in a
    single message per sentence; Sarvam wants a separate text frame + flush."""
    if provider == "gnani":
        return [json.dumps({
            "text": sentence,
            "voice": voice or GNANI_TTS_VOICE,
            "model": GNANI_TTS_MODEL,
            "language": "hi-IN",
            "audio_config": {
                "sample_rate": GNANI_TTS_SAMPLE_RATE,
                "num_channels": 1,
                "sample_width": 2,
                "encoding": "pcm_s16le",
                "container": "raw",
            },
        })]
    return [
        json.dumps({"type": "text", "data": {"text": sentence}}),
        json.dumps({"type": "flush"}),
    ]


def _tts_stream_parse_message(provider: str, raw: str) -> tuple[str | None, bytes | str | None]:
    """Returns ("audio", pcm_bytes) | ("final", None) | ("error", message) | (None, None)."""
    msg = json.loads(raw)
    mtype = msg.get("type")
    if provider == "gnani":
        if mtype == "audio":
            audio_b64 = msg.get("data", {}).get("audio") or ""
            return ("audio", base64.b64decode(audio_b64)) if audio_b64 else (None, None)
        if mtype == "complete":
            return ("final", None)
        if mtype == "error":
            return ("error", msg.get("message", "unknown TTS stream error"))
        return (None, None)
    if mtype == "audio":
        return ("audio", base64.b64decode(msg["data"]["audio"]))
    if mtype == "event" and msg.get("data", {}).get("event_type") == "final":
        return ("final", None)
    if mtype == "error":
        return ("error", msg.get("data", {}).get("message", "unknown TTS stream error"))
    return (None, None)


_SENTENCE_END_CHARS = ".!?।\n"  # Latin + Devanagari full stop, for chunking LLM token deltas into TTS-sized pieces


def _split_sentences(buffer: str) -> tuple[list[str], str]:
    """Pops every complete sentence off the front of buffer. Returns
    (sentences, remaining_buffer) -- remaining_buffer is whatever's left
    after the last sentence-ending char, not yet a full sentence."""
    sentences = []
    start = 0
    for i, ch in enumerate(buffer):
        if ch in _SENTENCE_END_CHARS:
            sentence = buffer[start : i + 1].strip()
            if _has_speakable_text(sentence):
                sentences.append(sentence)
            elif sentence and sentences:
                sentences[-1] += sentence  # "..." / "?!": keep the punctuation with its sentence
            start = i + 1
    return sentences, buffer[start:]


def _has_speakable_text(text: str) -> bool:
    """A "sentence" of only punctuation ("." from "75298...") must never reach
    TTS: Sarvam rejects it ("Text must contain at least one character from the
    allowed languages") and that one error ended the whole reply (2026-11-13)."""
    return bool(re.search(r"[\wऀ-ॿ]", text))


# ---------------------------------------------------------------- what the caller actually heard
#
# The server only knows what it DELIVERED to the browser, and TTS runs far
# faster than real time (Bulbul: a 28s reply in ~6s), so by the time the
# caller interrupts, everything has usually been "delivered" -- and the old
# logic saved the whole reply as said. Found in a real call (2026-11-13):
# the caller heard 3 sentences of a 7-sentence monologue, interrupted, and the
# bot then talked as if the surprise and the offer had been heard. Only the
# browser knows what was actually PLAYED, so it reports that with its
# barge-in message and these helpers turn the report into "heard" / "not heard".

_SAMPLES_PER_CHAR_DEFAULT = 1450  # ~0.06s of 24kHz audio per character; only used for a sentence still being synthesised
_HEARD_TOLERANCE_SAMPLES = 2400  # 0.1s: if the caller was within this of a sentence's end, they heard it


def _locate_played(played: int, audio_samples: list[int], sentences: list[str], finals: int) -> tuple[int, float]:
    """Maps "the browser played this many samples of the reply" to
    (k, f): the first k sentences were heard in full and the caller got a
    fraction f (0 to 1) into sentence k. audio_samples[i] is how many samples
    of sentence i the server delivered (complete for i < finals)."""
    done = [n for i, n in enumerate(audio_samples) if i < finals and n > 0]
    done_chars = sum(len(sentences[i]) for i, n in enumerate(audio_samples) if i < finals and n > 0 and i < len(sentences))
    spc = (sum(done) / done_chars) if done and done_chars else _SAMPLES_PER_CHAR_DEFAULT
    pos = 0
    for k, n in enumerate(audio_samples):
        if k < finals:
            if played >= pos + n - _HEARD_TOLERANCE_SAMPLES:
                pos += n
                continue
            return k, max(0.0, (played - pos) / max(n, 1))
        # still being synthesised: its real length is not known yet
        est = max(n, len(sentences[k]) * spc) if k < len(sentences) else n
        return k, max(0.0, min(1.0, (played - pos) / max(est, 1)))
    return len(audio_samples), 0.0  # every delivered sentence was played out


def _cut_point(full_reply: str, sentences: list[str], k: int, f: float) -> int:
    """Index into full_reply just after the last word the caller heard: k
    whole sentences, plus the first floor(f * words) words of sentence k.
    Rounds down on purpose -- better to repeat a word than to claim one."""
    pos = 0
    for s in sentences[:k]:
        i = full_reply.find(s, pos)
        if i < 0:
            return pos
        pos = i + len(s)
    if f > 0 and k < len(sentences):
        s = sentences[k]
        i = full_reply.find(s, pos)
        if i >= 0:
            words = list(re.finditer(r"\S+", s))
            n = int(f * len(words))
            if n > 0:
                pos = i + words[n - 1].end()
    return pos


_INTERRUPT_REMAINDER_MAX_CHARS = 500


def _interrupted_reply(full_reply: str, heard: str) -> str:
    """The assistant message stored in history after an interruption: only
    what was heard, then a note for the model. The note includes what it was
    about to say next, so it can pick up from there even when that is not in
    the system prompt."""
    remaining = full_reply[len(heard):].strip() if full_reply.startswith(heard) else ""
    if heard and not remaining:
        return heard  # they heard all of it; the interruption came at the very end
    planned = ""
    if remaining:
        shown = remaining if len(remaining) <= _INTERRUPT_REMAINDER_MAX_CHARS else remaining[:_INTERRUPT_REMAINDER_MAX_CHARS] + "..."
        planned = f" What you were about to say next, which they did NOT hear: \u00ab{shown}\u00bb."
    if heard:
        return (f"{heard} [INTERRUPTED HERE -- the user started speaking before you finished. They heard only the words above and nothing after that point.{planned} "
                "Briefly acknowledge what they just said, then continue from where you left off (say what they have not heard yet, in short, natural words) "
                "instead of restarting or repeating what they already heard. Never mention or read out this note.]")
    return ("[INTERRUPTED IMMEDIATELY -- the user started speaking before you said anything, so they heard none of your planned reply."
            f"{planned} Respond to what they said, then bring up what matters from your planned reply. Never mention or read out this note.]")


def _heard_prefix(full_reply: str, progress: dict) -> str:
    """The part of full_reply the caller heard. Prefers the browser's
    playback report; without one (old page, or a barge-in that never reached
    the server) falls back to what was fully delivered, the old behaviour."""
    sentences = list(progress.get("sent_sentences") or []) or [full_reply]
    report = progress.get("heard_report") or {}
    state = progress.get("tts_state") or {}
    if "played_samples" in report:
        k, f = _locate_played(int(report["played_samples"]), list(progress.get("audio_samples") or []), sentences,
                              int(state.get("finals_received", 0)))
    elif "sentences" in report:
        k, f = int(report["sentences"]), float(report.get("fraction", 0.0))
    else:
        k, f = int(state.get("finals_received", 0)), 0.0
    k = max(0, min(k, len(sentences)))
    return full_reply[:_cut_point(full_reply, sentences, k, max(0.0, min(f, 1.0)))].strip()


def _revise_committed_history(progress: dict) -> None:
    """The caller's playback report can arrive after the turn already saved
    its reply (it usually does: the server finishes long before playback
    does). Rewrite that saved reply to what was really heard."""
    turn = progress.get("assistant_turn")
    full_reply = progress.get("full_reply")
    if turn is None or full_reply is None:
        return
    heard = _heard_prefix(full_reply, progress)
    turn.content = _interrupted_reply(full_reply, heard)
    logger.info("pipeline-stream: caller interrupted -- history now keeps %d of %d chars as heard: %r",
                len(heard), len(full_reply), heard[-60:])


# ---------------------------------------------------------------- unfinished phone numbers
#
# silence_duration_ms=300 ends a turn at any 0.3s pause, and people pause
# between groups when they dictate a number ("752... 98... 668... 50"). In a
# real call (2026-11-13) the bot answered after "75298" and again after the
# next group, and read back a wrong number while the caller was still talking.
# So when what the caller said ends in an unfinished number, and the talk is
# about a number, the turn is held for NUMBER_HOLD_S to let them carry on; the
# pieces are joined into one turn, and 10 digits answer at once.
NUMBER_HOLD_S = float(os.environ.get("NUMBER_HOLD_S", "2.0"))
NUMBER_HOLD_CONTINUE_S = 8.0  # once they start speaking again, wait this long for that piece's transcript
NUMBER_MAX_HOLDS = 4
_DIGIT_WORDS = {
    "zero", "oh", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine",
    "ज़ीरो", "जीरो", "वन", "टू", "थ्री", "फोर", "फ़ोर", "फाइव", "फ़ाइव", "सिक्स", "सेवन", "एट", "नाइन",
    "शून्य", "एक", "दो", "तीन", "चार", "पांच", "पाँच", "छह", "छः", "छे", "सात", "आठ", "नौ",
}
_DIGIT_REPEAT = {"double": 1, "डबल": 1, "triple": 2, "ट्रिपल": 2}  # extra digits on top of the one that follows
_NUMBER_TALK = re.compile(r"नंबर|नम्बर|number|मोबाइल|mobile|फ़ोन|फोन|phone|लिखिए|लिखो|लिख लीजिए|नोट|note|ओटीपी|otp", re.I)


def _trailing_digit_count(text: str) -> int:
    """How many digits the caller's words END with: "हां लिखिए 75298" -> 5,
    "डबल सिक्स एट" -> 4, "भेज दो" -> 1 ("दो" here means "give")."""
    count = 0
    for tok in reversed(re.findall(r"\d+|[A-Za-z]+|[ऀ-ॣ०-ॿ]+", text)):
        low = tok.lower()
        if tok.isdigit():
            count += len(tok)
        elif low in _DIGIT_WORDS:
            count += 1
        elif low in _DIGIT_REPEAT and count:
            count += _DIGIT_REPEAT[low]
        else:
            break
    return count


# "हां लिखिए।" / "नोट कीजिए" / "मेरा नंबर है": the number is about to follow. Found
# in a live test: the caller paused after "लिखिए", the turn ended there, and the
# bot answered right as the digits started.
_NUMBER_INTRO_END = re.compile(
    r"(लिखिए|लिखिये|लिखो|लिख लीजिए|लिख लीजिये|लिख लो|नोट कीजिए|नोट कीजिये|नोट करिए|नोट करो|नोट कर लीजिए|नोट कर लो|"
    r"नंबर है|नम्बर है|नंबर|नम्बर|number is|number)\W*$", re.I)


def _unfinished_number(text: str, last_bot_reply: str) -> bool:
    n = _trailing_digit_count(text)
    if n == 0:
        # Only when the bot has just been talking about the number (it asked for
        # it), so "...नोट कर लीजिए" as a request still gets an immediate answer.
        return bool(_NUMBER_INTRO_END.search(text) and _NUMBER_TALK.search(last_bot_reply))
    if not 2 <= n <= 9:
        return False  # nothing to wait for, or a full 10-digit number already
    if re.search(r"(?:19|20)\d\d\W*$", text) and n == 4:
        return False  # a year ("31 दिसंबर 2026"), not a phone number
    return bool(_NUMBER_TALK.search(text) or _NUMBER_TALK.search(last_bot_reply))


def _merge_stt_metrics(first: "costs.StageMetrics", second: "costs.StageMetrics", text: str) -> "costs.StageMetrics":
    seconds = first.extra.get("input_audio_seconds", 0) + second.extra.get("input_audio_seconds", 0)
    return costs.StageMetrics(stage="stt", latency_ms=second.latency_ms, cost_inr=first.cost_inr + second.cost_inr,
                              extra={**second.extra, "input_audio_seconds": round(seconds, 2), "output_transcript_chars": len(text)})


_LEADING_SILENCE_THRESHOLD = 350  # 16-bit sample amplitude, roughly -39 dBFS
_LEADING_SILENCE_KEEP_MS = 20  # keep a sliver before the first sound so the onset isn't clipped
_LEADING_SILENCE_MAX_BYTES = 48_000  # ~1s at 24kHz: stop trimming, in case a voice is just very quiet


def _trim_leading_silence(pcm: bytes, sample_rate: int) -> bytes:
    """Drops 16-bit PCM before the first audible sample, or returns b"" if the
    whole chunk is silent. TTS audio opens with silence the listener waits
    through: measured ~120-140ms on Bulbul, ~180-440ms on Fonada."""
    samples = array.array("h")
    samples.frombytes(pcm[: len(pcm) // 2 * 2])
    for i, sample in enumerate(samples):
        if abs(sample) > _LEADING_SILENCE_THRESHOLD:
            start = max(0, i - int(sample_rate * _LEADING_SILENCE_KEEP_MS / 1000))
            return pcm[start * 2 :]
    return b""


def _normalize_transcript(text: str) -> str:
    """Case/whitespace-only normalization for comparing a speculative partial
    against the real final transcript. Deliberately conservative -- it must
    never call two MEANINGFULLY different transcripts a match, so it only
    smooths over formatting noise, not wording."""
    return " ".join(text.lower().split())


class _SpeculationGate:
    """Holds everything a speculative run_llm_and_tts() call would send to
    the browser (audio bytes, partial-text events, turn_metrics) until the
    real final transcript confirms the partial transcript it started from
    was correct. CONFIRMED LIVE (2026-11-03): Sarvam's transcript.partial
    events are noisy and frequently diverge from transcript.final (e.g.
    overshooting with an extra trailing word, or resetting momentarily to
    empty), so a speculative run is a bet that pays off some of the time,
    not a sure thing -- nothing it produces may ever reach the browser
    until that bet is confirmed won. If the bet is lost, release() is
    simply never called: the run finishes in the background with its
    output permanently stuck in this buffer, and a normal, non-speculative
    run starts fresh from the real transcript (see stt_to_turns()'s
    transcript.final handler)."""

    def __init__(self) -> None:
        self.confirmed = False
        self._queue: list[tuple[str, object]] = []  # ("bytes", payload) | ("json", payload) | ("call", callable)

    def defer(self, fn) -> None:
        """Queue a zero-arg callable (e.g. committing this turn to the
        shared conversation history) to run only once/if confirmed."""
        if self.confirmed:
            fn()
        else:
            self._queue.append(("call", fn))

    async def emit_bytes(self, websocket: WebSocket, payload: bytes) -> None:
        if self.confirmed:
            await websocket.send_bytes(payload)
        else:
            self._queue.append(("bytes", payload))

    async def emit_json(self, websocket: WebSocket, msg: dict) -> None:
        if self.confirmed:
            await websocket.send_json(msg)
        else:
            self._queue.append(("json", msg))

    async def release(self, websocket: WebSocket) -> None:
        """Flush everything buffered so far, in order, THEN flip to
        confirmed -- not the other way around, so anything still arriving
        from the (still-running) speculative task while this flush is
        in-flight gets appended to the same queue and drained by this same
        loop (list iteration here keeps picking up new appends) instead of
        racing ahead of it via the direct-send path and arriving out of
        order."""
        while self._queue:
            kind, payload = self._queue.pop(0)
            if kind == "bytes":
                await websocket.send_bytes(payload)
            elif kind == "json":
                await websocket.send_json(payload)
            else:
                payload()
        self.confirmed = True


class StartSessionRequest(BaseModel):
    system_prompt: str | None = None
    llm_provider: str = "sarvam"  # "sarvam" | "gemini"
    tts_provider: str = "sarvam"  # "sarvam" | "gemini"
    tts_voice: str | None = None  # speaker (sarvam) or voice name (gemini); None = provider default


class StartSessionResponse(BaseModel):
    session_id: str
    llm_provider: str
    tts_provider: str
    system_prompt: str


class TTSOnlyRequest(BaseModel):
    text: str
    tts_provider: str = "sarvam"  # "sarvam" | "gemini"
    tts_voice: str | None = None
    api_keys: dict | None = None


@app.post("/api/session/start", response_model=StartSessionResponse, tags=["Earlier REST bot"], summary="Start a REST-pipeline session")
def start_session(req: StartSessionRequest):
    _validate_provider("llm", req.llm_provider)
    _validate_provider("tts", req.tts_provider)

    system_prompt = (req.system_prompt or "").strip() or DEFAULT_SYSTEM_PROMPT
    session_id = str(uuid.uuid4())
    SESSIONS[session_id] = {
        "conversation": Conversation(system_prompt=system_prompt),
        "llm_provider": req.llm_provider,
        "tts_provider": req.tts_provider,
        "tts_voice": req.tts_voice,
    }
    logger.info("session %s started, llm=%s tts=%s", session_id, req.llm_provider, req.tts_provider)
    return StartSessionResponse(
        session_id=session_id, llm_provider=req.llm_provider, tts_provider=req.tts_provider, system_prompt=system_prompt
    )


@app.post("/api/converse", tags=["Earlier REST bot"], summary="Send one recorded utterance, get the bot's reply (audio + text + metrics)")
async def converse(
    session_id: str = Form(...),
    duration_seconds: float = Form(...),
    audio: UploadFile = File(...),
):
    session = SESSIONS.get(session_id)
    if session is None:
        raise HTTPException(404, "Unknown session_id -- call /api/session/start first")

    conversation: Conversation = session["conversation"]
    llm_provider: str = session["llm_provider"]
    tts_provider: str = session["tts_provider"]
    tts_voice: str | None = session.get("tts_voice")
    audio_bytes = await audio.read()

    # --- STT ---
    try:
        stt_result = _client("sarvam").transcribe(
            audio_bytes, audio.filename or "utterance.webm", audio.content_type or "audio/webm"
        )
    except SarvamAPIError as exc:
        raise HTTPException(502, f"STT failed: {exc}") from exc

    stt_metrics = costs.StageMetrics(
        stage="stt",
        latency_ms=stt_result.latency_ms,
        cost_inr=costs.stt_cost_inr("sarvam", duration_seconds),
        extra={"provider": "sarvam", "input_audio_seconds": round(duration_seconds, 2), "output_transcript_chars": len(stt_result.transcript)},
    )

    if not stt_result.transcript:
        turn = costs.TurnMetrics(stt=stt_metrics)
        return {
            "transcript": "",
            "reply_text": "",
            "audio_base64": "",
            "note": "no speech detected, skipped LLM and TTS",
            "metrics": turn.to_dict(),
        }

    conversation.add_user(stt_result.transcript)

    # --- LLM ---
    try:
        chat_result = _llm_chat(llm_provider, conversation.messages())
    except (SarvamAPIError, GeminiAPIError, OpenAICompatAPIError) as exc:
        raise HTTPException(502, f"LLM ({llm_provider}) failed: {exc}") from exc

    conversation.add_assistant(chat_result.reply)
    input_cost, output_cost, llm_total_cost = costs.llm_cost_inr(
        llm_provider, chat_result.input_tokens, chat_result.output_tokens
    )
    llm_metrics = costs.StageMetrics(
        stage="llm",
        latency_ms=chat_result.latency_ms,
        cost_inr=llm_total_cost,
        extra={
            "provider": llm_provider,
            "input_tokens": chat_result.input_tokens,
            "input_cost_inr": round(input_cost, 5),
            "output_tokens": chat_result.output_tokens,
            "output_cost_inr": round(output_cost, 5),
        },
    )

    # --- TTS ---
    tts_result, tts_metrics = _synthesize(tts_provider, chat_result.reply, tts_voice)

    turn = costs.TurnMetrics(stt=stt_metrics, llm=llm_metrics, tts=tts_metrics)
    logger.info(
        "turn done: stt=%.0fms llm=%.0fms tts=%.0fms total_cost=₹%.5f",
        stt_result.latency_ms, chat_result.latency_ms, tts_result.latency_ms, turn.to_dict()["total_cost_inr"],
    )

    return {
        "transcript": stt_result.transcript,
        "reply_text": chat_result.reply,
        "audio_base64": base64.b64encode(tts_result.audio_wav).decode("ascii"),
        "metrics": turn.to_dict(),
    }


@app.post("/api/tts-only", tags=["Announcement"], summary="Turn text into speech (base64 WAV) with cost and latency")
def tts_only(req: TTSOnlyRequest):
    use_keys(req.api_keys)
    text = req.text.strip()
    if not text:
        raise HTTPException(400, "text is empty")
    _validate_provider("tts", req.tts_provider)

    tts_result, tts_metrics = _synthesize(req.tts_provider, text, req.tts_voice)
    turn = costs.TurnMetrics(tts=tts_metrics)
    return {
        "audio_base64": base64.b64encode(tts_result.audio_wav).decode("ascii"),
        "metrics": turn.to_dict(),
    }


def _parse_live_usage(usage) -> dict:
    """Pull the modality breakdown out of a Gemini Live usageMetadata object."""
    input_text = input_audio = 0
    if usage.prompt_tokens_details:
        for d in usage.prompt_tokens_details:
            if d.modality == genai_types.MediaModality.TEXT:
                input_text += d.token_count or 0
            elif d.modality == genai_types.MediaModality.AUDIO:
                input_audio += d.token_count or 0
    output_audio = usage.response_token_count or 0
    thoughts = usage.thoughts_token_count or 0
    return {
        "input_text_tokens": input_text,
        "input_audio_tokens": input_audio,
        "output_audio_tokens": output_audio,
        "thoughts_tokens": thoughts,
    }


def _build_live_config(system_prompt: str, history_text: str, voice: str) -> dict:
    instruction = system_prompt
    if history_text:
        instruction = (
            f"{system_prompt}\n\nConversation so far:\n{history_text}\n"
            "Continue the conversation naturally from here."
        )
    return {
        "response_modalities": ["AUDIO"],
        "system_instruction": instruction,
        "speech_config": {"voice_config": {"prebuilt_voice_config": {"voice_name": voice}}},
        "input_audio_transcription": {},
        "output_audio_transcription": {},
    }


@app.websocket("/ws/live")
async def live_conversation(websocket: WebSocket):
    """Relays browser mic audio to Gemini Live (audio-to-audio) and streams
    the response back, turn-taking handled entirely by Gemini's own VAD --
    no client-side silence detection needed for this mode. Emits per-turn
    metrics as JSON control frames alongside the binary audio frames.

    Two session strategies, chosen by the client at connect time:
    - "continuous" (default): one Gemini Live session for the whole call.
      Lowest latency (~230ms measured), but Gemini re-bills the ENTIRE
      accumulated audio history -- including its own prior spoken replies --
      on every turn, so cost compounds with conversation length (confirmed
      directly: audio-input tokens grew 5.8x over a real 6-turn call).
    - "fresh_per_turn": close and reopen the Gemini Live session after every
      turn, carrying conversation history forward as TEXT (via
      system_instruction) instead of relying on the session's own audio
      memory. Verified directly against the live API: ~31% cheaper on a
      real 6-turn call, at the cost of a ~885ms reconnect per turn (still
      roughly 3x faster than Pipeline mode's ~3-4s turns, just not as close
      to instant as a continuous session).
    """
    await websocket.accept()
    if _client("genai") is None:
        await websocket.send_json({"type": "error", "message": "No Gemini API key: set GEMINI_API_KEY in the server's .env"})
        await websocket.close()
        return

    try:
        init_msg = await websocket.receive_json()
    except Exception:
        await websocket.close()
        return
    use_keys(init_msg.get("api_keys"))  # keys from the browser, for this call only
    system_prompt = (init_msg.get("system_prompt") or "").strip() or DEFAULT_SYSTEM_PROMPT
    voice = init_msg.get("voice") or "Kore"
    strategy = init_msg.get("session_strategy") or "continuous"
    if strategy not in ("continuous", "fresh_per_turn"):
        strategy = "continuous"

    logger.info("live session connecting, voice=%s strategy=%s", voice, strategy)

    # Mutable so browser_to_gemini() always forwards to whichever session is
    # currently live, even as fresh_per_turn tears one down and stands up the
    # next. None during the brief reconnect gap. Audio arriving during that
    # gap is buffered (not dropped) and flushed to the new session the
    # instant it connects -- confirmed directly that dropping it instead
    # loses the user's entire next utterance if they start talking again
    # within the ~1-1.2s reconnect window, not just clips the start of it.
    session_holder: dict = {"session": None}
    sent_ready = {"done": False}
    pending_buffer: list[bytes] = []
    MAX_BUFFERED_CHUNKS = 50  # ~5s of audio at ~100ms/chunk; safety cap only

    async def browser_to_gemini():
        while True:
            data = await websocket.receive_bytes()
            session = session_holder["session"]
            if session is None:
                pending_buffer.append(data)
                del pending_buffer[:-MAX_BUFFERED_CHUNKS]
                continue
            try:
                await session.send_realtime_input(
                    audio=genai_types.Blob(data=data, mime_type="audio/pcm;rate=16000")
                )
            except Exception:
                pending_buffer.append(data)  # session died mid-send; carry forward to the next one

    async def run_one_turn(session, turn_state) -> tuple[str, str]:
        """Consume session.receive() until turn_complete. Returns (user_text, bot_text)
        so fresh_per_turn can fold them into the next session's text history."""
        user_text_parts: list[str] = []
        bot_text_parts: list[str] = []
        async for response in session.receive():
            sc = response.server_content
            if sc:
                if sc.input_transcription and sc.input_transcription.text:
                    user_text_parts.append(sc.input_transcription.text)
                    await websocket.send_json(
                        {"type": "transcript", "role": "user", "text": sc.input_transcription.text}
                    )
                    turn_state["t0"] = time.perf_counter()
                    turn_state["waiting_first_audio"] = True
                if sc.output_transcription and sc.output_transcription.text:
                    bot_text_parts.append(sc.output_transcription.text)
                    await websocket.send_json(
                        {"type": "transcript_partial", "role": "bot", "text": sc.output_transcription.text}
                    )
                if sc.interrupted:
                    await websocket.send_json({"type": "interrupted"})

            if response.data:
                if turn_state["waiting_first_audio"] and turn_state["t0"] is not None:
                    turn_state["first_audio_latency_ms"] = (time.perf_counter() - turn_state["t0"]) * 1000
                    turn_state["waiting_first_audio"] = False
                await websocket.send_bytes(response.data)

            if sc and sc.turn_complete:
                usage = response.usage_metadata
                if usage:
                    parsed = _parse_live_usage(usage)
                    cost = costs.live_cost_inr(
                        parsed["input_text_tokens"],
                        parsed["input_audio_tokens"],
                        parsed["output_audio_tokens"],
                        parsed["thoughts_tokens"],
                    )
                    live_metrics = costs.StageMetrics(
                        stage="live",
                        latency_ms=turn_state.pop("first_audio_latency_ms", 0.0),
                        cost_inr=cost,
                        extra={"provider": "gemini", "session_strategy": strategy, **parsed},
                    )
                    turn = costs.TurnMetrics(live=live_metrics)
                    await websocket.send_json({"type": "turn_metrics", "data": turn.to_dict()})
                    logger.info("live turn done: cost=₹%.5f latency=%.0fms strategy=%s", cost, live_metrics.latency_ms, strategy)
                return "".join(user_text_parts), "".join(bot_text_parts)
        return "".join(user_text_parts), "".join(bot_text_parts)

    async def gemini_loop():
        turn_state = {"t0": None, "waiting_first_audio": False}
        history_text = ""
        turn_num = 0
        while True:
            turn_num += 1
            config = _build_live_config(system_prompt, history_text, voice)
            t_connect0 = time.perf_counter()
            logger.info("live: connecting session for turn %d (strategy=%s)", turn_num, strategy)
            async with _client("genai").aio.live.connect(model=GEMINI_LIVE_MODEL, config=config) as session:
                logger.info("live: session for turn %d connected in %.0fms", turn_num, (time.perf_counter() - t_connect0) * 1000)
                session_holder["session"] = session
                if pending_buffer:
                    flushed, pending_buffer[:] = list(pending_buffer), []
                    for chunk in flushed:
                        try:
                            await session.send_realtime_input(
                                audio=genai_types.Blob(data=chunk, mime_type="audio/pcm;rate=16000")
                            )
                        except Exception:
                            pass
                    logger.info("live: flushed %d buffered audio chunks to turn %d's session", len(flushed), turn_num)
                if not sent_ready["done"]:
                    await websocket.send_json({"type": "ready"})
                    sent_ready["done"] = True

                if strategy == "fresh_per_turn":
                    user_text, bot_text = await run_one_turn(session, turn_state)
                    history_text += f"User: {user_text}\nYou: {bot_text}\n"
                    session_holder["session"] = None
                    # loop back: reconnect with history_text folded into the
                    # next session's system_instruction
                else:
                    # continuous: session.receive()'s generator exhausts after
                    # each turn (confirmed directly) -- re-subscribe forever on
                    # this SAME session rather than reconnecting
                    while True:
                        await run_one_turn(session, turn_state)

    try:
        await asyncio.gather(browser_to_gemini(), gemini_loop())
    except WebSocketDisconnect:
        logger.info("live session: browser disconnected")
    except Exception as exc:
        logger.exception("live session error")
        try:
            await websocket.send_json({"type": "error", "message": str(exc)})
        except Exception:
            pass
    finally:
        try:
            await websocket.close()
        except Exception:
            pass


@app.websocket("/ws/pipeline-stream")
async def pipeline_stream(websocket: WebSocket):
    """Every call (browser, phone, incoming: the phone bridge also comes through here) gets its own
    HTTP client for the LLM, reused across its turns and closed when the call ends (call_http.py)."""
    async with call_http.call_session():
        await _pipeline_stream_call(websocket)


async def _pipeline_stream_call(websocket: WebSocket):
    """Realtime-streaming Pipeline mode: replaces record-then-POST with a
    continuous WebSocket relay to a realtime STT provider -- Sarvam
    (saaras:v3-realtime, the default) or Deepgram (Nova-3 Multilingual),
    picked per-call via stt_provider. Both do their own server-side VAD;
    Sarvam finalizes a transcript ~250ms after speech ends (measured live).
    The Deepgram path is implemented per its documented message shapes but
    NOT live-verified (no Deepgram key available while building this) -- see
    README's "Known gaps" section.

    LLM and TTS are pipelined, not sequential: the LLM reply streams token by
    token, gets chunked into sentences as they complete, and each sentence is
    piped into Sarvam's streaming TTS WebSocket (bulbul v4 flash) as soon as
    it's ready -- so TTS synthesis for sentence 1 overlaps with the LLM still
    generating sentence 2+, instead of waiting for the whole reply before any
    synthesis starts. Audio chunks (raw PCM, 24kHz, verified live) are
    forwarded to the browser the instant they arrive, same as Gemini Live's
    playback model. This applies when tts_provider is sarvam or gnani --
    both have a verified per-sentence streaming WS (see
    _tts_stream_connect_info() et al. for the two different wire protocols).
    Gemini's TTS has no verified streaming WS, so that path still buffers the
    full LLM reply then does one non-streaming TTS call, same as before.

    llm_provider also now accepts groq_maverick, groq_llama31, and
    gnani_evon alongside sarvam/gemini -- see _llm_chat_stream() for the
    dispatch and costs.py for the caveats on Groq's two models' pricing.
    """
    await websocket.accept()
    try:
        init_msg = await websocket.receive_json()
    except Exception:
        await websocket.close()
        return
    use_keys(init_msg.get("api_keys"))  # keys from the browser, for this call only
    system_prompt = (init_msg.get("system_prompt") or "").strip() or DEFAULT_SYSTEM_PROMPT
    llm_provider = init_msg.get("llm_provider") or "sarvam"
    call_http.warm(llm_provider)  # open the model API connection now, not on the first turn
    tts_provider = init_msg.get("tts_provider") or "sarvam"
    stt_provider = init_msg.get("stt_provider") or "sarvam"
    tts_voice = init_msg.get("tts_voice") or None
    tts_model = init_msg.get("tts_model") or None  # speechify only for now: "simba-3.0" | "simba-3.5"
    # Experimental, opt-in, Sarvam-only for now (see stt_to_turns()'s
    # transcript.partial handling below and README's "Known gaps" section
    # for why only Sarvam).
    speculative_llm = bool(init_msg.get("speculative_llm")) and stt_provider == "sarvam"
    # Opt-in rewrites of what goes to TTS only -- see speech_style.py. History
    # keeps the LLM's own text either way.
    speech = speech_style.SpeechStyle(
        casual=bool(init_msg.get("casual_speech")),
        english_numbers=bool(init_msg.get("numbers_in_english")),
    )
    # Opt-in prompt add-ons (callback booking, off-topic handling) -- see call_behaviour.py.
    system_prompt = call_behaviour.apply(
        system_prompt, bool(init_msg.get("callback_booking")), bool(init_msg.get("off_topic_handling"))
    )

    if stt_provider == "sarvam" and not K.sarvam:
        await websocket.send_json({"type": "error", "message": "No Sarvam API key: set SARVAM_API_KEY in the server's .env"})
        await websocket.close()
        return
    stt_unconfigured = ((stt_provider == "deepgram" and not K.deepgram) or (stt_provider == "gnani" and not K.gnani)
                        or (stt_provider == "elevenlabs" and not K.elevenlabs))
    if stt_provider not in _STT_PROVIDERS or stt_unconfigured:
        await websocket.send_json({"type": "error", "message": f"Invalid or unconfigured stt_provider: {stt_provider}"})
        await websocket.close()
        return
    llm_error = _llm_provider_error(llm_provider)
    if llm_error:
        await websocket.send_json({"type": "error", "message": llm_error})
        await websocket.close()
        return
    tts_unconfigured = (
        (tts_provider == "gemini" and _client("gemini") is None)
        or (tts_provider == "speechify" and not K.speechify)
        or (tts_provider == "fonada" and not K.fonada)
        or (tts_provider == "elevenlabs" and not K.elevenlabs)
    )
    if tts_provider not in _TTS_PROVIDERS or tts_unconfigured:
        await websocket.send_json({"type": "error", "message": f"Invalid or unconfigured tts_provider: {tts_provider}"})
        await websocket.close()
        return
    if tts_model is not None and tts_model not in SPEECHIFY_MODELS:
        await websocket.send_json({"type": "error", "message": f"Invalid tts_model: {tts_model}"})
        await websocket.close()
        return

    # One shared client for the whole call, not one per sentence -- avoids
    # paying a fresh TCP+TLS handshake (confirmed live: ~60-110ms) on every
    # single sentence. Scoped to the WS session so later turns reuse the
    # same keep-alive connection too.
    speechify_http_client = httpx.AsyncClient(timeout=30.0) if tts_provider == "speechify" else None
    if speechify_http_client is not None:
        # Fire-and-forget connection warmup: establishes the TCP+TLS
        # handshake to api.speechify.ai now, while the user is still
        # speaking their first turn, instead of paying it on the critical
        # path of the first TTS call. GET /v1/voices?limit=1 is cheap and
        # discarded -- only the connection it opens (reused by the shared
        # client above) matters. Errors here are silently ignored: a failed
        # warmup just means the real first TTS call pays the handshake cost
        # itself, same as before this existed.
        async def _warm_speechify_connection() -> None:
            try:
                await speechify_http_client.get(
                    "https://api.speechify.ai/v1/voices",
                    headers={"Authorization": f"Bearer {K.speechify}"},
                    params={"limit": 1},
                )
            except Exception:
                pass
        asyncio.create_task(_warm_speechify_connection())

    elevenlabs_http_client = httpx.AsyncClient(timeout=30.0) if tts_provider == "elevenlabs" else None
    if elevenlabs_http_client is not None:
        # Warm the connection AND the voice now, while the caller is still speaking, so the first
        # sentence pays for neither the TLS handshake nor a cold voice.
        asyncio.create_task(_elevenlabs_warm_voice(elevenlabs_http_client, tts_voice or ELEVENLABS_VOICE_ID))

    conversation = Conversation(system_prompt=system_prompt)
    if stt_provider == "elevenlabs":
        stt_uri = (
            f"{ELEVENLABS_STT_URL}?model_id={ELEVENLABS_STT_MODEL}&audio_format=pcm_16000&language_code=hi"
            f"&commit_strategy=vad&vad_silence_threshold_secs={ELEVENLABS_STT_SILENCE_S}"
        )
        stt_headers = {"xi-api-key": K.elevenlabs}
    elif stt_provider == "deepgram":
        stt_uri = (
            f"{DEEPGRAM_REALTIME_STT_URL}?model={DEEPGRAM_REALTIME_STT_MODEL}&language=multi"
            "&encoding=linear16&sample_rate=16000&interim_results=true&vad_events=true"
            "&endpointing=500&utterance_end_ms=1000"
        )
        stt_headers = {"Authorization": f"Token {K.deepgram}"}
    elif stt_provider == "gnani":
        # No query string here -- Gnani's protocol puts everything (auth,
        # language, model, sample rate) in WebSocket upgrade headers instead.
        stt_uri = GNANI_REALTIME_STT_URL
        stt_headers = {
            "x-api-key-id": K.gnani,
            "language_code": "hi-IN",
            "model": GNANI_STT_MODEL,
            "format": GNANI_STT_FORMAT,
            "x-sample-rate": "16000",
        }
    else:
        stt_uri = (
            f"{SARVAM_REALTIME_STT_URL}?language_code=hi-IN&model={SARVAM_REALTIME_STT_MODEL}"
            f"&stream_type=fast&encoding=linear16&sample_rate=16000&silence_duration_ms={SARVAM_STT_SILENCE_MS}"
        )
        stt_headers = {"api-subscription-key": K.sarvam}
    try:
        stt_ws = await websockets.connect(stt_uri, additional_headers=stt_headers)
    except Exception as exc:
        logger.exception("pipeline-stream: could not connect to %s realtime STT", stt_provider)
        await websocket.send_json({"type": "error", "message": f"Could not connect to {stt_provider} realtime STT: {exc}"})
        await websocket.close()
        return

    logger.info("pipeline-stream: connected, stt=%s llm=%s tts=%s", stt_provider, llm_provider, tts_provider)
    await websocket.send_json({"type": "ready"})

    # Audio-duration bookkeeping for STT cost (per minute billing, needs the
    # actual seconds of audio in this utterance) -- counted server-side from
    # bytes forwarded between speech-start and speech-end, since this mode
    # streams continuously rather than recording one discrete blob.
    # bytes_unbilled = audio forwarded since the last billed turn. Sarvam bills
    # all audio it receives, including silence and the time the bot is talking
    # (confirmed 2026-11-05: session.end.audio_duration_s tracks audio sent, not
    # connected time), so bytes_since_speech_start alone under-reported STT cost.
    audio_state = {"bytes_since_speech_start": 0, "speech_active": False, "bytes_unbilled": 0}
    turn_state: dict = {"speech_end_t": None, "latest_partial": ""}
    gnani_frame_buffer = bytearray()  # Gnani wants exactly-1024-byte frames; the browser's own chunk size doesn't match, so re-buffer here

    # Speculative-execution bookkeeping (Sarvam only -- see speculative_llm
    # above). "task" is the in-flight speculative run_llm_and_tts() call,
    # "gate" is what's holding its output back, "text" is the partial
    # transcript it was started from (for comparing against the real final
    # transcript once that arrives). None whenever no speculative run is
    # in flight for the current utterance.
    speculation: dict = {"task": None, "gate": None, "text": None}
    # Strong references for abandoned (mismatched) speculative tasks -- a
    # bare asyncio.create_task() result with nothing else holding onto it
    # can get garbage-collected while still pending. Discarded once each
    # task finishes so this doesn't grow across a long session.
    background_tasks: set[asyncio.Task] = set()
    # Turns started by inject_user_text rather than the STT (see browser_to_stt). Normal turns end
    # with the connection because stt_to_turns() awaits them; these run on their own, so the
    # teardown below cancels them (else a reply still being generated when the caller hangs up
    # tries to write to a closed socket).
    injected_turns: set[asyncio.Task] = set()

    # Barge-in bookkeeping for the turn currently playing out (if any).
    # pipeline-stream.js detects a loud mic locally (dBFS threshold) while
    # the bot is speaking and sends {"type": "client_barge_in"} the instant
    # it does, well before any STT provider's own VAD round-trips a
    # speech_start back -- browser_to_stt() below sets barge_in_event, and
    # run_llm_and_tts() checks it to stop feeding the TTS pipeline further
    # sentences and to truncate what gets committed to conversation history
    # to only what was actually sent to the browser before the interrupt
    # (see turn_progress["sent_sentences"]).
    current_turn: dict = {"barge_in_event": None, "progress": None}

    async def browser_to_stt():
        while True:
            # No timeout here used to mean a browser that stops sending audio
            # (hardware mute that fully cuts the track, mic permission
            # revoked mid-call, a backgrounded/throttled tab) left this
            # blocked forever -- asyncio.gather() waits for BOTH coroutines,
            # so stt_to_turns() being idle too meant the whole session just
            # hung with no error, no disconnect, nothing visible to the user
            # ("sometimes just keeps on listening" even with the mic off).
            # A real, functioning mic keeps delivering frames every ~100ms
            # even during silence, so 45s of total silence from the browser
            # side is a reliable "something's actually wrong" signal.
            #
            # Uses the raw receive() (not receive_bytes()) so this same loop
            # can also see text frames -- pipeline-stream.js's local dBFS
            # barge-in detector sends a {"type": "client_barge_in"} text
            # frame on the same WebSocket as the binary audio, and this is
            # the only place reading from it.
            try:
                message = await asyncio.wait_for(websocket.receive(), timeout=45.0)
            except asyncio.TimeoutError:
                logger.warning("pipeline-stream: no audio from browser for 45s -- ending session")
                try:
                    await websocket.send_json({
                        "type": "error",
                        "message": "No microphone audio received for 45 seconds -- check that your mic is active and not muted, then start a new conversation.",
                    })
                except Exception:
                    pass
                await stt_ws.close()  # unblocks stt_to_turns()'s `async for raw in stt_ws`, so the gather can finish and the session closes cleanly instead of hanging
                return
            if message["type"] == "websocket.disconnect":
                raise WebSocketDisconnect(message.get("code", 1000))
            if message.get("text") is not None:
                try:
                    ctrl = json.loads(message["text"])
                except (TypeError, ValueError):
                    continue
                if ctrl.get("type") == "client_barge_in" and current_turn["barge_in_event"] is not None:
                    current_turn["barge_in_event"].set()
                    progress = current_turn["progress"]
                    report = ctrl.get("heard")
                    if progress is not None and isinstance(report, dict):
                        progress["heard_report"] = report
                        _revise_committed_history(progress)
                elif ctrl.get("type") == "inject_user_text" and isinstance(ctrl.get("text"), str) and ctrl["text"].strip():
                    # A turn that did not come from the STT: phone_bridge sends the opening
                    # "hello" for a caller who answered and said nothing, so the bot opens the
                    # conversation. Runs as its own task: this loop must keep reading audio
                    # and barge-in messages while the reply plays.
                    text = ctrl["text"].strip()
                    injected = costs.StageMetrics(stage="stt", latency_ms=0.0, cost_inr=0.0,
                                                  extra={"provider": "injected", "input_audio_seconds": 0.0, "output_transcript_chars": len(text)})
                    await websocket.send_json({"type": "transcript", "role": "user", "text": text})
                    turn_task = asyncio.create_task(run_turn(text, injected, None))
                    injected_turns.add(turn_task)
                    turn_task.add_done_callback(injected_turns.discard)
                elif ctrl.get("type") == "keepalive" and stt_provider == "sarvam":
                    # Sent while the browser's mic gate is holding audio back
                    # (see sendMicChunk() in pipeline-stream.js). Receiving it
                    # already reset the 45s no-audio timeout above; this keeps
                    # Sarvam's end alive through long gaps too.
                    await stt_ws.send(json.dumps({"event": "ping"}))
                elif ctrl.get("type") == "keepalive" and stt_provider == "elevenlabs":
                    # ElevenLabs closes an idle connection after ~25 s, and the mic gate sends no audio
                    # while the caller is quiet: send 100 ms of silence instead.
                    await stt_ws.send(json.dumps({"message_type": "input_audio_chunk", "sample_rate": 16000, "commit": False,
                                                  "audio_base_64": base64.b64encode(b"\x00" * 3200).decode("ascii")}))
                continue
            data = message.get("bytes")
            if not data:
                continue
            audio_state["bytes_unbilled"] += len(data)
            if audio_state["speech_active"]:
                audio_state["bytes_since_speech_start"] += len(data)
            if stt_provider == "elevenlabs":
                await stt_ws.send(json.dumps({"message_type": "input_audio_chunk", "sample_rate": 16000, "commit": False,
                                              "audio_base_64": base64.b64encode(data).decode("ascii")}))
            elif stt_provider == "deepgram":
                await stt_ws.send(data)  # Deepgram's realtime WS wants raw binary PCM frames, no JSON envelope
            elif stt_provider == "gnani":
                gnani_frame_buffer.extend(data)
                while len(gnani_frame_buffer) >= GNANI_STT_FRAME_BYTES:
                    await stt_ws.send(bytes(gnani_frame_buffer[:GNANI_STT_FRAME_BYTES]))
                    del gnani_frame_buffer[:GNANI_STT_FRAME_BYTES]
            else:
                await stt_ws.send(json.dumps({"event": "audio_input", "audio": base64.b64encode(data).decode("ascii")}))

    async def run_llm_and_tts(
        transcript: str,
        stt_metrics: "costs.StageMetrics",
        turn_start_t: float | None,
        gate: "_SpeculationGate | None" = None,
        barge_in_event: "asyncio.Event | None" = None,
        turn_progress: dict | None = None,
    ) -> None:
        # gate is only set for a SPECULATIVE call (started early, from a
        # not-yet-confirmed partial transcript -- see stt_to_turns()). Every
        # outbound side effect in this function goes through emit_bytes/
        # emit_json/commit_history below instead of calling
        # websocket.send_*()/conversation.add_*() directly, so a speculative
        # call that turns out wrong leaves the browser and the shared
        # conversation history untouched -- see _SpeculationGate.
        async def emit_bytes(payload: bytes) -> None:
            if gate is not None:
                await gate.emit_bytes(websocket, payload)
            else:
                await websocket.send_bytes(payload)

        async def emit_json(msg: dict) -> None:
            if gate is not None:
                await gate.emit_json(websocket, msg)
            else:
                await websocket.send_json(msg)

        t_llm_start = time.perf_counter()
        effective_turn_start = turn_start_t if turn_start_t is not None else t_llm_start

        # Non-speculative (the common case): commit to shared history right
        # away, exactly as before. Speculative: build the LLM's view of
        # history from a local copy instead of mutating the shared
        # Conversation yet -- the real commit (both halves, together) is
        # deferred via gate.defer() below, until/if this guess is confirmed.
        # Runs for speculative guesses too, since their sentences are
        # rewritten before the guess is confirmed. A wrong guess only means
        # one extra turn counted toward the opener cooldown.
        speech.start_turn(transcript)
        if gate is None:
            conversation.add_user(transcript)
            llm_messages = conversation.messages()
        else:
            llm_messages = conversation.messages() + [{"role": "user", "content": transcript}]

        # Pipelining state shared between the LLM-sending coroutine (below)
        # and the TTS receiver task -- only used when tts_provider == sarvam.
        tts_state = {
            "sentences_sent": 0, "finals_received": 0, "sentences_finished": 0, "llm_done": False,
            "first_audio_t": None, "audio_bytes": 0, "audible": False, "trimmed_bytes": 0,
            "spoken_chars": 0,
        }
        # finals_received = sentences FULLY delivered to the browser -- the
        # only ones the history-truncation logic below is allowed to count
        # as "heard". sentences_finished = finals_received PLUS sentences
        # skipped/cut off by a barge-in -- used only to know when the Gnani
        # consumer loop (processes a queue, not one continuous stream) has
        # nothing left to do, so completion detection doesn't hang on a
        # sentence that a barge-in means will never arrive.
        tts_done = asyncio.Event()
        tts_errors: list[str] = []
        if turn_progress is not None:
            # What the browser's playback report is measured against (see
            # _locate_played): audio delivered per sentence, and live TTS progress.
            turn_progress["tts_state"] = tts_state
            turn_progress["audio_samples"] = []

        def note_audio(sentence_index: int, nbytes: int) -> None:
            if turn_progress is None:
                return
            per_sentence = turn_progress["audio_samples"]
            while len(per_sentence) <= sentence_index:
                per_sentence.append(0)
            per_sentence[sentence_index] += nbytes // 2  # 16-bit samples
        tts_ws = None
        tts_connect_task = None
        receiver_task = None
        llm_used = {"provider": llm_provider}
        use_tts_stream = tts_provider in _STREAMING_TTS_PROVIDERS
        gnani_queue: "asyncio.Queue[str | None]" = asyncio.Queue()
        speechify_queue: "asyncio.Queue[str | None]" = asyncio.Queue()

        def strip_opening_silence(pcm: bytes, sample_rate: int) -> bytes:
            """Applied until this turn's first audible audio only, so the
            natural pause between later sentences stays intact."""
            if tts_state["audible"]:
                return pcm
            trimmed = _trim_leading_silence(pcm, sample_rate)
            tts_state["trimmed_bytes"] += len(pcm) - len(trimmed)
            if trimmed or tts_state["trimmed_bytes"] >= _LEADING_SILENCE_MAX_BYTES:
                tts_state["audible"] = True
            return trimmed

        async def tts_receiver():
            """Sarvam only -- one persistent connection, sentences pipelined onto it directly."""
            try:
                async for raw in tts_ws:
                    if barge_in_event is not None and barge_in_event.is_set():
                        # ROOT CAUSE of "bot finishes its current line after
                        # being interrupted" (found 2026-11-03): the LLM loop
                        # already stops QUEUING new sentences on barge-in, but
                        # this receiver kept draining and forwarding every
                        # audio chunk already in flight for sentences handed
                        # to TTS before the interrupt -- so a sentence that
                        # was mid-synthesis when the user spoke still played
                        # out in full. Checked once per message received
                        # (same reasoning as everywhere else this event is
                        # checked): bounded by inter-chunk latency, not by
                        # how much of the sentence is left -- a few tens to
                        # low hundreds of ms of tail, not "wait for the whole
                        # sentence." tts_state["finals_received"] is
                        # deliberately NOT incremented for whatever sentence
                        # was cut off here, so the history-truncation logic
                        # below correctly does NOT count it as heard.
                        tts_done.set()
                        return
                    kind, payload = _tts_stream_parse_message(tts_provider, raw)
                    if kind == "audio":
                        payload = strip_opening_silence(payload, SARVAM_TTS_SAMPLE_RATE)
                        if not payload:
                            continue
                        if tts_state["first_audio_t"] is None:
                            tts_state["first_audio_t"] = time.perf_counter()
                        tts_state["audio_bytes"] += len(payload)
                        note_audio(tts_state["finals_received"], len(payload))
                        await emit_bytes(payload)
                    elif kind == "final":
                        tts_state["finals_received"] += 1
                        if tts_state["llm_done"] and tts_state["finals_received"] >= tts_state["sentences_sent"]:
                            tts_done.set()
                            return
                    elif kind == "error":
                        tts_errors.append(payload)
                        tts_done.set()
                        return
            except websockets.exceptions.ConnectionClosed:
                tts_done.set()

        async def fonada_tts_receiver():
            """Fonada only -- same one-persistent-connection-per-turn shape
            as tts_receiver() above (CONFIRMED LIVE 2026-11-05: one WS
            connection really does handle multiple sequential utterances
            correctly here, unlike Gnani's docs making the same claim
            falsely). Can't reuse _tts_stream_parse_message() though --
            Fonada's wire protocol puts audio in separate BINARY WS frames,
            not base64-encoded inside JSON text frames like Sarvam/Gnani."""
            try:
                async for raw in tts_ws:
                    if barge_in_event is not None and barge_in_event.is_set():
                        tts_done.set()  # same "don't finish the line" fix as tts_receiver above
                        return
                    if isinstance(raw, (bytes, bytearray)):
                        pcm = strip_opening_silence(bytes(raw), FONADA_TTS_SAMPLE_RATE)
                        if not pcm:
                            continue
                        if tts_state["first_audio_t"] is None:
                            tts_state["first_audio_t"] = time.perf_counter()
                        tts_state["audio_bytes"] += len(pcm)
                        note_audio(tts_state["finals_received"], len(pcm))
                        await emit_bytes(pcm)
                        continue
                    msg = json.loads(raw)
                    mtype = msg.get("type")
                    if mtype == "end":
                        tts_state["finals_received"] += 1
                        if tts_state["llm_done"] and tts_state["finals_received"] >= tts_state["sentences_sent"]:
                            tts_done.set()
                            return
                    elif mtype == "error":
                        tts_errors.append(msg.get("message", "unknown Fonada TTS stream error"))
                        tts_done.set()
                        return
            except websockets.exceptions.ConnectionClosed:
                tts_done.set()

        async def gnani_tts_consumer():
            """Gnani only. CONFIRMED LIVE (2026-10-30): despite Gnani's own docs
            saying a second synthesis request can reuse the same connection,
            it doesn't work in practice -- a second request on an
            already-used connection comes back with zero audio and a bare
            "Streaming completed" message, even sent only after the first
            request's own "complete" event. A fresh connection per sentence
            does work. So: one short-lived connection per queued sentence,
            processed strictly in order (never overlapped -- can't be,
            without a connection to overlap onto), by this single task."""
            try:
                while True:
                    sentence = await gnani_queue.get()
                    if sentence is None:
                        return
                    if barge_in_event is not None and barge_in_event.is_set():
                        # This sentence was already queued before the
                        # interrupt but synthesis for it hadn't started yet
                        # -- skip opening a connection for it at all, same
                        # "don't finish the line" fix as tts_receiver above.
                        # sentences_finished (not finals_received) is what
                        # bumps here -- it was never delivered, so the
                        # history-truncation logic must not count it as
                        # heard, but completion-detection below still needs
                        # to know this sentence is never coming so it
                        # doesn't hang waiting for it.
                        tts_state["sentences_finished"] += 1
                        if tts_state["llm_done"] and tts_state["sentences_finished"] >= tts_state["sentences_sent"]:
                            tts_done.set()
                        continue
                    sentence_completed = False
                    try:
                        async with websockets.connect(
                            GNANI_TTS_REALTIME_URL, additional_headers={"X-API-Key-ID": K.gnani}
                        ) as sentence_ws:
                            for frame in _tts_stream_sentence_frames("gnani", sentence, tts_voice):
                                await sentence_ws.send(frame)
                            async for raw in sentence_ws:
                                if barge_in_event is not None and barge_in_event.is_set():
                                    break  # same fix, mid-sentence this time -- see tts_receiver above
                                kind, payload = _tts_stream_parse_message("gnani", raw)
                                if kind == "audio":
                                    if tts_state["first_audio_t"] is None:
                                        tts_state["first_audio_t"] = time.perf_counter()
                                    tts_state["audio_bytes"] += len(payload)
                                    note_audio(tts_state["sentences_finished"], len(payload))
                                    await emit_bytes(payload)
                                elif kind == "final":
                                    sentence_completed = True
                                    break
                                elif kind == "error":
                                    tts_errors.append(payload)
                                    break
                    except Exception as exc:
                        tts_errors.append(f"Gnani TTS connection failed: {exc}")
                    if sentence_completed:
                        tts_state["finals_received"] += 1
                    tts_state["sentences_finished"] += 1
                    if tts_state["llm_done"] and tts_state["sentences_finished"] >= tts_state["sentences_sent"]:
                        tts_done.set()
            except asyncio.CancelledError:
                pass

        async def speechify_tts_consumer():
            """Speechify only. CONFIRMED LIVE (2026-11-04): its streaming
            endpoint is a plain POST with a chunked response body of raw MP3
            bytes (Content-Type: audio/mpeg), not a persistent connection you
            pipeline multiple sentences onto -- so the same "one request per
            queued sentence, strictly in order" shape as Gnani above, just
            over HTTP instead of a socket. Each sentence's MP3 is buffered
            here in full and forwarded as ONE binary message -- not streamed
            byte-by-byte to the browser -- because this app's frontend plays
            Speechify sentences as queued <audio> elements
            (playQueuedBlob() in pipeline-stream.js), which need a complete,
            decodable file, not raw PCM chunks the way Sarvam/Gnani send.
            The latency win from using Speechify's /stream endpoint (vs its
            non-streaming /speech one) is still real even though it's
            buffered here -- confirmed live, Speechify's own time-to-first-
            byte was ~115ms, and sentence 1's request starts here while the
            LLM is still generating sentence 2+, same pipelining as every
            other provider. On barge-in mid-download, the partial MP3 is
            discarded entirely, never emitted -- a truncated MP3 isn't a
            valid file the browser could play anyway, and this keeps the
            same "don't finish the line" guarantee the other providers have."""
            try:
                while True:
                    sentence = await speechify_queue.get()
                    if sentence is None:
                        return
                    if barge_in_event is not None and barge_in_event.is_set():
                        tts_state["sentences_finished"] += 1
                        if tts_state["llm_done"] and tts_state["sentences_finished"] >= tts_state["sentences_sent"]:
                            tts_done.set()
                        continue
                    sentence_completed = False
                    try:
                        body = {"input": sentence, "voice_id": tts_voice or SPEECHIFY_VOICE, "model": tts_model or SPEECHIFY_MODEL}
                        headers = {"Authorization": f"Bearer {K.speechify}"}
                        # Reuses speechify_http_client (one per WS session,
                        # created in pipeline_stream()) instead of opening a
                        # fresh httpx.AsyncClient per sentence -- confirmed
                        # live that a fresh client pays a ~60-110ms TCP+TLS
                        # handshake every time; reusing one lets keep-alive
                        # skip that for every sentence after the first.
                        async with speechify_http_client.stream("POST", SPEECHIFY_STREAM_URL, headers=headers, json=body) as resp:
                            if resp.status_code != 200:
                                err_body = await resp.aread()
                                tts_errors.append(f"Speechify TTS failed: {resp.status_code} {err_body[:200]!r}")
                            else:
                                chunks = bytearray()
                                async for chunk in resp.aiter_bytes():
                                    if barge_in_event is not None and barge_in_event.is_set():
                                        break  # same fix as tts_receiver/gnani_tts_consumer above
                                    chunks.extend(chunk)
                                else:
                                    sentence_completed = True
                                if sentence_completed and chunks:
                                    if tts_state["first_audio_t"] is None:
                                        tts_state["first_audio_t"] = time.perf_counter()
                                    tts_state["audio_bytes"] += len(chunks)
                                    await emit_bytes(bytes(chunks))
                    except Exception as exc:
                        tts_errors.append(f"Speechify TTS connection failed: {exc}")
                    if sentence_completed:
                        tts_state["finals_received"] += 1
                    tts_state["sentences_finished"] += 1
                    if tts_state["llm_done"] and tts_state["sentences_finished"] >= tts_state["sentences_sent"]:
                        tts_done.set()
            except asyncio.CancelledError:
                pass

        elevenlabs_queue: "asyncio.Queue[str | None]" = asyncio.Queue()

        async def elevenlabs_tts_consumer():
            """ElevenLabs only. One streamed POST per queued sentence, strictly in order, on the
            session's shared HTTP client (keep-alive, warmed above). Raw 24 kHz PCM comes back, so
            chunks go to the caller as they arrive, like the Sarvam path. previous_text lets
            the model carry the tone from the sentences already spoken this turn."""
            spoken: list[str] = []
            try:
                while True:
                    sentence = await elevenlabs_queue.get()
                    if sentence is None:
                        return
                    if barge_in_event is not None and barge_in_event.is_set():
                        tts_state["sentences_finished"] += 1
                        if tts_state["llm_done"] and tts_state["sentences_finished"] >= tts_state["sentences_sent"]:
                            tts_done.set()
                        continue
                    sentence_completed = False
                    try:
                        body = {"text": sentence, "model_id": ELEVENLABS_TTS_MODEL, "language_code": "hi"}
                        if spoken:
                            body["previous_text"] = " ".join(spoken)[-500:]
                        voice = tts_voice or ELEVENLABS_VOICE_ID
                        async with elevenlabs_http_client.stream(
                            "POST", f"{ELEVENLABS_API}/v1/text-to-speech/{voice}/stream",
                            params={"output_format": f"pcm_{ELEVENLABS_TTS_SAMPLE_RATE}"},
                            headers={"xi-api-key": K.elevenlabs}, json=body,
                        ) as resp:
                            if resp.status_code != 200:
                                err_body = await resp.aread()
                                tts_errors.append(elevenlabs_explain_error(resp.status_code, err_body.decode("utf-8", "ignore")))
                            else:
                                carry = b""
                                async for chunk in resp.aiter_bytes():
                                    if barge_in_event is not None and barge_in_event.is_set():
                                        break  # same "don't finish the line" rule as the other providers
                                    data = carry + chunk
                                    usable = len(data) - (len(data) % 2)  # keep 16-bit samples whole
                                    carry = data[usable:]
                                    pcm = strip_opening_silence(data[:usable], ELEVENLABS_TTS_SAMPLE_RATE)
                                    if not pcm:
                                        continue
                                    if tts_state["first_audio_t"] is None:
                                        tts_state["first_audio_t"] = time.perf_counter()
                                    tts_state["audio_bytes"] += len(pcm)
                                    note_audio(tts_state["sentences_finished"], len(pcm))
                                    await emit_bytes(pcm)
                                else:
                                    sentence_completed = True
                    except Exception as exc:
                        tts_errors.append(f"ElevenLabs TTS connection failed: {exc}")
                    if sentence_completed:
                        tts_state["finals_received"] += 1
                        spoken.append(sentence)
                    tts_state["sentences_finished"] += 1
                    if tts_state["llm_done"] and tts_state["sentences_finished"] >= tts_state["sentences_sent"]:
                        tts_done.set()
            except asyncio.CancelledError:
                pass

        async def send_sentence_to_tts(sentence: str) -> None:
            if turn_progress is not None:
                turn_progress.setdefault("sent_sentences", []).append(sentence)  # the LLM's own text, for history
            sentence = speech.prepare(sentence, sentence_index=tts_state["sentences_sent"])
            tts_state["spoken_chars"] += len(sentence)
            if tts_provider == "gnani":
                await gnani_queue.put(sentence)
            elif tts_provider == "speechify":
                await speechify_queue.put(sentence)
            elif tts_provider == "elevenlabs":
                await elevenlabs_queue.put(sentence)
            elif tts_provider == "fonada":
                await tts_ws.send(json.dumps({
                    "model": FONADA_MODEL,
                    "text": sentence,
                    "language": "hi",
                    "share_id": tts_voice or FONADA_SHARE_ID,
                }))
            else:
                for frame in _tts_stream_sentence_frames(tts_provider, sentence, tts_voice):
                    await tts_ws.send(frame)

        async def open_tts_socket():
            """Sarvam and Fonada, every turn. Runs alongside the LLM instead
            of before it: this used to be awaited first, adding ~150-780ms of
            connect time in front of every LLM call -- time the reports
            wrongly showed as LLM latency."""
            nonlocal tts_ws, receiver_task
            if tts_provider == "fonada":
                tts_ws = await websockets.connect(f"{FONADA_WS_URL}?api_key={K.fonada}")
                # Fonada accepts the socket even for a bad key and reports the
                # problem in this first frame, then closes. It must be read,
                # not assumed to be "ready": the next send would otherwise
                # raise and end the whole call with no message to the user.
                first_frame = json.loads(await tts_ws.recv())
                if first_frame.get("type") != "ready":
                    raise RuntimeError(first_frame.get("message") or "Fonada refused the connection")
                receiver_task = asyncio.create_task(fonada_tts_receiver())
                return
            tts_uri, tts_ws_headers = _tts_stream_connect_info(tts_provider)
            tts_ws = await websockets.connect(tts_uri, additional_headers=tts_ws_headers)
            # Sarvam needs an upfront config frame before any text.
            await tts_ws.send(json.dumps({
                "type": "config",
                "data": {
                    "speaker": tts_voice or SARVAM_CONFIG.tts_speaker,
                    "language_code": SARVAM_CONFIG.tts_language,
                    "output_audio_codec": "linear16",
                    "speech_sample_rate": SARVAM_TTS_SAMPLE_RATE,
                },
            }))
            receiver_task = asyncio.create_task(tts_receiver())

        async def tts_ready() -> bool:
            """Waits for open_tts_socket() if it's still running. False means
            the socket never opened, so this turn drops to the non-streaming
            path. Only the OPEN is covered here on purpose: a socket dying
            mid-turn must not fall back, or the whole reply plays twice."""
            nonlocal use_tts_stream
            if use_tts_stream and tts_connect_task is not None:
                try:
                    await tts_connect_task
                except Exception as exc:
                    logger.exception("pipeline-stream: could not open streaming TTS, falling back to non-streaming")
                    tts_errors.append(str(exc))
                    use_tts_stream = False
            return use_tts_stream

        async def send_sentence_safely(sentence: str) -> None:
            """A socket closing mid-turn ends this turn with a visible TTS
            error. Left uncaught it escapes run_llm_and_tts() and ends the
            whole call, logged misleadingly as an STT disconnect."""
            if tts_errors:
                return  # the socket already failed this turn -- nothing more to send
            if not _has_speakable_text(sentence):
                return  # never counted as sent, so the turn doesn't wait for audio that won't come
            try:
                await send_sentence_to_tts(sentence)
                tts_state["sentences_sent"] += 1
            except websockets.exceptions.ConnectionClosed as exc:
                logger.warning("pipeline-stream: TTS socket closed mid-turn: %s", exc)
                tts_errors.append(f"{tts_provider} connection closed")
                tts_done.set()

        async def close_tts_socket():
            if tts_connect_task is not None and not tts_connect_task.done():
                tts_connect_task.cancel()
                try:
                    await tts_connect_task
                except asyncio.CancelledError:
                    pass
            if tts_ws:
                await tts_ws.close()

        if use_tts_stream:
            if tts_provider == "gnani":
                receiver_task = asyncio.create_task(gnani_tts_consumer())
            elif tts_provider == "speechify":
                receiver_task = asyncio.create_task(speechify_tts_consumer())
            elif tts_provider == "elevenlabs":
                receiver_task = asyncio.create_task(elevenlabs_tts_consumer())
            else:
                tts_connect_task = asyncio.create_task(open_tts_socket())

        buffer = ""
        full_reply = ""
        last_usage: dict | None = None
        try:
            stream = _llm_chat_stream(llm_provider, llm_messages)
            async for delta, usage in stream:
                if barge_in_event is not None and barge_in_event.is_set():
                    # The browser already cut audible playback locally, the
                    # instant it saw a loud mic (see pipeline-stream.js) --
                    # this just stops wasting further LLM/TTS calls on a
                    # reply nobody's listening to anymore. Whatever sentences
                    # were already handed to TTS before this point keep
                    # going; they're what the history-truncation logic below
                    # counts as "the user may have heard this much."
                    break
                if delta:
                    full_reply += delta
                    buffer += delta
                    await emit_json({"type": "transcript_partial", "role": "bot", "text": delta})
                    sentences, buffer = _split_sentences(buffer)
                    for sentence in sentences:
                        if await tts_ready():
                            await send_sentence_safely(sentence)
                if usage:
                    last_usage = usage
        except (SarvamAPIError, GeminiAPIError, OpenAICompatAPIError) as exc:
            await emit_json({"type": "error", "message": f"LLM ({llm_used['provider']}) failed: {exc}"})
            await close_tts_socket()
            return

        # Snapshot here only decides whether to flush the trailing partial
        # sentence below -- it is NOT the value used for the history-
        # truncation decision further down. A barge-in realistically lands
        # while TTS is still PLAYING, which for a multi-sentence reply is
        # usually well after the LLM has already finished generating all
        # its text (LLM streaming is fast; audio playback is what takes
        # time) -- so that decision needs its own fresh check taken after
        # the TTS-wait below, not this early one.
        interrupted_before_tts = barge_in_event is not None and barge_in_event.is_set()
        remaining = buffer.strip()
        if _has_speakable_text(remaining) and not interrupted_before_tts and await tts_ready():
            # Not flushed when interrupted -- it's an incomplete sentence
            # fragment the LLM never finished, not something worth
            # synthesizing and playing after the user already started
            # talking over the bot.
            await send_sentence_safely(remaining)
        tts_state["llm_done"] = True
        t_llm_done = time.perf_counter()

        if llm_used["provider"] == "gemini":
            input_tokens = int((last_usage or {}).get("promptTokenCount", 0))
            output_tokens = int((last_usage or {}).get("candidatesTokenCount", 0))
        else:
            input_tokens = int((last_usage or {}).get("prompt_tokens", 0))
            output_tokens = int((last_usage or {}).get("completion_tokens", 0))
        cached_tokens = int(((last_usage or {}).get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
        input_cost, output_cost, llm_total_cost = costs.llm_cost_inr(llm_used["provider"], input_tokens, output_tokens, cached_tokens)
        llm_metrics = costs.StageMetrics(
            stage="llm",
            latency_ms=(t_llm_done - t_llm_start) * 1000,
            cost_inr=llm_total_cost,
            extra={
                "provider": llm_used["provider"],
                "input_tokens": input_tokens,
                "input_cost_inr": round(input_cost, 5),
                "output_tokens": output_tokens,
                "output_cost_inr": round(output_cost, 5),
            },
        )

        if use_tts_stream:
            if tts_state["sentences_sent"] == 0:
                await close_tts_socket()  # tts_ws is None for gnani -- no persistent connection, each sentence opens/closes its own
                if receiver_task:
                    receiver_task.cancel()
                if tts_errors:
                    await emit_json({"type": "error", "message": f"TTS failed: {tts_errors[0]}"})
                    return
                tts_audio_seconds, tts_latency_ms, full_synthesis_latency_ms = 0.0, 0.0, 0.0
            else:
                if tts_state["sentences_finished"] >= tts_state["sentences_sent"]:
                    tts_done.set()  # last final (or barge-in skip) may have arrived before llm_done flipped -- recheck now
                try:
                    await asyncio.wait_for(tts_done.wait(), timeout=15.0)
                except asyncio.TimeoutError:
                    logger.warning("pipeline-stream: timed out waiting for streaming TTS to finish")
                await close_tts_socket()
                if receiver_task:
                    receiver_task.cancel()
                if tts_errors:
                    await emit_json({"type": "error", "message": f"TTS failed: {tts_errors[0]}"})
                    return
                if tts_provider == "speechify":
                    # MP3, not raw PCM -- bytes/sample_rate doesn't apply (see
                    # SPEECHIFY_ASSUMED_BITRATE_BYTES_PER_SEC above).
                    tts_audio_seconds = tts_state["audio_bytes"] / SPEECHIFY_ASSUMED_BITRATE_BYTES_PER_SEC
                else:
                    if tts_provider == "gnani":
                        stream_sample_rate = GNANI_TTS_SAMPLE_RATE
                    elif tts_provider == "fonada":
                        stream_sample_rate = FONADA_TTS_SAMPLE_RATE
                    elif tts_provider == "elevenlabs":
                        stream_sample_rate = ELEVENLABS_TTS_SAMPLE_RATE
                    else:
                        stream_sample_rate = SARVAM_TTS_SAMPLE_RATE
                    tts_audio_seconds = tts_state["audio_bytes"] / (stream_sample_rate * 2)
                # Playback starts at the FIRST chunk, not when synthesis fully
                # finishes -- that's the number that matters for this stage's
                # own "latency" (how long after the LLM finished did sound
                # start). full_synthesis_latency_ms (all chunks done) is kept
                # as a separate diagnostic field, not the headline number.
                tts_latency_ms = (
                    (tts_state["first_audio_t"] - t_llm_done) * 1000 if tts_state["first_audio_t"] else 0.0
                )
                full_synthesis_latency_ms = (time.perf_counter() - t_llm_done) * 1000
            # Billed on what was actually sent to TTS: spelled-out numbers are
            # longer than digits. Unchanged from len(full_reply) when neither
            # rewrite is on.
            tts_chars = tts_state["spoken_chars"] if speech.active else len(full_reply)
            tts_metrics = costs.StageMetrics(
                stage="tts",
                latency_ms=tts_latency_ms,
                cost_inr=costs.tts_cost_inr(tts_provider, tts_chars),
                extra={
                    "provider": tts_provider,
                    "input_chars": tts_chars,
                    "output_audio_seconds": round(tts_audio_seconds, 2),
                    "streamed": True,
                    "full_synthesis_latency_ms": round(full_synthesis_latency_ms, 1),
                    "cost_after_cutover_inr": round(costs.tts_cost_after_cutover_inr(tts_provider, tts_chars), 5),
                    "cutover_date": costs.tts_cutover_date_str(tts_provider),
                },
            )
            # Total = time until the user actually hears something (first
            # audio chunk), not until the whole reply finishes synthesizing --
            # the bot is already talking well before that point.
            real_turn_latency_ms = (
                (tts_state["first_audio_t"] - effective_turn_start) * 1000
                if tts_state["first_audio_t"]
                else (time.perf_counter() - effective_turn_start) * 1000
            )
        else:
            if tts_provider in ("fonada", "speechify", "elevenlabs"):
                # These have no non-streaming path in a live call, and _synthesize()
                # would silently send the text to Sarvam at the wrong price.
                reason = tts_errors[0] if tts_errors else "could not connect"
                await emit_json({"type": "error", "message": f"TTS failed ({tts_provider}): {reason}"})
                return
            try:
                spoken_reply = speech.prepare(full_reply)
                tts_result, tts_metrics = _synthesize(tts_provider, spoken_reply, tts_voice)
            except HTTPException as exc:
                await emit_json({"type": "error", "message": f"TTS failed: {exc.detail}"})
                return
            await emit_bytes(tts_result.audio_wav)
            # Non-streaming TTS: the whole WAV must finish before any of it
            # can play, so "first audio" and "fully synthesized" are the same
            # moment here -- no first-chunk distinction to make. Also means
            # there's no opportunity to check barge_in_event mid-synthesis
            # the way the streaming-TTS branch does -- a barge-in here still
            # stops the LLM from feeding it MORE text (the loop above
            # already broke), but whatever had already finished generating
            # gets synthesized and sent as one shot, same as an uninterrupted
            # turn. Truncation below only applies to the streaming-TTS path.
            real_turn_latency_ms = (time.perf_counter() - effective_turn_start) * 1000

        # Fresh check, not interrupted_before_tts from above -- a real
        # barge-in almost always lands DURING the TTS-wait that just
        # finished, not before it (LLM token generation is fast; audio
        # playback is what takes long enough for a user to talk over), so
        # the truncation decision needs the LATEST state, not the one
        # snapshotted right after the LLM loop.
        interrupted = barge_in_event is not None and barge_in_event.is_set()

        # What actually reached (or is about to reach) the browser, for
        # conversation history -- not necessarily everything the LLM
        # generated. Only the streaming-TTS path tracks this precisely
        # (turn_progress["sent_sentences"] vs. tts_state["finals_received"]);
        # an interrupted non-streaming-TTS turn still commits its full reply,
        # per the comment above. Non-speculative: commit right away, same as
        # before. Speculative: defer both halves together via gate.defer()
        # so a correct guess still ends up with the normal pair in history,
        # and a wrong one (never released) commits nothing at all.
        # "Heard" comes from the browser's own playback report when it has sent
        # one (see _heard_prefix); otherwise from what was fully delivered.
        full_text = full_reply.strip()
        if interrupted and turn_progress is not None and (use_tts_stream or turn_progress.get("heard_report")):
            committed_reply = _interrupted_reply(full_text, _heard_prefix(full_text, turn_progress))
        else:
            committed_reply = full_text

        def save_to_history(user_text: str | None = None) -> None:
            if user_text is not None:
                conversation.add_user(user_text)
            conversation.add_assistant(committed_reply)
            if turn_progress is not None:
                # Kept so a playback report that arrives LATER (the usual
                # case: the server finishes long before playback does) can
                # still rewrite this entry -- see _revise_committed_history.
                turn_progress["assistant_turn"] = conversation.history[-1]
                turn_progress["full_reply"] = full_text
            logger.info("pipeline-stream: history <- assistant (%s): %r",
                        "interrupted" if committed_reply != full_text else "full", committed_reply[:120])

        if gate is None:
            save_to_history()
        else:
            gate.defer(lambda rt=transcript: save_to_history(rt))

        turn = costs.TurnMetrics(stt=stt_metrics, llm=llm_metrics, tts=tts_metrics)
        turn_dict = turn.to_dict()
        turn_dict["total_latency_ms"] = round(real_turn_latency_ms, 1)  # stage latencies overlap when pipelined -- naive sum would overcount
        if interrupted:
            turn_dict["interrupted"] = True
        await emit_json({"type": "turn_metrics", "data": turn_dict})
        logger.info(
            "pipeline-stream turn done (pipelined=%s): stt=%.0fms llm=%.0fms tts=%.0fms real_total=%.0fms total_cost=₹%.5f",
            use_tts_stream, stt_metrics.latency_ms, llm_metrics.latency_ms, tts_metrics.latency_ms,
            real_turn_latency_ms, turn_dict["total_cost_inr"],
        )

    async def run_turn(transcript: str, stt_metrics: "costs.StageMetrics", speech_end_t: float | None) -> None:
        """Thin wrapper around a non-speculative run_llm_and_tts() call that
        gives it a fresh barge_in_event/turn_progress and registers them in
        current_turn -- so a {"type": "client_barge_in"} arriving anytime
        while this turn is the one playing gets routed to it, superseding
        whatever the previous turn (or an abandoned speculative guess) had
        left there."""
        barge_in_event = asyncio.Event()
        turn_progress: dict = {"sent_sentences": []}
        current_turn["barge_in_event"] = barge_in_event
        current_turn["progress"] = turn_progress
        await run_llm_and_tts(transcript, stt_metrics, speech_end_t, barge_in_event=barge_in_event, turn_progress=turn_progress)

    def last_bot_reply() -> str:
        return next((t.content for t in reversed(conversation.history) if t.role == "assistant"), "")

    async def stt_to_turns():
        # held: a turn waiting for the rest of a phone number (see _unfinished_number)
        held: dict | None = None
        while True:
            try:
                if held is not None:
                    raw = await asyncio.wait_for(stt_ws.recv(), timeout=max(0.0, held["deadline"] - time.perf_counter()))
                else:
                    raw = await stt_ws.recv()
            except asyncio.TimeoutError:
                # They didn't carry on: answer what they said.
                h, held = held, None
                await websocket.send_json({"type": "transcript", "role": "user", "text": h["text"]})
                await run_turn(h["text"], h["metrics"], h["speech_end_t"])
                continue
            except websockets.exceptions.ConnectionClosedOK:
                return
            data = json.loads(raw)

            if stt_provider == "elevenlabs":
                # No speech-start / speech-end events here: the first partial transcript of an
                # utterance stands in for speech_start, and the last time the partial changed stands
                # in for the end of speech (the vad commit follows ~0.3 s of silence later).
                mtype = data.get("message_type")
                if mtype == "partial_transcript":
                    text = (data.get("text") or "").strip()
                    if text and (audio_state["speech_active"] or _elevenlabs_is_speech(text)):
                        if not audio_state["speech_active"]:
                            audio_state["speech_active"] = True
                            audio_state["bytes_since_speech_start"] = 0
                            logger.info("pipeline-stream: elevenlabs speech start on partial %r", text)
                            await websocket.send_json({"type": "speech_start"})  # frontend treats this as a barge-in signal
                        if text != turn_state["latest_partial"]:
                            turn_state["latest_partial"] = text
                            turn_state["speech_end_t"] = time.perf_counter()
                elif mtype in ("committed_transcript", "committed_transcript_with_timestamps"):
                    transcript = (data.get("text") or "").strip()
                    audio_state["speech_active"] = False
                    turn_state["latest_partial"] = ""
                    if not transcript:
                        continue
                    if _elevenlabs_core(transcript) in _ELEVENLABS_HUM_ONLY:
                        logger.info("pipeline-stream: ignoring a hum-only transcript from ElevenLabs: %r", transcript)
                        continue
                    now = time.perf_counter()
                    speech_end_t = turn_state["speech_end_t"] or now
                    turn_state["speech_end_t"] = speech_end_t
                    audio_seconds = audio_state["bytes_unbilled"] / (16000 * 2)
                    audio_state["bytes_unbilled"] = 0
                    stt_metrics = costs.StageMetrics(
                        stage="stt",
                        latency_ms=(now - speech_end_t) * 1000,
                        cost_inr=costs.stt_cost_inr("elevenlabs", audio_seconds),
                        extra={
                            "provider": "elevenlabs",
                            "input_audio_seconds": round(audio_seconds, 2),
                            "output_transcript_chars": len(transcript),
                        },
                    )
                    await websocket.send_json({"type": "transcript", "role": "user", "text": transcript})
                    await run_turn(transcript, stt_metrics, speech_end_t)
                elif mtype in _ELEVENLABS_STT_ERRORS:
                    await websocket.send_json({"type": "error", "message": f"ElevenLabs realtime STT error: {data}"})
                continue

            if stt_provider == "deepgram":
                # Deepgram's message shape is "type"-keyed, not "event"-keyed
                # like Sarvam's -- SpeechStarted/UtteranceEnd map onto the
                # same speech_start/speech_end roles Sarvam's vad.* events
                # play below, and a Results message with speech_final=true
                # is the equivalent of Sarvam's transcript.final.
                mtype = data.get("type")
                if mtype == "SpeechStarted":
                    audio_state["speech_active"] = True
                    audio_state["bytes_since_speech_start"] = 0
                    await websocket.send_json({"type": "speech_start"})
                elif mtype == "UtteranceEnd":
                    audio_state["speech_active"] = False
                    turn_state["speech_end_t"] = time.perf_counter()
                elif mtype == "Results":
                    if not data.get("speech_final"):
                        continue  # interim result, not yet finalized
                    alt = ((data.get("channel") or {}).get("alternatives") or [{}])[0]
                    transcript = (alt.get("transcript") or "").strip()
                    if not transcript:
                        continue
                    stt_latency_ms = (
                        (time.perf_counter() - turn_state["speech_end_t"]) * 1000
                        if turn_state["speech_end_t"] is not None
                        else 0.0
                    )
                    audio_seconds = audio_state["bytes_since_speech_start"] / (16000 * 2)
                    stt_metrics = costs.StageMetrics(
                        stage="stt",
                        latency_ms=stt_latency_ms,
                        cost_inr=costs.stt_cost_inr("deepgram", audio_seconds),
                        extra={
                            "provider": "deepgram",
                            "input_audio_seconds": round(audio_seconds, 2),
                            "output_transcript_chars": len(transcript),
                        },
                    )
                    await websocket.send_json({"type": "transcript", "role": "user", "text": transcript})
                    await run_turn(transcript, stt_metrics, turn_state["speech_end_t"])
                elif mtype == "Error":
                    await websocket.send_json({"type": "error", "message": f"Deepgram realtime STT error: {data}"})
                continue

            if stt_provider == "gnani":
                # Gnani's documented turn-taking events: speech_start is the
                # VAD-start signal, "processing" is supposed to fire the
                # instant end-of-speech is detected (same role as Sarvam's
                # vad.speech_end), and "transcript" with is_final=true is the
                # actual result. CONFIRMED LIVE (2026-10-30, real key): a real
                # utterance went speech_start -> transcript directly --
                # "processing" never arrived. Good news: the transcript
                # payload carries its own "latency" field (also confirmed
                # live, e.g. 253ms), which is a more reliable number anyway
                # since it comes straight from Gnani rather than from timing
                # an event that may not show up -- used as the primary source
                # below, with the processing-event timestamp as a fallback.
                mtype = data.get("type")
                if mtype == "speech_start":
                    audio_state["speech_active"] = True
                    audio_state["bytes_since_speech_start"] = 0
                    await websocket.send_json({"type": "speech_start"})
                elif mtype == "processing":
                    audio_state["speech_active"] = False
                    turn_state["speech_end_t"] = time.perf_counter()
                elif mtype == "transcript":
                    if not data.get("is_final"):
                        continue
                    transcript = (data.get("text") or "").strip()
                    if not transcript:
                        continue
                    reported_latency_ms = data.get("latency")
                    now = time.perf_counter()
                    if reported_latency_ms is not None:
                        stt_latency_ms = float(reported_latency_ms)
                        # Always recompute fresh for THIS turn -- "processing" may not
                        # fire every turn either (confirmed unreliable), and the old
                        # "only if None" guard here meant speech_end_t froze at
                        # whichever turn first set it and silently went stale for
                        # every turn after, inflating total_latency_ms by the real
                        # wall-clock gap since that first turn (confirmed live: a real
                        # 6-turn call reported 1.5s/14.3s/30.4s/44.3s/58s/69.1s -- a
                        # monotonically growing number, not real per-turn variance).
                        turn_state["speech_end_t"] = now - stt_latency_ms / 1000
                    elif turn_state["speech_end_t"] is not None:
                        stt_latency_ms = (now - turn_state["speech_end_t"]) * 1000
                    else:
                        stt_latency_ms = 0.0
                    audio_state["speech_active"] = False  # stop counting bytes now even if "processing" never fired -- otherwise trailing silence keeps inflating this turn's audio_seconds
                    audio_seconds = audio_state["bytes_since_speech_start"] / (16000 * 2)
                    stt_metrics = costs.StageMetrics(
                        stage="stt",
                        latency_ms=stt_latency_ms,
                        cost_inr=costs.stt_cost_inr("gnani", audio_seconds),
                        extra={
                            "provider": "gnani",
                            "input_audio_seconds": round(audio_seconds, 2),
                            "output_transcript_chars": len(transcript),
                        },
                    )
                    await websocket.send_json({"type": "transcript", "role": "user", "text": transcript})
                    await run_turn(transcript, stt_metrics, turn_state["speech_end_t"])
                elif mtype == "error":
                    await websocket.send_json({"type": "error", "message": f"Gnani realtime STT error: {data}"})
                continue

            event = data.get("event")

            if event == "vad.speech_start":
                audio_state["speech_active"] = True
                audio_state["bytes_since_speech_start"] = 0
                turn_state["latest_partial"] = ""
                if held is not None:
                    held["deadline"] = time.perf_counter() + NUMBER_HOLD_CONTINUE_S  # they're carrying on: wait for this piece
                await websocket.send_json({"type": "speech_start"})  # frontend treats this as a barge-in signal

            elif event == "transcript.partial":
                # CONFIRMED LIVE (2026-11-03, real key, a real recorded
                # utterance replayed through this exact endpoint): Sarvam
                # does send these under stream_type=fast, but they're noisy
                # -- text can shrink, reset to "", or overshoot past what
                # transcript.final eventually says. Never shown to the user;
                # only used below as a speculative-execution trigger. Only
                # kept when non-empty, since a reset-to-"" update is a step
                # backwards, not a correction worth keeping.
                text = (data.get("text") or "").strip()
                if text:
                    turn_state["latest_partial"] = text

            elif event == "vad.speech_end":
                audio_state["speech_active"] = False
                turn_state["speech_end_t"] = time.perf_counter()
                if (speculative_llm and turn_state["latest_partial"] and speculation["task"] is None and held is None
                        and not _unfinished_number(turn_state["latest_partial"], last_bot_reply())):
                    # Speculative execution: start generating a reply from
                    # the latest partial transcript right now, instead of
                    # waiting ~250ms (measured live) for transcript.final.
                    # Nothing this produces can reach the browser or the
                    # shared conversation history unless/until the
                    # transcript.final handler below confirms the guess was
                    # right -- see _SpeculationGate. latency_ms here is a
                    # real measurement (time since speech_end_t, taken a few
                    # lines below it), not a placeholder: for a turn that
                    # ends up confirmed, it genuinely is ~0 -- that's the
                    # whole point of starting early.
                    partial_text = turn_state["latest_partial"]
                    audio_seconds = audio_state["bytes_unbilled"] / (16000 * 2)
                    spec_stt_metrics = costs.StageMetrics(
                        stage="stt",
                        latency_ms=(time.perf_counter() - turn_state["speech_end_t"]) * 1000,
                        cost_inr=costs.stt_cost_inr("sarvam", audio_seconds),
                        extra={
                            "provider": "sarvam",
                            "input_audio_seconds": round(audio_seconds, 2),
                            "output_transcript_chars": len(partial_text),
                            "speculative": True,
                        },
                    )
                    gate = _SpeculationGate()
                    # Registered in current_turn immediately, not only once
                    # confirmed -- harmless while the gate is still shut (a
                    # barge_in_event set now just means this guess stops
                    # generating sooner, saving a wasted call), and means the
                    # SAME event is still correctly in place for barge-in
                    # once/if release() makes this turn's audio audible.
                    spec_barge_in_event = asyncio.Event()
                    spec_turn_progress: dict = {"sent_sentences": []}
                    current_turn["barge_in_event"] = spec_barge_in_event
                    current_turn["progress"] = spec_turn_progress
                    task = asyncio.create_task(
                        run_llm_and_tts(
                            partial_text, spec_stt_metrics, turn_state["speech_end_t"], gate=gate,
                            barge_in_event=spec_barge_in_event, turn_progress=spec_turn_progress,
                        )
                    )
                    background_tasks.add(task)
                    task.add_done_callback(background_tasks.discard)
                    speculation["task"], speculation["gate"], speculation["text"] = task, gate, partial_text

            elif event == "transcript.final":
                transcript = (data.get("text") or "").strip()
                stt_latency_ms = (
                    (time.perf_counter() - turn_state["speech_end_t"]) * 1000
                    if turn_state["speech_end_t"] is not None
                    else 0.0
                )
                audio_seconds = audio_state["bytes_unbilled"] / (16000 * 2)  # 16kHz, 16-bit mono
                stt_metrics = costs.StageMetrics(
                    stage="stt",
                    latency_ms=stt_latency_ms,
                    cost_inr=costs.stt_cost_inr("sarvam", audio_seconds),
                    extra={
                        "provider": "sarvam",
                        "input_audio_seconds": round(audio_seconds, 2),
                        "output_transcript_chars": len(transcript),
                    },
                )
                spec_task, spec_gate, spec_text = speculation["task"], speculation["gate"], speculation["text"]
                speculation["task"] = speculation["gate"] = speculation["text"] = None
                if not transcript:
                    continue  # no speech detected worth transcribing -- skip LLM/TTS, same as REST pipeline
                audio_state["bytes_unbilled"] = 0
                holds = 0
                if held is not None:
                    holds = held["holds"]
                    transcript = f"{held['text']} {transcript}"
                    stt_metrics = _merge_stt_metrics(held["metrics"], stt_metrics, transcript)
                    held = None
                if holds < NUMBER_MAX_HOLDS and _unfinished_number(transcript, last_bot_reply()):
                    held = {"text": transcript, "metrics": stt_metrics, "speech_end_t": turn_state["speech_end_t"],
                            "deadline": time.perf_counter() + NUMBER_HOLD_S, "holds": holds + 1}
                    logger.info("pipeline-stream: caller is dictating a number (%d digits so far) -- waiting %.1fs for the rest: %r",
                                _trailing_digit_count(transcript), NUMBER_HOLD_S, transcript)
                    continue
                await websocket.send_json({"type": "transcript", "role": "user", "text": transcript})
                if spec_task is not None and _normalize_transcript(spec_text) == _normalize_transcript(transcript):
                    # Speculation paid off -- release its buffered audio/
                    # metrics now. Whatever head start it had over waiting
                    # for this transcript.final is the real latency win.
                    # Await it like a normal turn so stt_to_turns() doesn't
                    # race ahead into the next utterance while this one is
                    # still finishing.
                    await spec_gate.release(websocket)
                    await spec_task
                else:
                    # No speculation was running, or it guessed wrong. A
                    # wrong guess is simply abandoned, not cancelled -- it
                    # finishes in the background with its gate never
                    # released, so nothing it produced ever reaches the
                    # browser or conversation history (see
                    # _SpeculationGate). The real turn runs fresh here,
                    # same as the non-speculative path, at the same latency
                    # a non-speculative turn would have had -- a mispredict
                    # costs one wasted LLM+TTS call, never a worse user
                    # experience than speculation being off.
                    await run_turn(transcript, stt_metrics, turn_state["speech_end_t"])

            elif event == "error":
                await websocket.send_json({"type": "error", "message": f"Sarvam realtime STT error: {data}"})

    try:
        await asyncio.gather(browser_to_stt(), stt_to_turns())
    except WebSocketDisconnect:
        logger.info("pipeline-stream: browser disconnected")
    except websockets.exceptions.ConnectionClosed:
        logger.info("pipeline-stream: Sarvam STT connection closed")
    except Exception as exc:
        logger.exception("pipeline-stream error")
        try:
            await websocket.send_json({"type": "error", "message": str(exc)})
        except Exception:
            pass
    finally:
        for task in list(injected_turns):
            task.cancel()
        try:
            await stt_ws.close()
        except Exception:
            pass
        if speechify_http_client is not None:
            try:
                await speechify_http_client.aclose()
            except Exception:
                pass
        if elevenlabs_http_client is not None:
            try:
                await elevenlabs_http_client.aclose()
            except Exception:
                pass
        try:
            await websocket.close()
        except Exception:
            pass


class ReportTurn(BaseModel):
    turn_number: int
    mode: str  # "pipeline" | "live"
    transcript: str = ""
    reply_text: str = ""
    metrics: dict  # a costs.TurnMetrics.to_dict() shape


class ExportReportRequest(BaseModel):
    turns: list[ReportTurn]


def _stage_row(turn_number: int, mode: str, transcript: str, reply: str, stage_name: str, stage: dict | None) -> list | None:
    if stage is None:
        return None
    input_parts = []
    output_parts = []
    if "input_audio_seconds" in stage:
        input_parts.append(f"{stage['input_audio_seconds']}s audio")
    if "input_chars" in stage:
        input_parts.append(f"{stage['input_chars']} chars")
    if "input_tokens" in stage:
        input_parts.append(f"{stage['input_tokens']} tok")
    if "input_text_tokens" in stage:
        input_parts.append(f"{stage['input_text_tokens']} text tok")
    if "input_audio_tokens" in stage:
        input_parts.append(f"{stage['input_audio_tokens']} audio tok")
    if "output_transcript_chars" in stage:
        output_parts.append(f"{stage['output_transcript_chars']} chars")
    if "output_audio_seconds" in stage:
        output_parts.append(f"{stage['output_audio_seconds']}s audio")
    if "output_tokens" in stage:
        output_parts.append(f"{stage['output_tokens']} tok")
    if "output_audio_tokens" in stage:
        output_parts.append(f"{stage['output_audio_tokens']} audio tok")
    if "thoughts_tokens" in stage:
        output_parts.append(f"{stage['thoughts_tokens']} thinking tok")
    later_cost = stage.get("cost_after_cutover_inr")
    later_cost_cell = later_cost if later_cost is not None and abs(later_cost - stage["cost_inr"]) > 1e-6 else ""
    return [
        turn_number, mode, transcript, reply, stage_name, stage.get("provider", "sarvam"),
        "; ".join(input_parts), "; ".join(output_parts), stage["cost_inr"], later_cost_cell, stage["latency_ms"],
    ]


@app.websocket("/ws/phone-call")
async def phone_call(websocket: WebSocket):
    """Phone mode: rings a phone through Asterisk and runs the realtime pipeline on the
    call. See phone_bridge.py."""
    await phone_bridge.handle_ui_socket(websocket)


_keepwarm_task: "asyncio.Task | None" = None


@app.on_event("startup")
async def _phone_incoming_startup():
    global _keepwarm_task
    phone_bridge.notes_writer = _notes_for_incoming
    await phone_bridge.start_incoming()
    if K.elevenlabs and ELEVENLABS_KEEPWARM_S > 0:
        _keepwarm_task = asyncio.create_task(_elevenlabs_keepwarm_loop())  # an incoming call must not hit a cold voice


@app.on_event("shutdown")
async def _phone_incoming_shutdown():
    if _keepwarm_task is not None:
        _keepwarm_task.cancel()
    await phone_bridge.stop_incoming()


def _notes_for_incoming(turns: list[dict], llm_provider: str | None) -> dict:
    """Callback-booking notes for a call that nobody watched on the page."""
    provider = "gemini" if _client("gemini") is not None else (llm_provider or "sarvam")
    return call_behaviour.extract_notes(lambda m: _llm_chat(provider, m), turns)


@app.get("/api/phone/incoming", tags=["Phone"], summary="Is the incoming-call listener up, calls in progress, and the saved agent")
def phone_incoming_status():
    return {**phone_bridge.incoming_status(), "profile": {k: v for k, v in phone_bridge.load_profile().items() if k != "system_prompt"}}


@app.post("/api/phone/incoming-profile", tags=["Phone"], summary="Set the agent that answers incoming calls")
async def phone_incoming_profile(options: dict):
    """The page's "Use these settings for incoming calls": what the bot does when someone calls it."""
    return phone_bridge.save_profile(options)


@app.get("/api/phone/status", tags=["Phone"], summary="Is the phone endpoint registered with Asterisk")
async def phone_status(endpoint: str = "iphone"):
    return await phone_bridge.status(endpoint)


@app.get("/api/phone/recording/{call_id}", tags=["Phone"], summary="Recording of a phone call placed from the page")
def phone_recording(call_id: str):
    path = phone_bridge.RECORDINGS.get(call_id)
    if not path or not os.path.exists(path):
        raise HTTPException(status_code=404, detail="No recording for that call")
    return FileResponse(path, media_type="audio/wav", filename="voicebot_phone_call.wav")


class CallNotesRequest(BaseModel):
    turns: list[dict]
    llm_provider: str | None = None
    started_at: str | None = None  # ISO time the call started (page clock)
    mode: str | None = None
    api_keys: dict | None = None


@app.post("/api/call-notes", tags=["Notes and reports"], summary="Outcome and callback notes written from a call's turns")
def call_notes(req: CallNotesRequest):
    """After a call with callback booking on: the transcript -> outcome, agreed callback time and
    remarks, appended to call_notes/notes.jsonl and returned to the page. Uses Gemini when it is
    configured (good at strict JSON), otherwise the call's own LLM."""
    use_keys(req.api_keys)
    provider = "gemini" if _client("gemini") is not None else (req.llm_provider or "sarvam")
    if _llm_provider_error(provider):
        raise HTTPException(status_code=400, detail=_llm_provider_error(provider))
    started = None
    if req.started_at:
        try:
            started = call_behaviour.dt.datetime.fromisoformat(req.started_at.replace("Z", "+00:00")).astimezone(call_behaviour.IST)
        except ValueError:
            started = None
    try:
        notes = call_behaviour.extract_notes(lambda m: _llm_chat(provider, m), req.turns, started)
    except Exception as exc:  # the call itself is over; a failed note must not look like a crash
        raise HTTPException(status_code=502, detail=f"Could not write the call notes: {exc}")
    return call_behaviour.save_notes(notes, {"mode": req.mode, "turns": len(req.turns), "notes_llm": provider,
                                             "transcript": call_behaviour.transcript_text(req.turns)})


@app.post("/api/export-report", tags=["Notes and reports"], summary="Excel report of a call")
def export_report(req: ExportReportRequest):
    from io import BytesIO

    from openpyxl import Workbook
    from openpyxl.styles import Font
    from fastapi.responses import StreamingResponse

    wb = Workbook()
    ws = wb.active
    ws.title = "Call Report"
    headers = ["Turn", "Mode", "Transcript", "Reply", "Stage", "Provider", "Input", "Output", "Cost (INR)", "Later Cost (INR)", "Latency (ms)"]
    ws.append(headers)
    for cell in ws[1]:
        cell.font = Font(bold=True)

    grand_cost = 0.0
    grand_later_cost = 0.0
    grand_latency = 0.0
    for t in req.turns:
        m = t.metrics
        turn_later_cost = 0.0
        for stage_name in ("stt", "llm", "tts", "live"):
            stage = m.get(stage_name)
            if stage:
                turn_later_cost += stage.get("cost_after_cutover_inr", stage["cost_inr"])
            row = _stage_row(t.turn_number, t.mode, t.transcript, t.reply_text, stage_name.upper(), stage)
            if row:
                ws.append(row)
        later_cost_cell = round(turn_later_cost, 5) if abs(turn_later_cost - m["total_cost_inr"]) > 1e-6 else ""
        total_row = [t.turn_number, t.mode, t.transcript, t.reply_text, "TOTAL", "", "", "", m["total_cost_inr"], later_cost_cell, m["total_latency_ms"]]
        ws.append(total_row)
        for cell in ws[ws.max_row]:
            cell.font = Font(bold=True)
        grand_cost += m["total_cost_inr"]
        grand_later_cost += turn_later_cost
        grand_latency += m["total_latency_ms"]

    grand_later_cost_cell = round(grand_later_cost, 5) if abs(grand_later_cost - grand_cost) > 1e-6 else ""
    ws.append([])
    ws.append(["", "", "", "", "", "", "", "GRAND TOTAL", round(grand_cost, 5), grand_later_cost_cell, round(grand_latency, 1)])
    for cell in ws[ws.max_row]:
        cell.font = Font(bold=True)

    for col, width in zip("ABCDEFGHIJK", [6, 10, 35, 35, 8, 10, 28, 28, 12, 14, 12]):
        ws.column_dimensions[col].width = width

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    filename = f"voicebot_call_report_{uuid.uuid4().hex[:8]}.xlsx"
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/health", tags=["System"], summary="Which API keys are configured")
def health():
    return {
        "sarvam_configured": bool(K.sarvam),
        "gemini_configured": _client("gemini") is not None,
        "gemini_live_model": GEMINI_LIVE_MODEL,
        "deepgram_configured": bool(K.deepgram),
        "elevenlabs_configured": bool(K.elevenlabs),
        "gnani_configured": bool(K.gnani),
        "groq_configured": _client("groq") is not None,
        "gnani_evon_configured": gnani_client is not None,
        "open_call_http_clients": len(call_http.OPEN),  # one per call in progress; more would mean a leak
    }


app.include_router(call_store.router)

# Static files go last, so they don't shadow the /api/* and /ws/* routes above.
#   /            the web app (web/out, built with `npm run build` in web/); the plain test page if not built
#   /classic/    the plain test page (frontend/)
#   /engine/ /filler-sounds/ /ambience/   the browser audio engine and its sounds, shared by both pages
_root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_frontend_dir = os.path.join(_root_dir, "frontend")
_web_dir = os.path.join(_root_dir, "web", "out")
app.mount("/engine", StaticFiles(directory=_frontend_dir), name="engine")
app.mount("/filler-sounds", StaticFiles(directory=os.path.join(_frontend_dir, "filler-sounds")), name="filler-sounds")
app.mount("/ambience", StaticFiles(directory=os.path.join(_frontend_dir, "ambience")), name="ambience")
app.mount("/classic", StaticFiles(directory=_frontend_dir, html=True), name="classic")
app.mount(
    "/",
    StaticFiles(directory=_web_dir if os.path.isfile(os.path.join(_web_dir, "index.html")) else _frontend_dir, html=True),
    name="frontend",
)
