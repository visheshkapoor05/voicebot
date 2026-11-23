"""Pricing constants and cost calculators for every API call this app makes.

Rates are pay-as-you-go. Sarvam/Gemini rates pulled from
https://docs.sarvam.ai/api/getting-started/pricing and
https://ai.google.dev/gemini-api/docs/pricing as of 2026-10-27. Deepgram/Groq
rates below checked 2026-10-30 -- see the per-section comments, since two of
the Groq rates are no longer on Groq's current public price list (the model
got deprecated, or moved to enterprise-only pricing) and are kept here as the
last confirmed published number, not a live price. These move -- check the
source pages if a cost number here looks stale.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

USD_TO_INR = 95.0  # approximate; update if it drifts materially

# Sarvam STT (Saaras, standard, pay-as-you-go): per minute of input audio.
SARVAM_STT_RATE_PER_MINUTE_INR = 0.49

# Deepgram Nova-3 Multilingual, streaming, pay-as-you-go -- confirmed directly
# on https://deepgram.com/pricing (checked 2026-10-30): $0.0092/min, no
# promotional rate listed there (some third-party aggregators quote a lower
# "promo" number with no stated end date; this uses Deepgram's own page).
DEEPGRAM_STT_MULTILINGUAL_RATE_PER_MINUTE_USD = 0.0092

# Gnani Prisma STT (a different Gnani product from Evon v3.3 -- see the LLM
# section below), real hosted API, billed per hour of audio -- confirmed on
# Gnani's own pricing/credits page (checked 2026-10-30): ₹27.00/hour, uniform
# across REST, WebSocket, and Batch tiers. Already in INR, no USD conversion.
GNANI_STT_RATE_PER_MINUTE_INR = 27.0 / 60.0

# Gnani Timbre TTS (same account/pricing page as Prisma above): ₹27.00 per
# 10,000 characters -- pricier than Sarvam right now (₹1.00 promo / ₹2.00
# standard per 1,000 chars), no announced future price change, so
# tts_cost_after_cutover_inr() below just returns this same rate unchanged.
GNANI_TTS_RATE_PER_1K_CHARS_INR = 27.0 / 10.0

# Sarvam TTS (Bulbul v4 Flash REST, pay-as-you-go): per 1,000 characters.
# ₹1.00 is a 50%-off promo rate active through 2026-11-11; reverts to ₹2.00
# starting 2026-11-12. Switches automatically based on today's date -- no
# manual edit needed when the cutover hits.
SARVAM_TTS_PROMO_END_DATE = date(2026, 11, 12)
SARVAM_TTS_RATE_PER_1K_CHARS_INR_PROMO = 1.00
SARVAM_TTS_RATE_PER_1K_CHARS_INR_STANDARD = 2.00


def _sarvam_tts_rate_per_1k_chars_inr() -> float:
    if date.today() < SARVAM_TTS_PROMO_END_DATE:
        return SARVAM_TTS_RATE_PER_1K_CHARS_INR_PROMO
    return SARVAM_TTS_RATE_PER_1K_CHARS_INR_STANDARD

# Speechify TTS (Simba 3.5, streaming -- the model this app always requests,
# since it's the only one of Speechify's three models covering Hindi among
# its 48 languages; confirmed live 2026-11-04 via GET /v1/voices?locale=hi).
# Per 1M characters, USD, confirmed directly on speechify.ai/pricing
# (checked 2026-11-04). $10/1M is a launch-price discount on the Starter
# tier active through 2026-11-21, after which Simba 3.5 reverts to its
# $20/1M list price -- same cutover shape as Sarvam's promo above. Starter
# tier used as the default assumption since the actual account tier behind
# SPEECHIFY_API_KEY isn't knowable from here; Pro ($8/$16 per 1M) and Scale
# ($6/$12 per 1M) are cheaper if the real account is on a higher tier --
# override via the rate constants below if that's confirmed. Simba 3.0/3.2
# don't have this cutover (flat $10/1M on Starter always), but this app
# never requests those models.
SPEECHIFY_PRICE_DOUBLES_DATE = date(2026, 11, 21)
SPEECHIFY_TTS_RATE_PER_1M_CHARS_USD_LAUNCH = 10.0
SPEECHIFY_TTS_RATE_PER_1M_CHARS_USD_LIST = 20.0


def _speechify_tts_rate_per_1m_chars_usd() -> float:
    if date.today() < SPEECHIFY_PRICE_DOUBLES_DATE:
        return SPEECHIFY_TTS_RATE_PER_1M_CHARS_USD_LAUNCH
    return SPEECHIFY_TTS_RATE_PER_1M_CHARS_USD_LIST

# Fonada Labs Klone V2 Flash (voice-clone TTS, streaming) -- confirmed on
# fonadalabs.ai/pricing (checked 2026-11-05): ₹6 per 10,000 characters, flat,
# no announced future change, so tts_cost_after_cutover_inr() below just
# returns this same rate unchanged, same shape as Gnani's flat rate.
FONADA_TTS_RATE_PER_1K_CHARS_INR = 6.0 / 10.0

# Sarvam chat LLM (sarvam-105b-conversations), per 1M tokens.
SARVAM_LLM_INPUT_RATE_PER_1M_INR = 15.0
SARVAM_LLM_OUTPUT_RATE_PER_1M_INR = 60.0

# Gemma 4 31B on Sarvam's /v2 open-weight endpoint, per 1M tokens, checked
# 2026-11-05 on docs.sarvam.ai. usage.prompt_tokens_details.cached_tokens
# reports a large share of the prompt as cached, priced at the cached rate.
GEMMA4_LLM_INPUT_RATE_PER_1M_INR = 35.0
GEMMA4_LLM_CACHED_INPUT_RATE_PER_1M_INR = 10.0
GEMMA4_LLM_OUTPUT_RATE_PER_1M_INR = 90.0

# Gemini 3.1 Flash-Lite, per 1M tokens, converted from USD.
GEMINI_LLM_INPUT_RATE_PER_1M_USD = 0.25
GEMINI_LLM_OUTPUT_RATE_PER_1M_USD = 1.50
GEMINI_LLM_INPUT_RATE_PER_1M_INR = GEMINI_LLM_INPUT_RATE_PER_1M_USD * USD_TO_INR
GEMINI_LLM_OUTPUT_RATE_PER_1M_INR = GEMINI_LLM_OUTPUT_RATE_PER_1M_USD * USD_TO_INR

# Groq-hosted models, per 1M tokens, converted from USD. IMPORTANT: as of this
# check (2026-10-30), BOTH of these have been pulled from Groq's current
# public price list, for different reasons --
# meta-llama/llama-4-maverick-17b-128e-instruct was deprecated 2026-03-09 in
# favor of openai/gpt-oss-120b (console.groq.com/docs/deprecations), and
# llama-3.1-8b-instant moved from self-serve pay-as-you-go to
# Enterprise/"Contact Sales" pricing (console.groq.com/docs/models). The
# numbers below are the last publicly confirmed self-serve rate for each, not
# a live price -- a pay-as-you-go key may get a 4xx calling either model id
# today. Verify against your own Groq console before budgeting off these.
GROQ_MAVERICK_INPUT_RATE_PER_1M_USD = 0.50
GROQ_MAVERICK_OUTPUT_RATE_PER_1M_USD = 0.77
GROQ_LLAMA31_INPUT_RATE_PER_1M_USD = 0.05
GROQ_LLAMA31_OUTPUT_RATE_PER_1M_USD = 0.08

# Gnani Evon v3.3 (30B MoE, ~3.5B active params/token) has no hosted/metered
# API as of this check -- it ships as open weights (Apache 2.0, via Hugging
# Face) for self-hosting, not a pay-as-you-go endpoint. Cost here is 0 by
# definition (Gnani doesn't bill per token); your real cost is whatever you
# pay for the GPU/inference host running it, which this app has no way to
# observe or meter.
GROQ_LLM_RATES_PER_1M_USD = {
    "groq_maverick": (GROQ_MAVERICK_INPUT_RATE_PER_1M_USD, GROQ_MAVERICK_OUTPUT_RATE_PER_1M_USD),
    "groq_llama31": (GROQ_LLAMA31_INPUT_RATE_PER_1M_USD, GROQ_LLAMA31_OUTPUT_RATE_PER_1M_USD),
}

# Cerebras: wafer-scale chips, the fastest tokens/sec of any provider we've
# looked at in this project (gpt-oss-120b: ~3,000 tok/s; qwen-3.8-27b:
# ~1,850 tok/s, per Cerebras's own docs) -- the explicit "pay a premium for
# raw speed" option, unlike Sarvam/Groq which compete partly on price.
# Checked 2026-11-03: these are the ONLY two models on Cerebras's standard
# pay-as-you-go Cloud API tier (api.cerebras.ai) -- everything else,
# including Llama 3.3 70B and Llama 4 Maverick (interesting: still listed at
# all on Cerebras, unlike Groq where it's deprecated), is "Dedicated
# Inference" only, a different reserved-capacity product, not simple
# pay-as-you-go. Qwen has materially better documented multilingual/Indic
# training than gpt-oss, so it's the better pick for Hinglish despite
# costing more and running slower here.
CEREBRAS_GPTOSS_INPUT_RATE_PER_1M_USD = 0.35
CEREBRAS_GPTOSS_OUTPUT_RATE_PER_1M_USD = 0.75
CEREBRAS_QWEN_INPUT_RATE_PER_1M_USD = 0.99
CEREBRAS_QWEN_OUTPUT_RATE_PER_1M_USD = 1.49
CEREBRAS_LLM_RATES_PER_1M_USD = {
    "cerebras_gptoss": (CEREBRAS_GPTOSS_INPUT_RATE_PER_1M_USD, CEREBRAS_GPTOSS_OUTPUT_RATE_PER_1M_USD),
    "cerebras_qwen": (CEREBRAS_QWEN_INPUT_RATE_PER_1M_USD, CEREBRAS_QWEN_OUTPUT_RATE_PER_1M_USD),
}

# Gemini TTS is billed in tokens, not characters: text input tokens + audio
# output tokens (audio tokens correspond to 25 tokens/second of generated
# speech). gemini-3.8-flash-lite-tts is the cheapest of Gemini's TTS tiers.
# Rate holds through 2026-12-31; both double starting 2027-01-01 per
# Google's published pricing page. Switches automatically based on today's
# date -- no manual edit needed when the cutover hits.
GEMINI_TTS_PRICE_DOUBLES_DATE = date(2027, 1, 1)
GEMINI_TTS_INPUT_RATE_PER_1M_USD_CURRENT = 0.50
GEMINI_TTS_OUTPUT_RATE_PER_1M_USD_CURRENT = 6.00
GEMINI_TTS_INPUT_RATE_PER_1M_USD_2027 = 1.00
GEMINI_TTS_OUTPUT_RATE_PER_1M_USD_2027 = 12.00


def _gemini_tts_rates_per_1m_usd() -> tuple[float, float]:
    if date.today() < GEMINI_TTS_PRICE_DOUBLES_DATE:
        return GEMINI_TTS_INPUT_RATE_PER_1M_USD_CURRENT, GEMINI_TTS_OUTPUT_RATE_PER_1M_USD_CURRENT
    return GEMINI_TTS_INPUT_RATE_PER_1M_USD_2027, GEMINI_TTS_OUTPUT_RATE_PER_1M_USD_2027

# Gemini Live (gemini-3.8-live, audio-to-audio). Verified live against a real
# session: usageMetadata breaks prompt tokens into TEXT and AUDIO modalities,
# and response tokens into audio + a separate "thoughts" (reasoning) count.
# Measured directly: 1.28s of input audio -> 252 audio tokens (NOT the ~32
# tokens the docs' "25 tokens/sec" guidance would predict) -- input audio
# tokenizes far more expensively than that heuristic suggests. Use real
# usageMetadata counts per turn, never estimate from duration.
# Thinking/"thoughts" tokens' exact billing rate isn't documented -- billed
# here at the text-output rate as a best guess; verify against a real invoice
# if this needs to be precise.
GEMINI_LIVE_INPUT_TEXT_RATE_PER_1M_USD = 0.75
GEMINI_LIVE_INPUT_AUDIO_RATE_PER_1M_USD = 3.00
GEMINI_LIVE_OUTPUT_TEXT_RATE_PER_1M_USD = 4.50
GEMINI_LIVE_OUTPUT_AUDIO_RATE_PER_1M_USD = 12.00
GEMINI_LIVE_INPUT_TEXT_RATE_PER_1M_INR = GEMINI_LIVE_INPUT_TEXT_RATE_PER_1M_USD * USD_TO_INR
GEMINI_LIVE_INPUT_AUDIO_RATE_PER_1M_INR = GEMINI_LIVE_INPUT_AUDIO_RATE_PER_1M_USD * USD_TO_INR
GEMINI_LIVE_OUTPUT_TEXT_RATE_PER_1M_INR = GEMINI_LIVE_OUTPUT_TEXT_RATE_PER_1M_USD * USD_TO_INR
GEMINI_LIVE_OUTPUT_AUDIO_RATE_PER_1M_INR = GEMINI_LIVE_OUTPUT_AUDIO_RATE_PER_1M_USD * USD_TO_INR


# ElevenLabs (elevenlabs.io/pricing/api, read 2026-11-19): Scribe v2 Realtime and Scribe v3 Live are
# both $0.22 per hour of audio; Flash v2.5 TTS is $0.04 per 1,000 characters.
ELEVENLABS_STT_RATE_PER_HOUR_USD = 0.22
ELEVENLABS_TTS_RATE_PER_1K_CHARS_USD = 0.04


def stt_cost_inr(provider: str, audio_seconds: float) -> float:
    if provider == "elevenlabs":
        rate = ELEVENLABS_STT_RATE_PER_HOUR_USD * USD_TO_INR / 60.0
    elif provider == "deepgram":
        rate = DEEPGRAM_STT_MULTILINGUAL_RATE_PER_MINUTE_USD * USD_TO_INR
    elif provider == "gnani":
        rate = GNANI_STT_RATE_PER_MINUTE_INR
    else:
        rate = SARVAM_STT_RATE_PER_MINUTE_INR
    return (audio_seconds / 60.0) * rate


def tts_cost_inr(provider: str, char_count: int, input_tokens: int = 0, output_tokens: int = 0) -> float:
    """Sarvam bills by input characters; Gemini bills by input+output tokens.
    Pass the actual token counts from Gemini's usageMetadata for provider="gemini".
    Both rates are date-aware -- see _gemini_tts_rates_per_1m_usd() and
    _sarvam_tts_rate_per_1k_chars_inr() for the cutover dates."""
    if provider == "gemini":
        in_rate_usd, out_rate_usd = _gemini_tts_rates_per_1m_usd()
        return (input_tokens / 1_000_000) * in_rate_usd * USD_TO_INR + (
            output_tokens / 1_000_000
        ) * out_rate_usd * USD_TO_INR
    if provider == "gnani":
        return (char_count / 1000.0) * GNANI_TTS_RATE_PER_1K_CHARS_INR
    if provider == "speechify":
        return (char_count / 1_000_000) * _speechify_tts_rate_per_1m_chars_usd() * USD_TO_INR
    if provider == "fonada":
        return (char_count / 1000.0) * FONADA_TTS_RATE_PER_1K_CHARS_INR
    if provider == "elevenlabs":
        return (char_count / 1000.0) * ELEVENLABS_TTS_RATE_PER_1K_CHARS_USD * USD_TO_INR
    return (char_count / 1000.0) * _sarvam_tts_rate_per_1k_chars_inr()


def tts_cost_after_cutover_inr(provider: str, char_count: int, input_tokens: int = 0, output_tokens: int = 0) -> float:
    """Same cost calc as tts_cost_inr(), but always at the POST-cutover rate
    (Sarvam's standard ₹2/1k chars, or Gemini's doubled 2027 rate) regardless
    of today's date -- lets the UI show "now" vs "after <date>" side by side.
    Equal to tts_cost_inr() once the cutover has actually passed."""
    if provider == "gemini":
        return (input_tokens / 1_000_000) * GEMINI_TTS_INPUT_RATE_PER_1M_USD_2027 * USD_TO_INR + (
            output_tokens / 1_000_000
        ) * GEMINI_TTS_OUTPUT_RATE_PER_1M_USD_2027 * USD_TO_INR
    if provider == "gnani":
        return (char_count / 1000.0) * GNANI_TTS_RATE_PER_1K_CHARS_INR  # no announced future change -- same as tts_cost_inr()
    if provider == "speechify":
        return (char_count / 1_000_000) * SPEECHIFY_TTS_RATE_PER_1M_CHARS_USD_LIST * USD_TO_INR
    if provider == "fonada":
        return (char_count / 1000.0) * FONADA_TTS_RATE_PER_1K_CHARS_INR  # no announced future change -- same as tts_cost_inr()
    if provider == "elevenlabs":
        return tts_cost_inr("elevenlabs", char_count)  # no announced future change
    return (char_count / 1000.0) * SARVAM_TTS_RATE_PER_1K_CHARS_INR_STANDARD


def tts_cutover_date_str(provider: str) -> str:
    if provider == "gemini":
        return GEMINI_TTS_PRICE_DOUBLES_DATE.isoformat()
    if provider == "gnani":
        return ""  # no known future price change
    if provider == "speechify":
        return SPEECHIFY_PRICE_DOUBLES_DATE.isoformat()
    if provider in ("fonada", "elevenlabs"):
        return ""  # no known future price change
    return SARVAM_TTS_PROMO_END_DATE.isoformat()


def live_cost_inr(input_text_tokens: int, input_audio_tokens: int, output_audio_tokens: int, thoughts_tokens: int) -> float:
    """Cost for one Gemini Live turn, from real usageMetadata modality breakdown."""
    return (
        (input_text_tokens / 1_000_000) * GEMINI_LIVE_INPUT_TEXT_RATE_PER_1M_INR
        + (input_audio_tokens / 1_000_000) * GEMINI_LIVE_INPUT_AUDIO_RATE_PER_1M_INR
        + (output_audio_tokens / 1_000_000) * GEMINI_LIVE_OUTPUT_AUDIO_RATE_PER_1M_INR
        + (thoughts_tokens / 1_000_000) * GEMINI_LIVE_OUTPUT_TEXT_RATE_PER_1M_INR
    )


def llm_cost_inr(provider: str, input_tokens: int, output_tokens: int, cached_input_tokens: int = 0) -> tuple[float, float, float]:
    """Returns (input_cost, output_cost, total_cost) in INR. cached_input_tokens
    is part of input_tokens, and only changes the price for gemma4."""
    if provider == "gemini":
        in_rate, out_rate = GEMINI_LLM_INPUT_RATE_PER_1M_INR, GEMINI_LLM_OUTPUT_RATE_PER_1M_INR
    elif provider == "gemma4":
        in_rate, out_rate = GEMMA4_LLM_INPUT_RATE_PER_1M_INR, GEMMA4_LLM_OUTPUT_RATE_PER_1M_INR
    elif provider in GROQ_LLM_RATES_PER_1M_USD:
        in_usd, out_usd = GROQ_LLM_RATES_PER_1M_USD[provider]
        in_rate, out_rate = in_usd * USD_TO_INR, out_usd * USD_TO_INR
    elif provider in CEREBRAS_LLM_RATES_PER_1M_USD:
        in_usd, out_usd = CEREBRAS_LLM_RATES_PER_1M_USD[provider]
        in_rate, out_rate = in_usd * USD_TO_INR, out_usd * USD_TO_INR
    elif provider == "gnani_evon":
        in_rate, out_rate = 0.0, 0.0  # self-hosted open weights, no metered API cost -- see comment above
    else:
        in_rate, out_rate = SARVAM_LLM_INPUT_RATE_PER_1M_INR, SARVAM_LLM_OUTPUT_RATE_PER_1M_INR
    input_cost = (input_tokens / 1_000_000) * in_rate
    if provider == "gemma4":
        input_cost -= (cached_input_tokens / 1_000_000) * (in_rate - GEMMA4_LLM_CACHED_INPUT_RATE_PER_1M_INR)
    output_cost = (output_tokens / 1_000_000) * out_rate
    return input_cost, output_cost, input_cost + output_cost


@dataclass
class StageMetrics:
    """Metrics for one pipeline stage (STT, LLM, or TTS)."""

    stage: str
    latency_ms: float
    cost_inr: float
    extra: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"stage": self.stage, "latency_ms": round(self.latency_ms, 1), "cost_inr": round(self.cost_inr, 5), **self.extra}


@dataclass
class TurnMetrics:
    """All metrics for a single conversational turn. Pipeline mode fills
    stt/llm/tts; Gemini Live mode fills the single unified `live` stage
    instead (one audio-to-audio model, no separate stages to report)."""

    stt: StageMetrics | None = None
    llm: StageMetrics | None = None
    tts: StageMetrics | None = None
    live: StageMetrics | None = None

    def to_dict(self) -> dict:
        stages = [s for s in (self.stt, self.llm, self.tts, self.live) if s is not None]
        total_cost = sum(s.cost_inr for s in stages)
        total_latency = sum(s.latency_ms for s in stages)
        return {
            "stt": self.stt.to_dict() if self.stt else None,
            "llm": self.llm.to_dict() if self.llm else None,
            "tts": self.tts.to_dict() if self.tts else None,
            "live": self.live.to_dict() if self.live else None,
            "total_cost_inr": round(total_cost, 5),
            "total_latency_ms": round(total_latency, 1),
        }
