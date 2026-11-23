# Voicebot reference: how it works, measurements, known gaps

(The project overview, setup and deployment are in the root `README.md`; this file is the
detailed reference. Paths are relative to the project root.)

A browser voice bot, with an optional phone-call mode (Asterisk, below).
Two modes, under separate tabs:

1. **Conversation Bot** -- live, spoken back-and-forth with an AI, turn-taking
   by voice (it stops talking if you start talking, and replies once you stop).
   You write the system prompt and pick an **architecture**:
   - **Pipeline** -- separate STT → LLM → TTS stages, each independently
     Sarvam or Gemini (mix and match freely). Turn-taking is client-side
     (record until ~900ms of silence, then send).
   - **Gemini Live** -- a single audio-to-audio model over a WebSocket
     relay. No separate STT/LLM/TTS -- one model does all three, and
     turn-taking/barge-in is handled by Gemini's own server-side VAD, not
     client-side silence detection. Measured ~230ms time-to-first-audio
     against the real API, in line with Google's published ~320ms p50.
2. **Announcement Bot** -- paste a script, get it back as playable/downloadable
   audio. No conversation, no mic input -- just text-to-speech, same
   Sarvam/Gemini choice.

Every turn/response includes a full cost and latency breakdown per stage
(STT, LLM, TTS, or the unified Live stage) plus totals, both in the UI and
in the raw API response. When a Conversation Bot call ends, a full report
table of every turn's stage-by-stage metrics is shown, with a one-click
Excel download (`/api/export-report`, via openpyxl) covering the whole call.

## Setup

```bash
bash run.sh setup            # creates .venv and installs requirements.txt
cp .env.example .env         # one .env for the whole project
```

Fill in `.env`:
- `SARVAM_API_KEY` -- required for STT, TTS, and the Sarvam LLM option.
- `GEMINI_API_KEY` -- required for any Gemini option (Pipeline's Gemini
  LLM/TTS, or Gemini Live mode). The app works fine without it; Gemini
  options in the UI just error if selected until the key is added.
- `GEMINI_MODEL` (optional) -- Pipeline LLM model, default `gemini-3.1-flash-lite`.
- `GEMINI_LIVE_MODEL` (optional) -- Live mode model, default `gemini-3.8-live`
  (verified live against the real API; this is the only confirmed-working
  model id as of 2026-10-27 -- other candidates like
  `gemini-live-2.5-flash-preview` 404'd).
- `DEEPGRAM_API_KEY` (optional) -- enables Deepgram Nova-3 Multilingual as a
  second realtime STT option in Pipeline mode's "Realtime streaming"
  transport, alongside Sarvam's. Without it, the Deepgram radio option in the
  UI just errors if selected, same pattern as Gemini without its key.
- `GROQ_API_KEY` (optional) -- enables two more LLM swap options: Groq-hosted
  Llama 4 Maverick and Llama 3.1 8B. **Caveat, checked 2026-10-30**: Groq's
  own docs show `meta-llama/llama-4-maverick-17b-128e-instruct` as deprecated
  (replaced by `openai/gpt-oss-120b`) and `llama-3.1-8b-instant` as moved to
  Enterprise/"Contact Sales" pricing -- a pay-as-you-go key may get a 4xx from
  either model id today. Both are still wired exactly as requested; override
  the model id via `GROQ_MAVERICK_MODEL`/`GROQ_LLAMA31_MODEL` if your account
  uses a different one.
- `GNANI_EVON_BASE_URL` (optional) -- a third LLM swap option, Gnani Evon v3.3
  (30B MoE). Evon has **no hosted API** -- it ships as open weights (Apache
  2.0, via Hugging Face) for self-hosting only. This must point at your own
  OpenAI-compatible inference server (vLLM, TGI, etc.) running those weights;
  leave blank to disable. `GNANI_EVON_API_KEY` and `GNANI_EVON_MODEL` are
  optional overrides for that server's auth and model id.
- `CEREBRAS_API_KEY` (optional) -- enables two more LLM swap options:
  Cerebras-hosted `gpt-oss-120b` and `qwen-3.8-27b`. Cerebras runs inference on
  its own wafer-scale chips and is the fastest tokens/sec of any provider in
  this app. **Checked 2026-11-03**: these are the *only* two models on
  Cerebras's standard pay-as-you-go tier -- everything else (Llama 3.3 70B,
  Llama 4 Maverick, etc.) needs their separate "Dedicated Inference"
  reserved-capacity product, not available on a plain API key. Override the
  model id via `CEREBRAS_GPTOSS_MODEL`/`CEREBRAS_QWEN_MODEL` if your account
  gets access to a different one.

## Run

```bash
cd backend
uvicorn main:app --reload --port 8000
```

Open http://localhost:8000 in Chrome or Firefox (needs microphone permission
for the Conversation Bot tab).

**Frontend changes need a browser reload to take effect** -- `uvicorn --reload`
only restarts the backend process; plain `.js`/`.html` files served via
`StaticFiles` have no build step or hot-reload of their own, so an already-open
tab keeps running whatever JS it loaded last. All responses are served with
`Cache-Control: no-store` (`main.py`'s `_no_cache_everything` middleware,
added 2026-11-03) specifically so a normal reload is enough -- the browser
can't silently keep serving a stale cached copy -- but you still need to
actually reload the tab after pulling or editing frontend code.

## How Pipeline mode's turn-taking works

Entirely client-side voice-activity detection (no server round-trips needed
to decide when you've stopped talking):

1. The browser continuously records your mic into chunks.
2. A simple RMS energy check (`app.js`, `ENERGY_THRESHOLD`) decides when
   you've started and stopped speaking (after ~900ms of silence following
   speech).
3. On stop, the whole utterance is sent to `/api/converse`, which runs
   STT → LLM → TTS server-side and returns the reply (text + audio) plus
   metrics.
4. The reply audio plays back. If you start talking again while it's still
   playing, playback is cut immediately (barge-in) and a new utterance
   starts recording.
5. Repeats until you hit "Stop Conversation".

Tune `ENERGY_THRESHOLD` / `SILENCE_MS_TO_STOP` in `frontend/app.js` if it's
cutting you off too early or waiting too long -- this depends on your mic
and room noise.

### Transport: REST vs. realtime streaming

The above (REST) is the default, but Pipeline mode's "Transport" selector
offers a second option that replaces all three stages' transports -- STT,
LLM, and TTS -- with streaming WebSocket equivalents, pipelined so they
overlap instead of running one after another:

1. **STT**: browser opens a WebSocket to `/ws/pipeline-stream`, which relays
   to a realtime STT provider -- Sarvam (`saaras:v3-realtime`, the default)
   or Deepgram (Nova-3 Multilingual), picked per-call via a new "Which
   realtime STT" radio shown only for this transport. Same continuous
   `AudioWorklet` capture as Gemini Live (`live-worklet.js`, reused by
   `pipeline-stream.js`), streaming 16kHz PCM continuously. Sarvam's own
   server-side VAD emits `vad.speech_start` / `vad.speech_end` /
   `transcript.final`; `transcript.final` kicks off the turn. Deepgram's
   equivalent events are `SpeechStarted` / `UtteranceEnd` / a `Results`
   message with `speech_final: true`, and its audio frames are sent as raw
   binary over the WebSocket rather than Sarvam's base64-in-JSON envelope.
   Optional "Speculative execution" checkbox (Sarvam only): instead of
   waiting for `transcript.final`, starts the LLM+TTS reply the instant
   `vad.speech_end` fires, using whatever Sarvam's interim
   `transcript.partial` text was at that moment. See "Known gaps" below for
   how this is kept safe when that guess turns out wrong.
2. **LLM**: the reply streams token-by-token. Sarvam, Groq, and Gnani Evon
   all use the same OpenAI-compatible SSE shape on `/chat/completions` with
   `stream: true`; Gemini uses REST `streamGenerateContent?alt=sse` -- all
   raw-protocol-verified live except Groq/Gnani (see caveats below), no SDK.
   Each token is forwarded to the browser immediately as `transcript_partial`
   (so the bot's text appears live, not all at once).
3. **TTS**: as the LLM's token stream produces complete sentences (split on
   `. ! ? । \n`), each sentence is piped into Sarvam's streaming TTS
   WebSocket (`wss://api.sarvam.ai/text-to-speech/ws?model=bulbul:v4-flash`)
   as soon as it's ready -- so sentence 1 starts synthesizing while the LLM
   is still generating sentence 2+. This endpoint isn't fully documented;
   the raw protocol was verified live: `config` -> `text` -> `flush` per
   sentence, audio comes back as base64 `audio/pcm` chunks, and
   `send_completion_event=true` (a **URL query param**, not a config field --
   the docs don't make this distinction clear) is required to get an
   explicit per-sentence `final` event, otherwise the server just goes
   silent with no completion signal at all. Raw PCM chunks (24kHz, same rate
   Gemini Live already uses) are forwarded to the browser immediately and
   scheduled gaplessly via the same `AudioBufferSourceNode` chain `live.js`
   uses for Gemini Live's streamed audio.
4. This only applies when **TTS provider is Sarvam** -- Gemini's TTS has no
   verified streaming WebSocket, so picking Gemini for TTS falls back to the
   old behavior (wait for the full LLM reply, one non-streaming TTS call,
   one complete WAV played via a plain `Audio` element). LLM provider choice
   (Sarvam/Gemini) stays independent either way, and the fallback also
   kicks in automatically if the streaming TTS connection fails to open.
5. Sarvam's realtime STT has no native "interrupted" signal like Gemini
   Live's. Barge-in is approximated client-side two ways, whichever fires
   first: (a) any `speech_start` arriving from the STT provider while the
   bot's reply is still playing, same as before, or (b) `pipeline-stream.js`
   computing the mic's own dBFS level locally on every ~100ms chunk and
   cutting playback the instant it's sustained-loud while the bot is
   speaking, **without waiting for (a)'s round trip to the STT provider and
   back**. (b) also sends `{"type": "client_barge_in"}` to the backend,
   which stops feeding the TTS pipeline further sentences and, critically,
   stops committing the FULL generated reply to conversation history --
   only the sentences that were actually sent to the browser before the
   interrupt get committed (with a note marking where it was cut off), so
   the next LLM call doesn't wrongly assume the user heard a reply they
   never did. See "Known gaps" below.

**Measured live** (Sarvam LLM + Sarvam TTS, pipelined): total turn latency
~1.3s, down from the non-streaming REST path's ~3.9s and the STT-only
streaming version's ~2.4-4.7s -- because LLM generation (`sentences_sent`
tracked) and TTS synthesis now overlap instead of running sequentially, and
audio starts playing ~500ms after the transcript finalizes rather than
waiting for the entire reply to synthesize first. With Gemini as the LLM
(slower time-to-first-token, ~1-1.7s observed), total turn latency is
~2.2s -- still pipelined and still faster than running Gemini's LLM call
and Sarvam's non-streaming TTS call sequentially would be, just bottlenecked
more by Gemini's own latency than by TTS.

All latencies here measure time-to-first-audio, not time-to-fully-synthesized
-- the bot is already talking well before the whole reply finishes being
turned into speech, since chunks play as they arrive. Concretely: `tts.
latency_ms` is the time from the LLM finishing to the *first* TTS chunk
being ready, not the last one (that full-completion figure is still
available as `tts.full_synthesis_latency_ms`, for anyone who wants it, but
it's not what the user actually waited through in silence). `total_latency_ms`
is `stt.latency_ms + llm.latency_ms + tts.latency_ms` -- each stage's own
non-overlapping contribution to "how long until the user heard something,"
anchored from the moment they stopped talking (not from the realtime
pipeline's own `/ws/pipeline-stream` connect time). This replaced an earlier
version of this metric that quietly excluded STT's own wait entirely and
measured TTS as full-completion time, both of which overstated how long the
user was actually waiting in silence.

### Extra STT and LLM provider options

Added as swap-in alternatives alongside the original Sarvam/Gemini choices,
same `_llm_chat()`/`_llm_chat_stream()` and STT-event-normalization dispatch
pattern as the existing providers (`backend/main.py`):

- **STT -- Deepgram Nova-3 Multilingual**: a second realtime streaming
  option next to Sarvam's, selectable only under "Realtime streaming"
  transport. Implemented per Deepgram's documented WebSocket message shapes
  (`developers.deepgram.com`), **not live-verified** -- no Deepgram API key
  was available while building this. If you turn it on and something looks
  off, the most likely culprit is the `UtteranceEnd`/`SpeechStarted`/
  `Results(speech_final=true)` event mapping in `stt_to_turns()` -- Deepgram
  doesn't strictly guarantee `UtteranceEnd` fires before the final `Results`
  message the way Sarvam's two-step `vad.speech_end` → `transcript.final`
  does, so the STT latency number for this path specifically needs real-mic
  testing to trust.
- **STT -- Gnani Prisma**: a third realtime streaming option, **confirmed
  live end-to-end** with a real API key (2026-10-30) -- connection, VAD
  `speech_start`, a real Hinglish transcript (`"हाँ जी बताइए क्या offer है?"`,
  the model's "codemix" format correctly keeping "offer" un-transliterated),
  and a full turn through to synthesized audio, all through this app's
  actual `/ws/pipeline-stream` handler, not just a standalone protocol probe.
  One real deviation from Gnani's own docs found during that test: the
  documented `processing` event (meant to fire right at end-of-speech,
  playing the same role as Sarvam's `vad.speech_end`) **did not show up** --
  the server went straight from `speech_start` to the final `transcript`.
  Fixed by using the `latency` field Gnani includes directly on the
  transcript payload instead (also confirmed live, e.g. `253`ms) as the
  primary STT-latency source, falling back to the `processing` event's
  timestamp only if `latency` is ever absent. Also note: Prisma's protocol
  puts all config (auth, language, model, sample rate) in WebSocket *upgrade
  headers*, not a query string or a config message -- different from both
  Sarvam and Deepgram -- and audio must arrive as **exactly 1,024-byte**
  PCM16LE mono frames, which the browser's natural ~3,200-byte chunk size
  doesn't match, so `browser_to_stt()` re-buffers into exact frames for this
  provider only. This is a completely different Gnani product from Evon
  v3.3 below -- Prisma (STT) has a real hosted API; Evon does not.
- **LLM -- Groq (Llama 4 Maverick / Llama 3.1 8B)**: both OpenAI-compatible,
  reusing a new generic `OpenAICompatClient` (`backend/openai_compat_client.py`).
  **Checked against Groq's own docs on 2026-10-30**: Llama 4 Maverick is
  deprecated there (replaced by `openai/gpt-oss-120b`), and Llama 3.1 8B
  moved to Enterprise/"Contact Sales" pricing -- a pay-as-you-go `GROQ_API_KEY`
  may get a 4xx calling either model id today, even though both are wired up
  exactly as requested. The UI labels both options with this caveat directly
  rather than hiding it.
- **LLM -- Gnani Evon v3.3 (30B MoE)**: same `OpenAICompatClient`, pointed at
  `GNANI_EVON_BASE_URL`. Evon has no hosted API at all -- it's open weights
  only (Apache 2.0, via Hugging Face), so this only works if you stand up
  your own OpenAI-compatible server (vLLM, TGI, etc.) serving them. Cost for
  this option is always ₹0 in the metrics table, not because it's free, but
  because Gnani doesn't meter it -- your real cost is whatever GPU time you
  pay for, which this app can't see.
- **LLM -- Cerebras (gpt-oss-120b / qwen-3.8-27b)**: same `OpenAICompatClient`
  pattern as Groq, pointed at `https://api.cerebras.ai/v1`. **Checked directly
  against Cerebras's self-serve model catalog on 2026-11-03** (not just their
  marketing pages): the standard pay-as-you-go tier only exposes these two
  models -- everything else they advertise (Llama 3.3 70B, Llama 4 Maverick,
  which is notably *not* deprecated here unlike on Groq) sits behind a
  separate "Dedicated Inference" reserved-capacity product a plain API key
  can't reach. The pitch for Cerebras specifically is raw speed: wafer-scale
  inference chips, the fastest tokens/sec of any LLM provider wired into this
  app, which matters most for the realtime-streaming pipeline where
  time-to-first-token and tokens/sec both feed directly into end-to-end
  latency.

### TTS voice selection

All TTS providers have a voice/speaker picker, in both the Announcement
bot and Pipeline mode's conversation bot (REST and streaming both) -- Gemini
Live already had this for its own audio-to-audio voice. The dropdown shown
matches whichever TTS provider radio is selected. (Speechify is the one
exception: Pipeline-mode streaming only, no Announcement-bot REST path --
see below.)

- **Gemini**: the 5 prebuilt voices (Kore, Puck, Charon, Fenrir, Aoede),
  confirmed live to work on both the Live model and the standalone TTS model
  (`gemini-3.8-flash-lite-tts`).
- **Sarvam (Bulbul v4 Flash)**: a curated set of 8 speakers out of several
  hundred available -- the model's actual valid-speaker list isn't the
  short, simple names shown on Sarvam's docs page (e.g. "simran", "kavya");
  those return a 400 error -- the model wants a real speaker ID, which looks
  like `<name>_<lang>_<style>`
  (e.g. `shubh_enhi_ads`, the existing default; `kavya_hi_conversational`).
  The full list has ~250+ entries across languages and content styles
  (ads, customer service, devotional, kids, news, etc.) -- the dropdown
  only exposes a conversational/customer-style subset relevant to a voice
  assistant, not the full catalog. `_synthesize()` in `main.py` and both
  clients' `synthesize()` now take an optional voice override; omitting it
  falls back to each provider's configured default, same as before this
  feature existed.
- **Gnani (Timbre v2.5)**: a curated set of 10 out of 42 catalog voices,
  including `Poorvi` (the default) -- the catalog's one voice explicitly
  billed as "Hinglish", the rest a mix of Hindi male/female voices across
  styles (friendly, confident, professional, expressive). Confirmed live on
  both paths: the REST call (`gnani_tts_client.py`, one request = one
  complete WAV) and a realtime WebSocket mode
  (`wss://api.vachana.ai/api/v1/tts`) used automatically whenever Pipeline
  mode's transport is "Realtime streaming".

  Two real protocol findings from building this, both the kind no amount of
  reading the docs would have caught:

  1. **No separate "config" frame.** Unlike Sarvam, Gnani's realtime TTS has
     nothing equivalent to a one-time upfront config message -- voice/model/
     language/audio format all ride inside each per-sentence request
     message instead, sent fresh every time (`_tts_stream_sentence_frames()`
     in `main.py`).
  2. **One connection per sentence, not one connection for the whole
     turn -- CONFIRMED LIVE despite Gnani's own docs saying the opposite.**
     The docs state you can "send another synthesis request on the same
     connection without closing." In practice, verified directly with a
     real multi-sentence reply: a second request sent on an
     already-used connection comes back with zero audio and a bare
     `{"type":"complete","message":"Streaming completed"}` -- no error,
     just silently nothing -- even when sent only *after* the first
     request's own completion event. This happened whether the second
     request was fired immediately (racing the first) or only after
     properly waiting for the first to finish, ruling out a timing/ordering
     issue specifically. Opening a **fresh connection per sentence** fixed
     it outright (verified: both sentences of a real two-sentence reply
     came back with full audio, 2.56s and 5.44s respectively). First
     symptom of this bug in practice: real multi-sentence replies got cut
     off after the first sentence, every time -- while every single-sentence
     reply worked perfectly, which is exactly why it passed initial testing
     before being caught. `main.py`'s `gnani_tts_consumer()` now opens and
     closes one connection per queued sentence, processed strictly in
     order by a single background task (sentences cannot overlap each
     other for this provider -- there's no shared connection left to
     overlap onto -- but still overlap with the LLM still generating
     later sentences, which is where the actual latency win comes from).

  Also note: the REST endpoint's `"wav"` container response has a broken
  header -- both the RIFF and `data` chunk sizes come back as the
  placeholder `0xFFFFFFFF` instead of the real byte count (confirmed live),
  so `gnani_tts_client.py` computes audio duration from the actual payload
  size instead of trusting the header.

- **Speechify**: Pipeline-mode streaming only -- both models are
  selectable (`simba-3.5`, the default, and `simba-3.0`), plus a voice
  picker with the full Hindi catalog: 42 voices (`aadi`, the default, down
  through `vyom`), confirmed live as of 2026-11-04 by paginating the real
  `GET /v1/voices` endpoint (1,108 voices total across 51 locales) rather
  than guessing from docs. All 42 hi-IN voices support both models equally
  -- which actually contradicts Speechify's own docs page, which claims
  `simba-3.0` only covers English plus 5 European languages, no Hindi.
  Live data from the real catalog wins over that claim. No Announcement-
  bot/REST path exists for Speechify, since there's no non-streaming code
  path implemented (see below for why).

  **Different wire shape from Sarvam/Gnani, by necessity.** Sarvam and
  Gnani's streaming TTS are both raw PCM16 over a WebSocket. Speechify's
  streaming endpoint is plain chunked HTTP (`httpx.AsyncClient().stream()`)
  returning **MP3**, not PCM -- confirmed live via `speechify_probe.py`:
  `Content-Type: audio/mpeg`, `Transfer-Encoding: chunked`, and the first
  response bytes are the ID3v2 tag signature (`49 44 33`). Speechify's own
  streaming docs don't actually spell out the chunk/encoding format, so
  this was verified by probing the real API rather than trusted from docs.

  This system has no `ffmpeg` installed (confirmed: `which ffmpeg` finds
  nothing), so there was no cheap way to transcode MP3 to raw PCM
  server-side for true sub-sentence chunked playback like Sarvam/Gnani get.
  Installing it was deliberately avoided as an invasive, unrequested system
  change for what's a modest latency win given this app's short replies.
  Instead, `speechify_tts_consumer()` in `main.py` buffers each sentence's
  *complete* MP3 response and forwards it as one binary WebSocket message
  per sentence -- still real pipelining (sentence N+1's TTS starts while
  the LLM is still generating sentence N+2, same win as Gnani), just
  coarser-grained than Sarvam/Gnani's raw-PCM sub-sentence chunking.
  `pipeline-stream.js` plays these via a `<audio>`-element blob queue
  (`playQueuedBlob()`/`playNextQueuedBlob()`) instead of the raw-PCM
  `AudioContext` path used for Sarvam/Gnani, selected by provider via
  `STREAMING_BLOB_PROVIDERS` vs. `STREAMING_PCM_PROVIDERS`. Barge-in still
  works (`stopQueuedBlobPlayback()` clears the queue and stops the current
  `<audio>` element), and the recorder still only captures audio on the
  `ended` event -- never eagerly on arrival -- so an interrupted blob never
  pollutes the exported call recording, same principle as the PCM path.

  Cost is per-character like the others, but Speechify's own pricing page
  quotes USD/1M characters rather than INR, with a published launch-vs-list
  rate change: $10 -> $20 per 1M characters on 2026-11-21 (see
  `backend/costs.py`, same auto-switch-by-date pattern as Sarvam's TTS
  promo and Gemini's 2027 price doubling).

- **Fonada Labs Klone V2 Flash**: Pipeline-mode streaming only, cheapest of
  all five at ₹0.60/1,000 chars flat (confirmed on fonadalabs.ai/pricing,
  2026-11-05), no announced future change. India-hosted
  (`wss://api.fonada.ai`).

  **Same wire shape as Sarvam, unlike Speechify.** Confirmed live: raw
  PCM16, headerless, mono, 24kHz -- identical format to Sarvam's own
  streaming TTS, so this reuses Sarvam's exact `tts_ws`/persistent-
  connection architecture in `main.py` instead of needing a new consumer
  pattern. `pipeline-stream.js` needed zero changes beyond adding `"fonada"`
  to the existing `STREAMING_PCM_PROVIDERS` set -- no blob-queue workaround
  like Speechify required. Also confirmed live: **one WebSocket connection
  genuinely does handle multiple sequential utterances correctly** (two
  utterances sent back to back on one socket, both came back with real
  audio) -- the opposite of Gnani, whose docs claimed the same thing but
  turned out to be false in practice when tested. **Latency correction
  (2026-11-05):** an earlier version of this note claimed 248-410ms and
  "on par with or faster than Sarvam". That was wrong -- `tts.latency_ms`
  counts from when the LLM finishes, not from when TTS receives the text.
  Measured directly, Fonada's first bytes arrive in ~285ms but are mostly
  silence: audible voice comes ~700ms after the sentence is sent, against
  ~280ms for Bulbul v4 Flash on the same network (7 and 6 turns). Barge-in
  verified too: a `client_barge_in` sent right
  after the first audio chunk arrives correctly stops forwarding after that
  one chunk (not the ~20+ chunks a full reply produces) -- same "don't
  finish the line" guarantee as every other provider here.

  **This is a voice-CLONE API, not plain preset-voice TTS.** Every request
  needs a voice reference via `share_id` (a "Voice Arena" catalog voice),
  `audio` (file upload), or `audio_url` -- and `audio`/`audio_url` are
  enterprise-tier only (confirmed live: this key's free tier returned
  `{"error":"enterprise_only","current_tier":"free"}` when tried). There is
  also no public API to list Voice Arena catalog voices for other
  `share_id`s -- they're only visible inside Fonada's own login-walled
  dashboard. So unlike every other TTS provider here, this one has a
  free-text input instead of a voice dropdown (`pipeline-tts-voice-fonada`
  in `index.html`), defaulting to the one `share_id` confirmed working live
  (`0S4sYOHe`); paste in your own if you have one from Voice Arena.
  `klone_v2_pro` (the non-Flash model) doesn't stream at all -- one-shot
  REST only -- so it isn't usable in this app's realtime pipeline and isn't
  offered as an option.

  **Known limitation: a tight, easy-to-hit rate limit.** Confirmed on
  Fonada's own docs: "10 requests per minute per user by default, shared by
  `/chunks`, `/stream` and `/ws`... each WebSocket utterance counts as one
  request" -- and this app sends one TTS request per *sentence*, not per
  turn (that's what makes the LLM->TTS pipelining fast). A single verbose
  multi-sentence reply can burn 4-8 of that 10/minute budget by itself, so
  hitting the cap after just 2-3 real conversation turns is expected, not a
  bug -- confirmed live (2026-11-05): a real multi-turn session hit
  `{"type":"error","message":"Rate limit exceeded. You can make 10 requests
  per minute."}` on turn 3. `fonada_tts_receiver()` surfaces this cleanly as
  a turn-ending error (same as any other TTS failure), it doesn't crash or
  hang -- but there's currently no retry/backoff or automatic fallback to
  another provider when it happens. Fonada's docs suggest waiting ~5s and
  retrying on a 429; this isn't implemented.

## How Gemini Live mode works

No client-side VAD at all here -- Gemini's own server-side VAD handles
turn-taking and barge-in, which is a big part of why it's faster:

1. Browser opens a WebSocket to `/ws/live` on our backend, which relays to
   Gemini Live's own WebSocket (`google-genai` SDK, `gemini-3.8-live`).
2. On `{"type": "ready"}`, the browser starts continuous mic capture via an
   `AudioWorklet` (`live-worklet.js`), resamples to 16kHz mono PCM in
   `live.js`, and streams it to the backend as raw binary WebSocket frames
   -- continuously, including silence, since Gemini's VAD needs an unbroken
   stream to detect speech boundaries (confirmed directly: a test that
   stopped sending after one utterance, with no trailing silence, got no
   response at all -- Gemini never saw a "pause," just a stalled stream).
3. The backend forwards audio to Gemini, forwards Gemini's streamed 24kHz
   PCM response straight back as binary frames, and sends JSON control
   frames alongside: `transcript` (what you said), `transcript_partial`
   (the reply, as it's generated), `interrupted` (barge-in happened --
   clears the playback queue), and `turn_metrics` (cost/latency for that
   turn, computed from Gemini's real per-turn `usageMetadata`).
4. The browser plays incoming audio chunks back-to-back via the Web Audio
   API (`AudioBufferSourceNode`, scheduled sequentially) -- no `<audio>`
   element, since chunks need gapless, low-latency playback.

This mode has no provider choice (it's Gemini-only, by definition -- there's
no equivalent Sarvam product) and no separate STT/LLM/TTS metrics, just one
unified `live` stage per turn.

### Session strategy: continuous vs. fresh-per-turn

Gemini Live's own session re-bills its *entire* accumulated audio history
-- including its own prior spoken replies -- on every turn (confirmed
directly: audio-input tokens grew 5.8x over a real 6-turn call). The
"Session strategy" selector in the Conversation Bot setup offers a fix for
that, built and verified after the fact:

- **Continuous** (default) -- one Gemini Live session for the whole call.
  Fastest (~230ms measured), but cost compounds with conversation length.
- **Fresh session per turn** -- the backend closes and reopens the Gemini
  Live session after every turn, carrying conversation history forward as
  **text** (via `system_instruction`, using Gemini's own free transcription
  feature) instead of relying on the session's own audio memory. ~31%
  cheaper on a real 6-turn call, at the cost of a ~900ms-1.5s reconnect
  between turns (still roughly 3x faster than Pipeline mode's ~3-4s turns).

**A real failure mode found and fixed while testing this**: if you start
talking again *during* that reconnect gap, the audio arriving in that
window used to be dropped outright -- not clipped, the whole utterance
silently lost, no error shown. Confirmed directly with worst-case timing
(sending the next utterance immediately, with no gap at all) before the
fix: the bot simply never responded to the 3rd turn, forever. Fixed by
buffering audio that arrives while the new session is still connecting,
then flushing it the instant the session comes up (`main.py`,
`pending_buffer` in the `/ws/live` handler) -- re-tested with the same
worst-case timing afterward and all turns completed.

## Where the time and money actually go

Measured 2026-11-05 on real call audio and replayed real turns. Samples are
small (7 turns per row end to end), the test ran from a laptop on a corporate
network with no telephony, and trailing silence was digital, not room noise --
trust the size of each gain more than the exact millisecond.

**What the report numbers mean.** `total_latency_ms` starts at Sarvam's
`vad.speech_end`, not when the person actually stopped talking, so it hides the
silence wait. `llm.latency_ms` is full generation time, not time to first token,
and `tts.latency_ms` counts from when the LLM finished, not from when TTS got
the text. Read as a TTS speed, it flatters a provider -- that's how Fonada was
wrongly called faster than Bulbul here.

| True end of speech to first audible voice (p50) | ms |
|---|---|
| Before these changes: Gemini + Fonada | 3,055 |
| Now: Gemini + Fonada | 1,812 |
| Now: Gemini + Bulbul | 1,589 |
| Now: Gemma 4 + Fonada | 1,270 |
| Now: Gemma 4 + Bulbul | 1,027 |

The "before" row came from a standalone script, the rest through the real app.

What changed, all in `/ws/pipeline-stream`:

- **`silence_duration_ms` is now set** (`SARVAM_STT_SILENCE_MS`, default 300).
  Unset, the final transcript came ~1,056ms after speech ended; at 350ms,
  ~438ms; at 250ms, ~326ms; at 150ms, ~227ms. The cost is cutting people off
  mid-pause: 0/14 real utterances split when unset, 1/14 at 250-350ms, 3/14 at
  150ms. Transcripts were otherwise unchanged in the samples compared.
- **The TTS socket opens alongside the LLM**, not before it. It used to add
  ~150-780ms in front of every LLM call, counted in the reports as LLM time.
- **Opening silence is trimmed** from each turn's first audio (~120-140ms on
  Bulbul). It doesn't help Fonada: its first bytes are mostly silence and real
  voice follows ~700ms after the sentence is sent, against ~280ms for Bulbul.
- **The mic is only sent while someone is talking** (Sarvam STT only, on by
  default, checkbox in the UI). Sarvam bills all audio it receives, confirmed
  via `session.end.audio_duration_s`: 3.5s sent billed 3.5s, whether the session
  lasted 3.8s or 28.8s. So silence and the bot's own speech were being paid for.
  Simulated on 30 recordings: 35% of audio sent, 0.5% of speech-like chunks
  missed. Tested through the app with a 68s gap and keepalives. STT cost in
  reports is now based on audio actually sent, so it is higher than before for
  the same call -- that's the old number being corrected, not a price rise.
- **Gemma 4 31B is an LLM option**, on Sarvam's `/v2/chat/completions` (`/v1`
  rejects it). On the real prompt it behaved much like Gemini: same facts, and
  it declined the weather question Gemini made an answer up for. Costs ~₹0.011
  per turn against Gemini's ~₹0.0114, with replies ~25% shorter on the same
  turns (84 vs 112 characters). First text p50 206ms, p90 852ms, p99 1,723ms.
  Weaknesses: it repeatedly writes "मैं ... कॉल किया है" (should be "मैंने") when
  asked who's calling, and without `GEMMA_SCRIPT_RULE` it wrote the customer's
  name partly in Thai letters on the opening turn (2/2 greetings; 0/11 with the
  rule). Bursts hit 429 (retry-after 19s), so Gemini takes over the turn on a
  429, a stall past `GEMMA_FIRST_TEXT_TIMEOUT_S` (default 2s), or an empty reply,
  and the report names whichever model really answered. On that turn voice can
  take ~3.5s. Both the forced stall and a real 429 were tested through the app.
- **Fonada errors no longer end the call.** It accepts the socket even for a bad
  key and reports the problem in its first frame, which was being discarded. Any
  connection problem killed the whole call with no message, logged misleadingly
  as an STT disconnect. Fonada and Speechify also can't silently fall through to
  Sarvam's TTS any more.

Tried and ruled out, all with interleaved calls: Gemini's Priority tier (868ms vs
820ms standard, and 75-100% dearer), `thinkingBudget`/`thinkingLevel` (no change;
this model reported 0 thinking tokens), connection reuse for Gemini (under
100ms), Gemini 3.5 Flash-Lite (996ms, pricier), Gemini 2.5 Flash (975ms), GLM-5.3
Flash and DeepSeek V4.1 Flash (slower or erratic), Gemini 2.5 Flash-Lite (404 for
new users), MiMo V2.6 Flash (beta access needed).

Roughly 300ms of Gemini's ~800ms is outside the model: TCP to Google is 7-15ms,
but a request doing no AI work (`countTokens`) still takes ~284ms. Vertex AI in
`asia-south1` could shorten that but is untested, and 3.1 Flash-Lite appears to
be global-only there.

Speculative execution adds little now: it starts at `speech_end`, about 100ms
before `transcript.final`, whichever LLM is used. A wrong guess still runs its
whole LLM and TTS reply in the background, a cost no report shows, and on Fonada
each one spends part of the 10 requests/minute.

## Sounding more human (three opt-in toggles, Realtime streaming only)

Added 2026-11-12 from a real call recording, which a model listened to and
reported on with timestamps: the bot hard-cut mid-sentence on every barge-in,
read a dictated number back digit by digit in formal Hindi ("सात पाँच ... शून्य")
after the caller had said it in English, and spoke perfectly formal Hindi
throughout.

- **Natural interruptions** (`pipeline-stream.js`, `interruptBotPlayback()`).
  On a barge-in, audio already buffered keeps playing for 450ms while volume
  ramps to 15% and `playbackRate` to 0.9, which drops pitch and pace about 10%,
  then it stops. Both barge-in triggers (local mic level and STT `speech_start`)
  go through this one function. The backend still stops TTS at once; only
  already-received audio is used. The call recording gets the faded,
  trimmed audio, matching what was heard. Verified by rendering the exact
  automation (volume 0.35 to 0.05 over the trail, 200Hz to ~185Hz, silent
  after) and by driving the real module with a fake socket. Not yet tried by
  ear with a live microphone.
- **Speak numbers in English** and **Casual speech** (`backend/speech_style.py`,
  applied in `send_sentence_to_tts()` and the non-streaming fallback). Only the
  text sent to TTS changes; the transcript and conversation history keep the
  LLM's own text, so the model never starts copying its own imperfections.
  Numbers follow how the caller dictated theirs: 10 digits in 3-2-3-2 groups
  with "double"/"triple" ("seven five two, nine eight, double six eight, five
  zero"), "twenty percent", lakh/crore for amounts. Hindi digit words written
  by the LLM are converted too. Dates become one English phrase, month
  included and no comma before the year: "31 दिसंबर, 2026", "31/12/2026" and
  "31-12-2026" all become "thirty-first December twenty twenty-six". An
  earlier version kept the Hindi month ("thirty-first दिसंबर, twenty
  twenty-six"), and Bulbul sometimes inserted made-up syllables after it. That
  happened once in a real call ("December ya the late's twenty twenty-six")
  and in 1 of 10 streaming re-takes; the all-English form had 0 of 10.
  Casual speech contracts some "रहा/रही/रहे है" to "रा/री/रे है" (about half of
  eligible spots, so it varies), swaps formal words ("कृपया" to "प्लीज़",
  "धन्यवाद" to "थैंक यू", "शून्य" to "ज़ीरो"), and now and then opens a later
  sentence with "तो" or "और हाँ". That opener is rationed: at most once every
  4 turns, never on short lines or goodbyes ("आपका दिन अच्छा रहे"), and
  never when the sentence already starts with "तो"/"जी"/"हाँ". That works out
  to about 1 per 13-turn call. Without the rationing it piled up in a real call.
  If the caller asks for numbers in Hindi ("हिंदी में बताना"), English numbers
  switch off for the rest of the call and "शून्य" stays. Asking for English
  ("इंग्लिश में बोलिए") switches them back on, but a complaint like "आपने
  इंग्लिश में ही बोला" doesn't. A bare 5-digit number is read digit by digit
  ("लिखिए 75298" is half a phone number); amounts need a unit or commas.

Checked by synthesising test sentences on Bulbul (Shubh, Simran), Fonada,
Gnani and Speechify and having Gemini 3.8 Flash listen: English-word numbers
were spoken in English on all of them, and the contraction was heard as "ri",
not "rahi", on all five, with high confidence. Raw digits on Fonada came out
garbled ("सेपिन देन नीर...", rated 1/5); the English spelling fixed it. Through
the real app, the same dictated number came back "सात पाँच ... शून्य" with the
options off and "seven five two nine eight double six eight five zero" with
them on. TTS cost is counted on the characters actually sent, so spelled-out
numbers cost a little more.

## Phone calls (Call Phone button)

**Quick start: `bash run.sh`** does everything below (Asterisk, firewall, prints the phone-app
settings, starts the page and opens it).

Pick Realtime streaming, then "A phone call", and the Start button becomes **Call Phone**.
The server rings the phone through Asterisk and runs the same realtime pipeline on the
call, so every setting on the page applies. Set up the phone app first:
`docs/asterisk-setup.md` section 2b (run `setup_softphone.sh`, open the ports, add the
account in Zoiper or Linphone, keep the app open on screen).

How it works: `backend/phone_bridge.py` places the call (Asterisk AMI), receives the call's
audio (AudioSocket, 8 kHz) and connects to `/ws/pipeline-stream` exactly as the browser does.
`backend/phone_audio.py` does for the phone what `pipeline-stream.js` does for the browser,
with the same numbers: mic gate, interruption detection (loud for 0.3 s), trail-off, the
"heard" report, fillers, headset voice, ambience. `frontend/phone-call.js` is the page's end.

- The call opens with the person's "hello"; if they say nothing for 1.5 s the bot opens the
  conversation itself (`PHONE_AUTO_HELLO_AFTER_S`, `PHONE_AUTO_HELLO_TEXT`).
- Not supported on calls yet: Speechify (MP3) voices and Gemini Live.
- Settings are read from the environment / the project `.env` (`AMI_SECRET` etc.).
  `PHONE_BARGE_IN_DBFS` and `PHONE_PLAYBACK_LAG_S` (default 0.25 s, subtracted from "heard")
  may need tuning for a real line.
- The call recording (caller left, bot right, no fillers or ambience) is served by
  `/api/phone/recording/<id>` and downloaded by the page's audio button.

Tested with a scratch Asterisk 18.10 and a scripted phone, real Sarvam, Gemma and Bulbul:
dial, ring, answer, two-turn conversation, opening hello for a silent caller, interruption
with the heard-history fix (voice stopped 0.55-0.73 s after the caller began), hang-up from
either side, Stop while ringing, unreachable phone (error in 2 s), fillers, ambience (-34 dBFS
steady), and the real page's Call button end to end. Not yet tried with a real phone or over Wi-Fi.

### Incoming calls (someone calls the bot)

The server also answers calls that arrive by themselves, which is how a SIP trunk from a carrier
(Ozonetel) works. It starts listening when the server starts (turn off with `PHONE_ACCEPT_INCOMING=0`).

- **Try it:** `bash run.sh`, then dial **700** in the phone app. The bot answers; say "hello".
  (`setup_softphone.sh` adds the extension and the AMI `user` permission; it is safe to re-run.)
- **What it says:** the prompt and options saved by the page's **"Use these settings for incoming
  calls"** button (Phone call mode). Without a saved profile it uses `prompts/bata-birthday-dhinchak-pooja.txt`
  with Sarvam STT/TTS and Gemma 4. The profile file is `backend/incoming_profile.json`.
- **Per-call details:** `{{name}}`, `{{callerno}}`, `{{did}}`, `{{ucid}}`, `{{account}}`, `{{uui}}`,
  `{{callername}}` in the prompt are replaced from the call. A carrier's `X-CALLERNO`, `X-UCID`, `X-DID`,
  `X-ACCOUNT` and `X-UUI` SIP headers are read; `{{name}}` comes only from the UUI (JSON `{"name": ...}`
  or `name=...`), never from the SIP display name. Missing values become empty.
- **Record of calls:** each finished call is appended to `call_logs/incoming_calls.jsonl` (who, turns,
  cost, call-back notes if that option is on) with its recording as `call_logs/<id>.wav`. Both are
  ignored by git (customer data).
- **Limits:** `PHONE_MAX_INCOMING` calls at once (default 3); `PHONE_MAX_CALL_SECONDS` (default 900)
  ends a call that runs too long. The bot cannot yet end a call itself (it waits for the caller to hang up).
- **Setting:** the server connects to its own pipeline on its own port: set `PORT` (or
  `PHONE_SELF_PORT`) if you do not run it on 8000. `run.sh` does this for you.

How it works: the dialplan context `[voicebot-in]` answers, sends the AMI a `VoicebotCall` event with
the caller's details, then opens AudioSocket to the voicebot, which matches the two by call ID.

Tested with a scratch Asterisk 18 and a scripted caller (real Sarvam, Gemma, Bulbul): a call with
Ozonetel-style headers (greeted by name from the UUI), a call with no headers and a silent caller,
and a busy caller with callback booking (note: call back 18:00). Not yet tried with the iPhone dialling 700
or with a real carrier.

## What counts as "heard" after an interruption (fixed 2026-11-13)

**The bug (real call, report 26).** The bot opened with a 28 s, 7-sentence
monologue. The caller heard 3 sentences, said "शानदार व्यू है। थैंक यू।", and the
bot answered "glad you liked the surprise... shall I send the offer details?" as
if the surprise and the offer had been heard. Reproduced against the real
backend: the server had finished the whole reply and saved it as said 7.4 s
after the caller spoke, with 6.8 s played.

**Cause.** "Heard" was measured as what the server had *delivered* to the
browser. Bulbul synthesises about 4.7x faster than real time (28.1 s of audio
delivered in ~6 s), so by the time anyone interrupts, a long reply is already
fully "delivered" and had already been saved. The playback-side stop worked;
only the memory was wrong. A second gap: only the local mic-level trigger told
the server about a barge-in; one caught by the STT's own `speech_start` stopped
the audio but left the server's history untouched.

**Fix.**
- The browser keeps a log of every chunk scheduled for the current reply
  (`replyEntries`) and, at a barge-in, reports `heard: {played_samples}`
  (`computeHeardReport()` in `pipeline-stream.js`). For `<audio>` voices
  (Speechify, Gemini TTS) it reports `{sentences, fraction}` instead. The
  trail-off words count as heard. Both triggers go through one function,
  `reportBargeIn()`, and nothing is sent unless the bot was actually speaking.
- The server counts audio delivered per sentence (`note_audio()`), maps the
  report to a sentence and word (`_locate_played()`, `_cut_point()`), and
  keeps only that part as the assistant's reply plus the `[INTERRUPTED HERE]`
  note. The note now also lists what the bot was about to say, which the caller
  did not hear (`_interrupted_reply()`).
- The report usually arrives *after* the turn already saved its reply, so the
  saved entry is rewritten (`_revise_committed_history()`). The log shows both
  steps: "history <- assistant (full)" then "history now keeps N of M chars".
- Without a report (an old page), it falls back to the old delivered-based
  behaviour.

**Checked.** Same call replayed against the real backend, interrupted at 6.8 s:
history kept 120 of 450 characters (the 3 sentences heard), and the next reply
said "आपका स्वागत है! हमारी तरफ से आपके लिए एक छोटा सा सरप्राइज है, जिसमें आपको
अगली शॉपिंग पर बीस प्रतिशत की छूट मिलेगी...", delivering the unheard surprise
and offer. Also checked: an interruption before the turn had finished, a call
with no interruption (unchanged), and the browser-side measurement on both
triggers (3.03 s played after 3 s; +0.43 s with natural interruptions; no
report when the bot was idle; a fresh log per turn; Speechify 1 sentence + 0.37).
Gemma 4 followed the note correctly in 5 of 5 runs with the real prompt.

**Limits.** The cut inside the last sentence is estimated by proportion of
words, rounded down, so it can be a word or two off. Gnani and Fonada use the
same accounting but were not run live. The Speechify path under-reports a little
(file start-up delay). A first reply that reads the whole script in one go makes
this matter most; the default prompt asks for one or two short sentences.

## Headset voice (opt-in, Realtime streaming)

Makes the bot sound like an agent on a call-centre headset instead of a
studio recording (`frontend/voice-tone.js`, generated by
`backend/generate_voice_tone.py`). Each preset is high-pass, then low-pass,
then a mid-range bump, then soft tanh saturation, then make-up gain matched
so the loudness stays the same (all within 0.2 dB of the original):

| Preset | Band | Mid bump | Grit |
|---|---|---|---|
| Light, `headset` (default) | 180-4,200 Hz | +2 dB at 2 kHz | light |
| Medium, `call-centre` | 300-3,400 Hz, the phone band | +3 dB at 1.7 kHz | some |
| Strong, `old-phone` | 400-2,900 Hz | +5 dB at 1.5 kHz | more |

Raw PCM voices (Sarvam, Gnani, Fonada) are filtered in `playChunk()`, so
the downloaded call recording gets the same sound. Filter state carries
across chunks, and chunked output equals one-shot output exactly.
Speechify, the Gemini TTS fallback and the filler clips are routed through
the same coefficients as a Web Audio chain. Volume and trail-off then use
the chain's gain, since browsers differ on whether `element.volume` still
applies.

The browser output matched the Python design to 6 decimal places on a test
signal. Gemini 3.8 Flash compared the presets on a real Bulbul sentence:

| Preset | Muffle (out of 5) | Headset realism (out of 5) | Every word clear? | Notes |
|---|---|---|---|---|
| Light | 2.5 | 4 | yes | its pick for "a little muffled" |
| Medium | 3 | 4.5 | yes | |
| Strong | 3.5 | 3 | yes | harsh, walkie-talkie-like |

Samples are in `docs/voice-tone-samples/`.

## Waiting for the rest of a phone number (2026-11-13)

**The problem (call report 27).** `silence_duration_ms=300` ends a turn at
any 0.3 s pause, and people pause between groups when they dictate a number.
The bot answered after "हां लिखिए 75298", again after the next group, and read
back a wrong number while the caller was still talking. A live test showed a
second form: the turn ended on "हां लिखिए।" alone, before any digits.

**The fix** (Sarvam STT path, `stt_to_turns()`):
- When what the caller said ends in an unfinished number, the turn is held
  for `NUMBER_HOLD_S` (2 s). Unfinished means 2-9 trailing digits, counting
  digits, Hindi and English digit words, and "डबल"/"ट्रिपल"
  (`_trailing_digit_count`).
- A hold needs the talk to be about a number: नंबर, लिखिए, नोट, फ़ोन and
  similar, in the caller's words or the bot's last reply.
- An intro like "हां लिखिए।" with no digits yet is also held, but only when
  the bot's last reply was about the number. So "…नोट कर लीजिए" as a request
  still gets an immediate answer.
- If the caller carries on, the pieces are joined into one turn. 10 digits
  answer at once. If they stop, the bot answers after the 2 s.
- Speculative execution is skipped while a number is unfinished.
- Years ("31 दिसंबर 2026") and "भेज दो" are not held.
- At most 4 holds per turn. The STT cost of the pieces is summed.

**Checked live** (real Sarvam STT, Gemma 4, Bulbul):
- "हां लिखिए 75298", a 1 s pause, then "66850": Sarvam split it into 4
  pieces, which became one turn, and the bot read back 7529866850 (2 of 2).
- Stopping after 5 digits: the bot waited ~2 s, then asked for the rest
  (2 of 2).
- 12 unit cases taken from the real transcripts, with no false holds.

**Found while testing: punctuation-only sentences.** Gemma answered
"75298... आगे का नंबर बता दीजिए।". The splitter cut at every ".", so it sent "."
as a sentence. Sarvam TTS rejects text with no letters ("Text must contain at
least one character from the allowed languages"), and that error ended the
whole reply. Punctuation-only fragments are now merged into the previous
sentence (`_has_speakable_text`), and nothing unspeakable is sent or counted.

## Numbers and casual speech: update (2026-11-13)

**Numbers: the prompt asks for digits, and the code decides the language.**
Asking the LLM for English number words does not work. With "Speak digits in
english" in the prompt, Gemma wrote Hindi number words in 12 of 12 replies
("बीस प्रतिशत", "दो हजार छब्बीस"), and those slipped past the digit rules.
`prompts/bata-birthday-dhinchak-pooja.txt` asks for digits instead, and Gemma wrote
digits in 16 of 16 replies. The code then turns them into English (dates, %,
phone numbers) or, once the caller asks for Hindi, passes them through
untouched.

Bulbul reads raw digits correctly in Hindi, checked by a model listening:
7529866850 digit by digit, 20% as "बीस परसेंट", the date in full. Spaced-out
digits sounded worse. As a safety net, `_hindi_number_phrases()` converts
Hindi number words to digits, but only when the words are clearly a number:
- a multiplier is present (सौ, हज़ार, लाख, करोड़), or
- the number is 11 or more, or
- a unit or month follows.

So "एक छोटा सा", "भेज दो" and "दो तीन दिन" stay as words. Large amounts get
Indian commas, so "एक लाख पचास हज़ार" is read as "one lakh fifty thousand",
not as dictated digits.

**Casual speech.**
- Contractions are now joined onto the verb ("बोल रही हूँ" -> "बोलरी हूँ"). A
  listener rated it as natural as "बोल री", and both above the full form.
  They apply 70% of the time, up from 50%.
- New everyday swaps:
  - जन्मदिन की शुभकामनाएँ / बधाई -> हैप्पी बर्थडे
  - जन्मदिन -> बर्थडे; खरीदारी -> शॉपिंग; संदेश -> मैसेज; उपहार -> गिफ्ट
  - भुगतान -> पेमेंट; ग्राहक -> कस्टमर; समस्या -> प्रॉब्लम; प्रतीक्षा -> वेट
  - प्रस्ताव -> ऑफर; क्षमा/माफ़ कीजिए -> सॉरी; बहुत-बहुत धन्यवाद -> थैंक यू सो मच
  - शुभ हो / शुभ रहे -> अच्छा रहे; यह/वह -> ये/वो
- Only same-gender noun swaps, so verb agreement stays right. छूट ->
  डिस्काउंट is left out because it would need "मिलेगा" instead of "मिलेगी".
- Two boundary bugs fixed. Swaps used to match inside words ("मान्य" turned
  "सामान्य" into "सावैलिड"). Word ends treated the danda "।" as a letter, so
  a word right before "।" (such as "शुभ रहे।" or "दिसंबर।") was missed.

## Background ambience (opt-in, Pipeline mode)

A subtle office / call-centre background that plays from the start of the
call to the end, under the bot's voice (`frontend/ambience.js`). Three loops,
picked on the setup page, plus a volume slider that also works mid-call:
`quiet-office`, `call-centre` (default) and `busy-floor`.

The loops are made, not downloaded, by `backend/generate_ambience.py` (run by
hand; output in `frontend/ambience/`, 90 s each, 16 kHz mono):
- **Room tone:** pink noise low-passed like air-conditioning, plus a faint
  50/100 Hz mains hum.
- **Colleagues:** 28 call-centre lines spoken by 8 Bulbul v4 voices. A dense
  bed of time-reversed, speed-shifted copies gives the rhythm of talk with no
  words. A few forward lines sit on top, low-passed to ~1.4 kHz and given
  reverb, so the room has movement.
- **Keyboards and a distant phone:** filtered clicks at typing speed, and a
  faint 400+450 Hz ring.

The loop's last 3 s are cross-faded into its start, and each call starts at
a random point in it.

Gemini 3.8 Flash listened to each mix with a bot sentence on top. The first
version had intelligible sentences in the two quieter mixes and an audible
45 s repeat. After the reversed-speech bed and 90 s loops, it heard no words
in any mix and no seam, and rated realism 3.5-4.5/5. Levels were then
lowered by 2-4 dB on its advice, to -45 to -51 dBFS. On laptop speakers that
turned out to be inaudible (flagged 2026-11-12), so the files are now stored
21.4 dB louder: -29.2 / -26.9 / -24.0 dBFS RMS, keeping their relative levels.
The page's 0-100 level slider maps to -40 to +12 dB of gain, with a limiter
after it. Measured on the call-centre loop: level 65 (the default) gives
-30.4 dBFS, 15 dB above the old level. Level 85 gives -20 dBFS. Level 100
gives -12.3 dBFS, about as loud as Bulbul's speech (~-14 dBFS), with peaks
held at -1.5 dBFS.

It has its own AudioContext, so barge-in, fillers and `isBotSpeaking()`
never see it, and it is not in the exported call recording.

**Ducking (2026-11-13).** Through laptop speakers the mic hears the ambience,
and it is made of distant voices. Sarvam's voice detector then never heard the
0.3 s of silence that ends the caller's turn, so turns didn't end. Now the
ambience drops by 24 dB the moment the caller talks: local mic level, the STT's
`speech_start`, or a barge-in. It stays down until the bot's reply starts, comes
back up over ~0.35 s, and restores after 8 s if no reply comes. Checked by
driving the real modules with a fake socket. Not tested with a real mic and
speakers. A real phone deployment needs none of this: there the ambience would
be mixed into the bot's outgoing audio and never reach the caller's mic. Through laptop
speakers the mic can pick it up; echo cancellation should remove it, but if
the mic gate stays open or barge-in misfires, lower it or use headphones.

## Cost model

See `backend/costs.py` for the exact rates and formulas. Sarvam/Gemini rates
pulled from https://docs.sarvam.ai/api/getting-started/pricing and
https://ai.google.dev/gemini-api/docs/pricing as of 2026-10-27 (pay-as-you-go
tier); Deepgram/Groq rates checked 2026-10-30 (sources below). These change
-- if a cost number looks off, check the source pages first.

| Stage | Billed by | Rate |
|---|---|---|
| STT (Saaras) | all audio sent, including silence | ₹0.49/minute |
| STT (Deepgram Nova-3 Multilingual) | audio duration | ₹0.874/minute (deepgram.com/pricing) |
| STT (Gnani Prisma) | audio duration | ₹0.45/minute (₹27/hour, Gnani's own pricing page -- cheapest of the three, confirmed live) |
| TTS (Sarvam Bulbul v4 Flash) | input characters | ₹1.00/1,000 chars (50% off promo until 2026-11-12; ₹2.00 after) |
| TTS (Gemini 3.8 Flash-Lite TTS) | input text tokens + output audio tokens (25 tok/sec of audio) | ₹47.50/1M in, ₹570/1M out (USD converted at ~₹95/USD; both double 2027-01-01 per Google's schedule) |
| TTS (Gnani Timbre v2.5) | input characters | ₹2.70/1,000 chars (₹27/10,000 chars, Gnani's own pricing page -- pricier than Sarvam right now, no announced future change) |
| TTS (Speechify simba-3.5) | input characters | ₹0.95/1,000 chars ($10/1M chars, USD converted at ~₹95/USD; doubles to ₹1.90/1,000 chars on 2026-11-21 per Speechify's own pricing page) |
| TTS (Fonada Klone V2 Flash) | input characters | ₹0.60/1,000 chars (₹6/10,000 chars, fonadalabs.ai's own pricing page -- cheapest of all five TTS options here, flat, no announced future change) |
| LLM (Sarvam 105B Chat) | tokens | ₹15/1M in, ₹60/1M out |
| LLM (Gemini 3.1 Flash-Lite) | tokens | ~₹23.75/1M in, ~₹142.50/1M out (USD converted at ~₹95/USD) |
| LLM (Gemma 4 31B via Sarvam) | tokens | ₹35/1M in (₹10 cached), ₹90/1M out |
| LLM (Groq Llama 4 Maverick) | tokens | ~₹47.50/1M in, ~₹73.15/1M out -- **last published rate; deprecated on Groq as of 2026-03-09** |
| LLM (Groq Llama 3.1 8B) | tokens | ~₹4.75/1M in, ~₹7.60/1M out -- **last published rate; now Enterprise/"Contact Sales" pricing on Groq** |
| LLM (Gnani Evon v3.3) | n/a | ₹0 -- self-hosted open weights, no metered API; real cost is your own GPU time |
| LLM (Cerebras gpt-oss-120b) | tokens | ~₹33.25/1M in, ~₹71.25/1M out ($0.35/$0.75 per 1M, Cerebras's own pricing page, checked 2026-11-03) |
| LLM (Cerebras qwen-3.8-27b) | tokens | ~₹94.05/1M in, ~₹141.55/1M out ($0.99/$1.49 per 1M, Cerebras's own pricing page, checked 2026-11-03) |
| Gemini Live (`gemini-3.8-live`) | input text + input audio + output audio + "thinking" tokens, all separate rates | ~₹71.25/1M in-text, ~₹285/1M in-audio, ~₹1,140/1M out-audio (USD converted at ~₹95/USD) |

Both TTS providers' rate cutovers are **code-enforced**, not just documented --
`costs.py`'s `_sarvam_tts_rate_per_1k_chars_inr()` and
`_gemini_tts_rates_per_1m_usd()` check `date.today()` and switch
automatically, so costs stay correct on and after each cutover without
needing a manual edit:

| Use case | Provider | Now | After cutover |
|---|---|---|---|
| Conversational turn (~107 chars, ~6.08s audio) | Sarvam Bulbul | ₹0.107 | ₹0.214 (2026-11-12) |
| Conversational turn (~107 chars, ~6.08s audio) | Gemini TTS | ₹0.0881 | ₹0.1762 (2027-01-01) |
| Announcement script (546 chars, real measured) | Sarvam Bulbul | ₹0.546 | ₹1.092 (2026-11-12) |
| Announcement script (546 chars, real measured) | Gemini TTS | ₹0.5085 | ₹1.0171 (2027-01-01) |

Both providers simply double at their cutover -- Sarvam's is the near-term
one to watch (2 weeks out as of this writing), Gemini's is further off.

**Measured head-to-head, TTS only** (identical 36-character Hindi text, both
providers, 2026-10-27): Sarvam TTS cost ₹0.036 and took 966ms; Gemini TTS
cost ₹0.047 (31% more) and took 3,496ms (3.6x slower). Gemini TTS is the
pricier, slower option right now -- the selector exists so you can verify
this yourself as pricing/models shift, not because Gemini currently wins on
either axis. `gemini-3.8-flash-lite-tts` is already the cheapest of
Gemini's TTS tiers; there's no cheaper Gemini option to switch to.

**Gemini Live, measured against the real API:** input audio tokenizes far
more expensively than the commonly-quoted "25 tokens/sec" heuristic would
predict -- 1.28s of input audio cost 252 tokens in testing, not the ~32 a
naive duration-based estimate gives. There's also an undocumented
`thoughts_token_count` billed on top of the audible response (billed here
at the text-output rate as a best guess -- unconfirmed against a real
invoice). Real measured cost for one test turn: ₹0.195, roughly 2x what the
duration-based heuristic estimates. Always read `costs.live_cost_inr()`
from the turn's actual `usageMetadata`, never estimate from audio duration.

## Known gaps / things to verify yourself

- **Fixed: streaming playback could get permanently stuck on "Bot is
  speaking…".** `playChunk()` (both `pipeline-stream.js` and `live.js`)
  creates its `AudioContext` lazily inside a WebSocket message handler --
  outside the direct call stack of the "Start Conversation" click -- so some
  browsers hand it back in a `suspended` state under autoplay policy. A
  suspended context's clock never advances: scheduled sources never actually
  play, and `onended` never fires, so the status never flips back to
  "Listening" even though every other part of the turn (transcript, cost,
  latency) completed normally. Fixed by resuming the context before
  scheduling each chunk (a no-op if it's already running). Found via real
  browser + speaker testing with Gnani's streaming TTS -- not Gnani-specific,
  the same lazy-creation pattern existed for Sarvam and Gemini Live too, it
  just hadn't been exercised with real audio hardware before.
- **Fixed: a realtime streaming session could get stuck showing "Listening…"
  forever, with no error, even when the mic had stopped working.**
  `browser_to_stt()`'s `websocket.receive_bytes()` had no timeout -- if the
  browser ever stopped sending audio (a hardware mute that fully cuts the
  track rather than sending silent samples, mic permission revoked
  mid-call, a backgrounded/throttled tab), this just blocked forever.
  Since `asyncio.gather()` waits for *both* coroutines, `stt_to_turns()`
  being idle too meant the whole session hung with nothing visible to the
  user. Confirmed live with a test that opens a session and sends zero
  audio, exactly simulating a dead mic: previously hung indefinitely; now
  fires a clear error at 45s sharp and closes cleanly. Also confirmed the
  fix does *not* false-trigger on a real mic that's just picking up silence
  continuously (tested 60s of continuous silent frames, no error). 45s was
  chosen because a working mic keeps delivering frames every ~100ms even
  during silence, so that long with literally nothing arriving is a
  reliable "this isn't just a quiet user" signal. Paired with a client-side
  fix: `setupMicCapture()` (both `pipeline-stream.js` and `live.js`) now
  listens for the mic track's `onended` event, so a track the browser
  itself ends (permission revoked, device unplugged) surfaces immediately
  instead of waiting for the 45s backend timeout.
- **Fixed: `total_latency_ms` grew every turn in a Gnani-STT session, even
  though every individual stage's own latency stayed normal.** Found by
  reading a real downloaded Excel call report: one 6-turn call reported
  1.5s / 14.3s / 30.4s / 44.3s / 58.0s / 69.1s for the TOTAL column,
  monotonically growing, while STT/LLM/TTS each stayed in the normal
  200-450ms range the whole time. Cause: `stt_to_turns()`'s Gnani branch
  only set `turn_state["speech_end_t"]` the *first* time it was `None` --
  fine for turn 1, but since Gnani's `processing` event doesn't reliably
  fire (see above) and nothing ever reset it back to `None`, every later
  turn reused turn 1's stale timestamp as its own "turn start," so the
  reported total was really "time since turn 1 ended," not "time for this
  turn." Fixed by always recomputing it fresh per turn instead of only
  when unset. Verified with a real 3-turn session after the fix:
  1066ms / 967ms / 970ms -- stable, not growing.
- **Fixed: Gnani streaming TTS cut off after the first sentence on every
  multi-sentence reply.** First suspected to be acoustic feedback (mic
  picking up the bot's own voice through laptop speakers and misreading it
  as a barge-in) -- all three `getUserMedia()` calls were given explicit
  `echoCancellation`/`noiseSuppression`/`autoGainControl` as a mitigation,
  which is harmless and still worth having, but **that wasn't the actual
  cause**: ruled it out directly by analyzing a real downloaded call
  recording, which showed the mic channel at literal digital silence
  (zero, not just quiet) throughout the exact window the bot's audio got
  cut, with no sign of leaked bot audio. The real cause (see the Gnani
  Timbre section above for the full story) was Gnani's realtime TTS not
  actually supporting a second request on an already-used connection
  despite its docs saying it does -- fixed by giving each sentence its own
  connection. Worth remembering as a methodology note, not just a bug fix:
  the first plausible-sounding explanation (echo) fit the symptom well
  enough to be convincing, and would have stayed believed without pulling
  the actual recorded audio and checking it directly.
- **Acoustic feedback is still a real, separate risk worth knowing about**,
  even though it wasn't the cause above. In the realtime streaming modes
  (Pipeline streaming, Gemini Live), the mic stays live continuously,
  including while the bot's own reply is playing out of the speakers. On a
  laptop without headphones, reply audio *can* loop back into the mic, get
  picked up by the STT's VAD as the user starting to talk, and get treated
  as a genuine barge-in -- `stopAllPlayback()` would then correctly (by its
  own logic) cut the reply off partway through. The `echoCancellation`
  constraints above mitigate this but aren't a guaranteed fix. This cannot
  happen in the real telephony deployment: the bot's audio and the caller's
  mic are on physically separate lines (SIP trunk / phone call), with no
  acoustic path between them at all.
- **Fixed: real mic recordings failed STT with a 400.** Browsers send
  `audio/webm;codecs=opus` as the recording's content type; Sarvam's STT
  API has a strict allowlist and rejects anything with a codec parameter
  attached, even though the audio itself was fine (confirmed against the
  live API -- `audio/webm;codecs=opus` → 400 "Invalid file type", bare
  `audio/webm` → 200, same bytes). `sarvam_client.py`'s `transcribe()` now
  strips parameters before sending. Also fixed: STT/chat/TTS errors only
  ever showed `400 Client Error: Bad Request` with no detail -- all three
  now include Sarvam's actual error message, which is what surfaced this
  bug in the first place.
- **Fixed: Live mode only ever answered the first turn.** `session.receive()`
  (the `google-genai` SDK) yields events for exactly one turn and then its
  async generator exhausts -- confirmed directly: a second utterance sent
  after the first `turn_complete` got zero response, forever, while the mic
  and WebSocket both stayed open (matches the symptom exactly: status stuck
  on "listening," recording indicator still live, nothing happening). The
  relay's `gemini_to_browser()` now re-subscribes (`while True: async for
  response in session.receive(): ...`) so every turn for the life of the
  connection gets handled, not just the first. Verified with 3 consecutive
  turns. One residual oddity from this fix worth knowing: latency for the
  first couple of turns after reconnecting sometimes reads suspiciously low
  (sub-2ms) -- likely events that queued up in the gap between the old
  generator exhausting and the new one starting, then arriving in a burst.
  The turn_complete/cost/transcript data itself is solid; the latency
  number specifically may need a different measurement point (e.g. timing
  from the `session.receive()` call itself) if it needs to be precise.
- **Gemini is verified working** (model id `gemini-3.1-flash-lite`, default;
  override with the `GEMINI_MODEL` env var) -- tested live through the full
  STT → Gemini → TTS pipeline. One observed difference worth knowing:
  compared to Sarvam, Gemini was noticeably less consistent about following
  the system prompt's "keep it short, no markdown" instruction in testing --
  it produced a longer reply with `**bold**` formatting and a parenthetical
  aside, which reads badly through TTS. Worth watching for if you use the
  Gemini option for real conversations; may need a firmer system prompt or
  a lower `max_output_tokens`.
- **VAD is a simple energy threshold** (Pipeline mode only), not real speech
  detection -- loud background noise can trigger false starts, and very
  quiet speech can be missed. Fine for a local demo; not production-grade.
  Live mode doesn't have this problem -- Gemini's own VAD is real speech
  detection, not an energy threshold.
- **No persistence** -- sessions and the call report live only in the
  browser tab's memory / the backend's in-memory session dict. Refreshing
  the page or restarting the server loses everything not yet downloaded as
  an Excel report.
- **Gemini Live is verified working end-to-end** (`gemini-3.8-live`,
  confirmed against the live API: connect, stream audio in, receive
  streamed audio + transcripts + usage metadata out, turn_complete signal).
  What's *not* independently verified: real barge-in behavior through this
  app specifically (the `interrupted` message path is implemented per
  Google's documented behavior, but I could only test it via a scripted
  client, not an actual live interruption with real speech) -- try
  talking over the bot once you're on a real mic and see if it cuts off
  cleanly. If it doesn't, `handleLiveControlMessage`'s `interrupted`
  handler in `live.js` is where to look.
- **Browser audio resampling is linear interpolation**, not a proper
  bandlimited resampler -- fine for speech, but don't expect studio
  quality. `AudioWorklet` also requires a reasonably modern browser
  (current Chrome/Firefox/Edge/Safari all support it; very old browsers
  won't).
- **Pipeline "realtime streaming" transport (including the pipelined
  LLM->TTS path) is backend-verified, not yet mic-tested in a real browser.**
  The Sarvam realtime STT protocol, SSE streaming for both LLM providers,
  the streaming TTS WebSocket protocol (including the undocumented
  `send_completion_event` query param and the sentence-by-sentence `final`
  event behavior), and all metrics were confirmed with a live scripted
  WebSocket client across all three provider combinations (Sarvam/Sarvam,
  Gemini LLM + Sarvam TTS, Sarvam LLM + Gemini TTS fallback). The browser
  side (`pipeline-stream.js`'s chunked PCM playback, wired into `app.js`)
  was verified for correct WebSocket handshake and UI dispatch, but not
  actual microphone audio or actually hearing the gapless playback, since
  this was built in a sandboxed environment where mic access is blocked.
  Barge-in here is a client-side approximation (any `speech_start` while the
  bot is talking stops playback) rather than a signal Sarvam sends -- worth
  testing deliberately on a real mic, along with listening for any audible
  gaps between the per-sentence PCM chunks (each sentence's synthesis is a
  separate `text`+`flush` round trip, so a slow sentence could in theory
  create a brief gap before the next one's audio arrives).
- **Deepgram, Groq, Cerebras, and Gnani Evon (the LLM) are wired but entirely
  unverified against real keys** -- none were available while building this
  (no `DEEPGRAM_API_KEY`/`GROQ_API_KEY`/`CEREBRAS_API_KEY` in this
  environment, and Gnani Evon has no hosted endpoint to test against at
  all). **Gnani Prisma (the STT) is the one exception** -- a real key was
  provided and the integration was tested live end-to-end, including through
  a real bug the docs didn't mention (see above). Deepgram/Groq/Cerebras/Evon
  were implemented strictly per each provider's documented API shape
  (`backend/openai_compat_client.py` for Groq/Cerebras/Gnani's
  OpenAI-compatible `/chat/completions`; `backend/main.py`'s `stt_to_turns()`
  for Deepgram's realtime WS message types), with input validation and error
  surfacing (`_llm_provider_error()`, the websocket's `stt_provider` check)
  tested end-to-end so a missing/wrong key fails loudly instead of silently.
  What's *not* tested: an actual Deepgram transcript round-trip, an actual
  Groq/Cerebras/self-hosted-Gnani chat completion, or whether Groq's two
  requested model ids still work on a real pay-as-you-go key today (see the
  Cost model section above -- Groq's own docs say they shouldn't). Cerebras's
  two model ids were cross-checked directly against its self-serve catalog
  (not just marketing copy), so those should be correct for a pay-as-you-go
  key as of 2026-11-03, but the actual API call is still unverified live.
  Try each with a real key before trusting it for anything beyond "the code
  path exists."
- **Speculative LLM+TTS execution (experimental, opt-in checkbox, Sarvam STT
  only)**: starts generating a reply from Sarvam's `transcript.partial` text
  at `vad.speech_end`, instead of waiting for `transcript.final` -- see
  `_SpeculationGate` in `backend/main.py`. **Confirmed live (2026-11-03)** by
  replaying a real recorded user utterance through Sarvam's realtime STT
  endpoint: `transcript.partial` events are real but noisy -- text shrinks,
  resets to `""`, or overshoots past what `transcript.final` eventually
  says, sometimes within the same utterance. Because of that, nothing a
  speculative run produces (audio, bot-text, turn_metrics, the conversation
  history commit) is allowed to leave the gate until the real
  `transcript.final` arrives and matches, confirmed directly with a
  scripted test of `_SpeculationGate` covering: buffering (nothing sent
  before `release()`), ordering under interleaving (a chunk produced *during*
  `release()`'s flush still comes out in order, not ahead of what was
  already buffered), and that an unreleased (mismatched) run truly leaks
  nothing. What's *not* tested: the mismatched-guess fallback path and the
  gate's interaction with the sentence-chunked LLM->TTS pipelining and the
  Gnani-style one-connection-per-sentence pattern, end-to-end, through a
  real browser session (no mic in this environment -- see the Pipeline
  "realtime streaming" transport gap above for the same limitation). Only
  Sarvam is wired up: Deepgram's `interim_results=true` is configured but
  never live-tested at all (see above), and Gnani's realtime STT has
  partials disabled by default, so speculating off either felt like
  building on sand. A wrong guess costs one wasted LLM+TTS API call that
  isn't currently added to the session's cost total (its `turn_metrics`
  message is exactly what the gate blocks from reaching the browser) --
  a real blind spot if you're trying to account for every rupee spent on a
  call with speculation turned on.
- **Local dBFS-based barge-in + heard-text history truncation**: the mic's
  own RMS-to-dBFS level is computed client-side (`pipeline-stream.js`'s
  `dbfsOf()`) on every ~100ms chunk; while the bot is audibly speaking,
  `BARGE_IN_DBFS_THRESHOLD = -35` sustained for `BARGE_IN_SUSTAIN_CHUNKS = 3`
  chunks (~300ms) cuts playback immediately and sends
  `{"type": "client_barge_in"}` to the backend. **Arithmetic sanity-checked**
  (not live-tested, no mic in this environment): silence ≈ -80 dBFS, quiet
  room tone ≈ -46 dBFS, speech-level amplitude ≈ -22 to -10 dBFS -- so -35
  sits in the gap between room noise and real speech, not an arbitrary
  number, but **not tuned against a real mic/room either** -- adjust both
  constants if it's firing on background noise or missing quiet speech.
  Inherits the same residual-echo risk as the STT-provider-VAD barge-in path
  above (echoCancellation helps, doesn't guarantee zero bleed-through on
  bare laptop speakers) -- a false trigger here just drops a sentence the
  user didn't actually interrupt, it never fabricates or corrupts a
  transcript. On the backend, `browser_to_stt()` now reads the WebSocket via
  the raw `websocket.receive()` instead of `receive_bytes()` so it can see
  this control frame on the same socket as the binary audio -- **verified**
  that `main.py` still imports and the running dev server picked up the
  change via `--reload` without error, but the actual receive-both-bytes-
  and-text behavior itself is untested against a real browser. The
  heard-text truncation (`run_llm_and_tts()`'s `turn_progress["sent_sentences"]`
  vs. `tts_state["finals_received"]`) only applies to the streaming-TTS path
  (Sarvam/Gnani) -- an interrupted turn on the Gemini-TTS fallback still
  commits its full reply to history, since that path has no per-sentence
  granularity to truncate at (documented in the code, not silently wrong).
  Also untested: how this interacts with a barge-in landing while a
  speculative run (previous item) is still unconfirmed -- the code registers
  the speculative task's own `barge_in_event` immediately so it stops
  generating sooner, but doesn't currently treat "user kept talking during
  the confirmation window" as a reason to skip releasing a guess that still
  turns out to textually match.
  **Two real bugs found and fixed shortly after this first shipped (2026-11-03),
  from the first real test run** (Gnani STT + Gnani TTS, Gemini LLM --
  birthday-offer script): the user said "thank you" right as the bot said
  "happy birthday," the bot audibly glitched for an instant and then
  **finished its current sentence anyway**, and the next turn's reply showed
  no awareness it had been cut off at all. RCA: (1) the original barge-in
  code only stopped the **LLM from queuing more sentences** onto TTS --
  `tts_receiver()`/`gnani_tts_consumer()` kept draining and forwarding every
  audio chunk already in flight for whatever sentence was mid-synthesis when
  the interrupt happened, so that sentence always played out in full
  regardless of how much of it was left. Fixed by checking
  `barge_in_event` inside those delivery loops too (both the Sarvam
  single-connection receiver and the Gnani per-sentence connection),
  bounding the stop to roughly one inter-chunk gap instead of "whatever's
  left in the sentence." Added `tts_state["sentences_finished"]` (completed
  *or* skipped) as a separate counter from `finals_received` (completed
  *only*) so completion-detection still works correctly once some sentences
  get skipped this way, without the history-truncation logic wrongly
  crediting a sentence that was cut off mid-stream as "heard." (2) the
  history-truncation `interrupted` flag was being snapshotted right after
  the LLM's token loop finished -- but LLM generation is fast and TTS
  playback is slow, so for any reply longer than one sentence, a real
  barge-in almost always lands **during the TTS-wait that comes after**,
  by which point that early snapshot was already stale `False`, so the turn
  silently fell through to committing the *full* generated reply regardless
  of whether it was actually interrupted. Fixed by taking a second, fresh
  read of `barge_in_event` after the TTS-wait completes and using THAT one
  for the truncation decision (kept the early snapshot, renamed to
  `interrupted_before_tts`, only for the narrower question of whether to
  flush the trailing partial sentence). Also added a frontend-side
  `suppressIncomingAudio` flag (`pipeline-stream.js`) that drops any audio
  WS message arriving between a barge-in and the next turn's confirmed
  transcript, as a second line of defense against the same
  already-in-flight-audio race the backend fix targets, and reworded the
  history's interruption marker to explicitly tell the LLM it may
  acknowledge briefly and continue from where it left off instead of
  restarting, rather than just flagging that it got cut off. **None of this
  re-test has been run live** (still no mic in this environment) -- it's a
  code-level RCA and fix for the exact failure mode described, verified only
  via re-reading the corrected logic and confirming the app still imports
  and the dev server reloads cleanly.
- **The exported call recording kept audio the user never actually heard.**
  A separate bug from the two above, found by analyzing a real downloaded
  `voicebot_call_audio` WAV: both `pipeline-stream.js` and `live.js` called
  `CallRecorder.recordBotPCM()` unconditionally the instant a chunk arrived
  from the backend, in `playChunk()` -- *before* it had actually played, let
  alone finished playing. `stopAllPlayback()`'s `src.stop()` genuinely does
  cut the speaker output short immediately, but that never un-recorded what
  had already been pushed into `CallRecorder`'s event list, so an
  interrupted turn's exported WAV always had the full chunk duration baked
  in regardless of how much of it actually played. Fixed by moving the
  `recordBotPCM()` call out of `playChunk()` and into two places instead:
  `onended` (natural completion -- records the full chunk, same as before)
  and `stopAllPlayback()` (interrupted -- records only
  `playbackCtx.currentTime - startAt` worth of samples from the front of the
  buffer, i.e. exactly what had actually played before the cut; a chunk that
  hadn't started playing yet at all, still queued ahead in the gapless
  schedule, now correctly records nothing). Each scheduled chunk carries a
  `recorded` flag so it's never double-recorded between the two paths.
  **Confirmed by analysis, not yet re-verified against a new recording**:
  the WAV that surfaced this bug (`voicebot_call_audio(23).wav`) showed
  ~4.6 continuous seconds (38.0s-42.6s) of the user's channel well above the
  barge-in threshold (-21 to -35 dBFS) while the bot's channel kept playing
  the entire time with no interruption at all -- not a brief trailing-chunk
  artifact, a sustained multi-second overlap. That's far more than either
  barge-in fix above should ever allow if they were active, which strongly
  suggests that specific recording predates this session's barge-in work
  entirely (the browser tab needs a hard reload to pick up frontend JS
  changes -- there's no hot-reload for static files the way the backend's
  `uvicorn --reload` works) rather than indicating a new, still-unfixed bug.
  Worth a fresh recording after a confirmed page reload to tell the two
  apart for certain.
- **Filler/backchannel sounds (experimental, opt-in checkbox)**: latency
  masking, not latency reduction, by design -- the user's own framing for
  this feature, and the right one. Short pre-recorded Hindi acknowledgement
  phrases, currently "जी जी" (ji ji) and "हाँ जी" (haan ji) -- **not single
  words**: an earlier single-word set ("hmm" / "ji") came back from Gnani
  with an unnaturally high, questioning pitch, flagged directly after
  listening ("ये आवाज अलग से आ रही है... ये दिस इज नॉट हाउ इट शुड साउंड...
  इट शुड साउंड मोर ह्यूमेन लाइक जी जी, हाँ जी"). Very short isolated inputs
  are a known TTS weak spot -- no surrounding words means no prosodic
  context, so the model has nothing to anchor a flat, natural tone to.
  Two-word phrases fixed it. **Gnani Timbre's "Nalini" voice** specifically,
  by request, so filler clips sound like one consistent voice regardless of
  which TTS provider/voice is active for the real replies that session --
  generated once via `backend/generate_filler_sounds.py` and committed as
  static files under `frontend/filler-sounds/`, never regenerated at
  request time, exactly as asked) play on a fixed 2s interval
  (`FILLER_INTERVAL_MS` -- was a randomized 1.2-2.4s loop originally, but
  flagged as playing too often, so switched to the simpler fixed figure
  asked for), **capped at 3 plays per listening/thinking cycle**
  (`FILLER_MAX_PLAYS` -- same complaint, an unbounded loop got noticeably
  repetitive on anything longer than a few seconds), from the moment speech
  is detected (either the STT provider's `speech_start` event or this
  session's own local dBFS barge-in detector) through the "Thinking…" gap.
  Played through their own plain `<audio>` element, completely
  decoupled from `playbackCtx`/`scheduledSources` (so `isBotSpeaking()` and
  the barge-in detector can never mistake a filler clip for the bot actually
  replying) and never passed to `CallRecorder` (so the exported call
  recording stays exactly what was really said, matching the project's
  established "only capture what matters" stance from the two items above).
  The generator also patches Gnani's TTS response's WAV header before
  writing to disk -- its RIFF/data chunk size fields come back as the
  placeholder `0xFFFFFFFF` (same bug `gnani_tts_client.py`'s
  `_wav_duration_seconds()` already works around for cost calculation),
  harmless for the realtime pipeline where nothing reads the header back,
  but these clips get loaded by a browser `<audio>` element every session
  from then on, so the real byte counts are written in rather than shipping
  a technically-invalid header and hoping browsers are lenient about it.
  **Reported after the first listen**: clips started/ended on an audible
  click/abrupt cutoff rather than a natural trail-off -- Gnani's
  short-utterance synthesis doesn't fade on its own. Fixed by applying a
  linear fade (70ms out, 8ms in) directly to the 16-bit PCM samples in the
  generator (`_apply_fade()`, pure Python `array` module, no numpy needed
  for clips this short) before writing to disk -- **confirmed** by reading
  the samples back: first/last 10 samples are now exactly 0 (smooth ramp)
  where they previously jumped straight from silence to full amplitude,
  while the middle of each clip retains its real voice energy unchanged.
  The word set itself went through two rounds after that: 4 words (hmm /
  haan / ji / acha) -> 3 (hmm / hmm-hmm / ji) -> the current 2 two-word
  phrases (ji-ji / haan-ji) once the single-word pitch issue above was
  diagnosed. **Verified**: both current clips were generated with a real
  `GNANI_API_KEY` call, confirmed to be genuinely
  distinct audio (different MD5s, real RMS energy, durations matching their
  text length) and confirmed reachable over HTTP from the running server,
  with Python's `wave` module correctly reporting their real duration
  post-header-fix (it read a ~89,478-second bogus duration before that fix
  was applied, demonstrating the bug was real, not theoretical).
  **A third round of feedback, same session**: stopping the filler loop by
  immediately `.pause()`-ing whatever clip was mid-playback the instant the
  bot's real reply started arriving produced exactly the unnatural collision
  flagged directly -- a filler cut off mid-word ("haa") with the bot's voice
  starting right on top of it, like two people talking over each other.
  Fixed by splitting the stop into two: `stopFillerTimer()` (no more NEW
  fillers get scheduled, called the instant real audio starts arriving) vs.
  the original `stopFillerLoop()` (the old hard, immediate cut -- kept, but
  now only used where an instant cut actually IS correct: barge-in, an
  error, session teardown). Incoming bot-audio chunks now go through
  `routeBotAudioChunk()`: if a filler clip is still playing, chunks queue
  instead of playing immediately, and get released once that clip's own
  `ended` event fires -- or after `FILLER_END_WAIT_MS` (500ms) regardless,
  so a stuck or misfiring `ended` event can never hang the real reply
  indefinitely. **Verified with a standalone simulation** (fake timers, no
  real browser/Audio needed) reimplementing the same state machine: confirmed
  the 2s/3-play cap lands exactly on schedule (plays at t=2000/4000/6000ms,
  nothing after), confirmed a bot-audio chunk arriving 200ms into a playing
  filler queues rather than playing immediately and only plays once the
  filler's `ended` fires, and confirmed the bounded-wait fallback releases
  queued audio after exactly `FILLER_END_WAIT_MS` when `ended` never fires
  at all. Not independently verified against a real browser's actual `Audio`
  `ended` timing, which could in principle differ slightly from the
  simulation's assumptions.
  **A fourth addition, same session**: a dedicated one-shot filler targeting
  the specific gap the user pointed at directly -- "it takes around 1
  second for the whole pipeline to respond, this one filler word will fill
  in the gap." `handleUserSpeechLevel()` tracks the mic's own dBFS level
  (reusing `BARGE_IN_DBFS_THRESHOLD`, the same threshold already used for
  barge-in) specifically during the pre-reply window (gated on
  `!isBotSpeaking()`, so it never fights with the barge-in detector's own
  use of the same signal); once it sees `SPEECH_DROP_SUSTAIN_CHUNKS` (3,
  ~300ms) of sustained quiet after sustained loud, that's a confirmed
  "stopped talking," and it schedules exactly one `playOneFiller()` call
  `POST_SPEECH_FILLER_DELAY_MS` (500ms) later -- separate from, and in
  addition to, the periodic while-talking loop above, sharing the same
  `FILLER_MAX_PLAYS` cap and the same no-overlap machinery
  (`playOneFiller()` no-ops if something's already playing). **Worth being
  upfront about**: the real end-to-end delay from the user's actual last
  spoken sample to the filler firing is the 300ms sustain-confirmation
  *plus* the 500ms delay -- roughly ~700-800ms total, not literally 500ms --
  the 300ms is necessary to tell a real end-of-utterance apart from an
  ordinary mid-sentence breath/pause; firing on every brief pause would
  undercut the whole point. **Verified with the same kind of standalone
  timer simulation** used above: confirmed it fires exactly once at the
  expected offset after a real sustained drop, confirmed a brief
  sub-threshold pause (2 quiet chunks, below the 3-chunk sustain
  requirement) does NOT fire it, and confirmed bot audio arriving before
  the 500ms elapses cancels the pending filler cleanly (via the same
  `stopFillerTimer()` already wired into `routeBotAudioChunk()`) rather
  than firing on top of the real reply. Same acoustic/live-sound caveats as
  everything else in this section apply -- not tested against a real mic
  and real pipeline latency, only the timing logic in isolation.
  **A fifth round, simplified down to one rule, by request**: the periodic
  while-talking loop (every 2s, up to 3 plays) and the separate post-drop
  one-shot were merged into a single mechanism -- `handleUserSpeechLevel()`
  is now the only trigger, firing `playOneFiller()` exactly
  `POST_SPEECH_FILLER_DELAY_MS` (700ms, was 500ms) after each confirmed
  sustained-loud-to-sustained-quiet transition. Because it reacts to loud/
  quiet transitions rather than running on a fixed schedule, "decibel drops
  2-3 times at one go" (talk, pause, talk again, pause again, within the
  same turn) now naturally produces one independent filler per drop, each
  randomly picked between the two clips, still capped at `FILLER_MAX_PLAYS`
  (3) total for the turn -- no special-casing needed, the existing
  loud/quiet state tracking already behaves this way once the periodic
  loop stopped competing with it. `fillerPlayCount` now resets at the two
  existing "a fresh cycle begins" points (`speech_start`, the local
  barge-in trigger) instead of inside the removed `startFillerLoop()`.
  Also fixed: `FILLER_VOLUME` was `0.55` (deliberately quieter, "a
  background cue, not a reply") -- flagged as noticeably quieter than the
  bot's real voice, so it's now `1.0`, matching the bot's real voice
  exactly (neither path applies any other gain/volume scaling).
  **Verified with the same standalone timer simulation**, extended:
  confirmed the volume is `1.0` on every play, confirmed the fire offset is
  exactly 700ms after the sustain-confirmation point, confirmed 3
  consecutive talk/drop cycles in one turn produce exactly 3 fillers
  (randomly ji-ji/haan-ji each time), confirmed a 4th drop in the same
  turn is correctly suppressed by the cap, and confirmed a brief
  sub-threshold pause still doesn't count as a drop. Same unverified-live
  caveat as every round before it.
  **A sixth round, same session (2026-11-04)**: two more changes. (1) Back
  to single words -- `ji` instead of `ji-ji`, `hanji` instead of `haan-ji`
  -- despite the pitch issue the two-word phrases were specifically built
  to fix. Regenerated and ran a crude autocorrelation-based pitch check
  (`estimate_pitch()`, a scratch script, not part of the repo) out of
  caution: this particular render of "ji" came back *lower*-pitched
  (~158Hz) than "hanji" (~170Hz), the opposite of the 2026-11-03 finding --
  but that's one noisy automated measurement of one non-deterministic TTS
  call, not a confirmed fix, and it can't capture the "questioning
  intonation" complaint from before, which is about contour, not just
  average pitch height. Listen before trusting it. (2) Added a duration
  gate: a filler now only plays for a speech segment that ran
  `MIN_SPEECH_CHUNKS_FOR_FILLER` (20 chunks, ~2s) or longer --
  `handleUserSpeechLevel()` tracks `loudChunkCount` across the segment (not
  reset by a brief sub-threshold pause, only by a confirmed drop) and
  checks it at the drop point; short utterances ("haan", "theek hai") skip
  the filler entirely since there's nothing mid-thought to acknowledge.
  Each drop within a turn is gated independently against its own segment's
  length, so a 3s-talk/short-pause/1s-talk/pause sequence fires for the
  first segment and skips the second. The no-overlap-with-the-bot's-real-
  voice protection (`routeBotAudioChunk()`, unchanged this round) still
  applies regardless of which trigger fired it. **Verified with the same
  simulation approach, extended**: confirmed a 1s segment produces zero
  fillers, a 2.5s segment produces exactly one, a segment at the exact 2.0s
  boundary still fires (inclusive), and a long/short/long sequence within
  one turn fires for both long segments while correctly skipping the short
  one in between.
  **A seventh round, same session (2026-11-04)**: restructured into two
  explicit named rules, "2 times filler audio should be played." Rule 1
  (mid-speech): the instant a continuous speech segment crosses
  `MID_SPEECH_CHUNKS_THRESHOLD` (15 chunks, ~1.5s), fire a filler right
  then, while the user is still talking -- latched per segment
  (`midSpeechFillerFired`) so it fires once, not on every chunk past the
  threshold. Rule 2 (post-drop): `POST_SPEECH_FILLER_DELAY_MS` (700ms)
  after a confirmed drop, same as before, but now **unconditional** -- the
  previous round's `MIN_SPEECH_CHUNKS_FOR_FILLER` (2s minimum) gate on this
  rule is gone, since rule 1 above now covers "was this worth
  acknowledging" on its own terms; a short utterance just skips rule 1 and
  gets only the post-drop filler, not zero. `FILLER_MAX_PLAYS` dropped from
  3 to 2 to match, exactly the two rules. Both funnel through the same
  `playOneFiller()`, so the shared cap and the no-two-fillers-stacked guard
  apply uniformly regardless of which rule fired. **Verified with the same
  simulation approach, extended again**: confirmed a 1s (short) segment
  produces exactly one filler (post-drop only, no mid-speech), a 3s
  segment produces exactly two (mid-speech at the 1.5s mark, post-drop
  700ms after the eventual stop), mid-speech fires exactly once even
  across a 4s continuous segment, and the 2-filler cap holds across a
  second long segment in the same cycle. The mid-speech test specifically
  simulates the first clip finishing playback (~0.65s) partway through the
  continued talking, matching how this would actually unfold in a real
  browser -- a first pass at this test forgot that step and produced a
  misleading failure, corrected before trusting the result.
  **An eighth round, same session (2026-11-04)**: rule 1 (mid-speech)
  changed from firing once per segment to firing **periodically**, again
  every `MID_SPEECH_CHUNKS_THRESHOLD` (1.5s) the user keeps talking
  continuously -- given directly as two worked examples: 2.5s of talking
  should produce exactly 1 filler, 3.2s should produce exactly 2.
  Implemented by tracking how many fires are "due" so far
  (`Math.floor(loudChunkCount / MID_SPEECH_CHUNKS_THRESHOLD)`) against a
  per-segment counter (`midSpeechFillersFiredThisSegment`, replacing the
  old one-shot boolean latch) and firing again whenever the due count
  increases. `POST_SPEECH_FILLER_DELAY_MS` changed 700ms -> 1100ms (rule
  2, unchanged otherwise). Because rule 1 can now fire multiple times per
  segment, `FILLER_MAX_PLAYS` -- previously tied to "exactly these N
  described plays" -- was raised from 2 to 6 and reframed as a safety
  ceiling for pathologically long input rather than a number either rule's
  behavior was designed around; picked generously enough not to cut off
  what the two rules would otherwise produce for any realistic utterance.
  **Verified against the exact worked examples given**: a simulated 2.5s
  talk produces exactly 1 mid-speech filler, a 3.2s talk produces exactly
  2, and a 3.2s talk followed by silence produces a 3rd (post-drop) filler
  exactly 1100ms after the confirmed drop -- 3 total for that turn, well
  under the new safety ceiling.
  **A ninth round, same session (2026-11-04)**: four tweaks. (1)
  `MID_SPEECH_FILLER_VOLUME` added at 70% of `FILLER_VOLUME` (0.7, since
  `FILLER_VOLUME` is 1.0) -- rule 1 (mid-speech) now plays quieter than
  rule 2 (post-drop), which stays at full volume matching the bot's real
  voice; `playOneFiller()` now takes the volume as a parameter instead of
  always using one constant, with each call site passing its own. (2)
  `POST_SPEECH_FILLER_DELAY_MS` 1100ms -> 1200ms. (3)
  `MID_SPEECH_CHUNKS_THRESHOLD` 15 chunks (~1.5s) -> 20 chunks (~2s) -- the
  periodic interval from the previous round, just a longer gap between
  fires. (4) Clips now strictly alternate instead of picking randomly each
  time -- `lastFillerClipIndex` tracks the last one played and
  `playOneFiller()` always picks `(lastFillerClipIndex + 1) %
  FILLER_CLIPS.length`, so with the current 2 clips it's deterministically
  ji/hanji/ji/hanji/... forever, tracked across the whole session (not
  reset per-turn) so a session boundary can't accidentally allow back-to-
  back repeats either. **Verified with the same simulation approach**:
  confirmed mid-speech fillers play at exactly 0.7 and post-drop fillers at
  exactly 1.0, confirmed the post-drop delay is exactly 1200ms, confirmed
  2.5s/4.2s of continuous talk produce 1/2 mid-speech fillers respectively
  at the new 2s interval, and confirmed 6 consecutive fires (enough to hit
  the `FILLER_MAX_PLAYS` ceiling) strictly alternate with zero repeats.
  **Not verified**: how this actually sounds/feels live, or how well
  `echoCancellation`
  suppresses these specific clips from leaking back into the mic on
  speaker (not headphone) playback -- same unavoidable acoustic-leakage
  caveat as the bot's own voice already has, and the reason this shipped
  behind an explicit on/off toggle rather than enabled by default.

  **A second voice option added (2026-11-05), by request**: the same two
  phrases ("जी" / "हाँ जी") also generated via Fonada Klone V2 Flash,
  share_id `0S4sYOHe` ("Raj") -- `generate_filler_sounds.py` now writes
  both sets (`ji.wav`/`hanji.wav` for Nalini/Gnani, unchanged;
  `fonada-ji.wav`/`fonada-hanji.wav` for Raj/Fonada, new), and a
  `filler-voice` radio row (only shown once the filler-sounds checkbox is
  on) picks which set `pipeline-stream.js` plays from, via a new
  `FILLER_CLIP_SETS` map keyed by voice id. One concrete difference worth
  knowing before picking a default: Raj's clips came out noticeably
  longer than Nalini's for the exact same two words -- confirmed by
  measuring both output WAVs directly: "जी" is 0.64s (Nalini) vs. 1.20s
  (Raj), "हाँ जी" is 0.80s (Nalini) vs. 1.04s (Raj). Neither voice's
  timing constants (`MID_SPEECH_FILLER_VOLUME`, `POST_SPEECH_FILLER_DELAY_MS`,
  etc.) were adjusted for this -- they're tuned around Nalini's shorter
  clips, so Raj's longer ones will sit on screen/in the ear a bit longer
  per fire than the original tuning assumed. Worth a listen on both before
  deciding which to keep as the default.

## ElevenLabs (added 2026-11-20)

ElevenLabs is available as a realtime STT option (Scribe) and a TTS option (Flash v2.5), on the page
(Realtime streaming), for outbound and incoming phone calls, in the Announcement Bot and as a filler
voice. Set `ELEVENLABS_API_KEY` in `.env`. Prices and published figures are from
elevenlabs.io/pricing/api (read 19 Nov 2026); the measurements below are ours, from India, on this machine.

**TTS: Flash v2.5, one streamed request per sentence.** Raw 24 kHz PCM (the same format as Sarvam), on one
keep-alive HTTP client per call. Measured first audio per sentence: 210-290 ms. The WebSocket endpoint
measured 208-243 ms, but sends no end-of-sentence marker on a shared connection (the pipeline needs one) and
rejects the v3 / v4 / v3 Conversational models (HTTP 400). Cost: $0.04 per 1,000 characters = Rs 3.80, about
1.9x Bulbul's Rs 2.00.

**STT: Scribe realtime over WebSocket.** 16 kHz PCM, `commit_strategy=vad` so it ends the turn itself
(`ELEVENLABS_STT_SILENCE_S`, default 0.3 s). Both `scribe_v3_live` (default) and `scribe_v2_realtime` transcribed a
Hindi test sentence correctly. The final transcript arrives about 0.50 s after the speaker stops (0.56 s for
v2), against about 0.38 s for Sarvam. Cost: $0.22 per hour = Rs 0.35 per minute, 29% under Sarvam's Rs 0.49.
Scribe has no speech-start or speech-end events, so the first real-words partial transcript stands in for
speech start, and the last time the partial changed for speech end (the reported STT latency is approximate).
`commit_strategy=turn_prediction` was slower (1.74 s). An idle connection is closed after about 25 s, so the
mic gate's keepalive sends 100 ms of silence.

**Phantom "hmm".** Right after a reply, on a quiet phone line, Scribe produced "हम्म।" from near-silence, which the
phone bridge read as the caller interrupting (the reply was cut off 0.56 s in). A partial counts as speech
only if it is real words, and a transcript that is only a hum is dropped (`_elevenlabs_is_speech` in
`backend/main.py`). Short real answers such as "हाँ" and "जी" are kept.

**Voices.** The Hindi library has about 30 voices named Tara. On ElevenLabs' free plan the API answers HTTP 402
for every library voice ("Free users cannot use library voices via the API"); premade voices (Sarah, Bella) work.
The account is now on the Starter plan, all six Taras tried were accepted, and the default is
**Tara - Warm, Responsive AI Assistant** (`3ASzHLgF5ivYU8p8b79n`, `ELEVENLABS_VOICE_ID`). Warm first audio was 225-300 ms for
Quick-Resolve (225), Warm Responsive (264), Warm and Aggressive (274) and Numbers Trained (297); Scribe read each voice's Hindi test line back
correctly. We cannot judge the sound itself without listening: pick by ear (the page's voice picker lists four). To change the
voice: set `ELEVENLABS_VOICE_ID`, then regenerate the fillers with
`cd backend && ../.venv/bin/python generate_filler_sounds.py elevenlabs`.

**Cold voices.** The first request on a voice that has not been used recently took 2.4-16 s (all six Taras, first request each),
then 0.2-0.3 s. So each call warms its voice with a one-word request while the caller is still talking, and the server sends the
same request for the default voice every `ELEVENLABS_KEEPWARM_S` seconds (default 300, about Rs 1 a day; 0 turns it off).

**A bug worth remembering (found 2026-11-20 from a real call report).** The page decides how to play a voice's audio from the list
`STREAMING_PCM_PROVIDERS` in `frontend/pipeline-stream.js`. ElevenLabs was missing from it, so the browser tried to decode raw PCM as a
WAV file and played nothing: the report showed the TTS stage working (audio seconds, cost) while the recording's bot channel was silent.
The server tests had only counted bytes. Any new PCM voice must be added to that list, and a test should check
that the page actually builds playable audio from the bytes.

**Echo on laptop speakers (found 2026-11-20 from a screenshot).** Scribe transcribes the faint echo of the bot's own voice that
leaks back through bare speakers (Sarvam's detector ignores it), so the bot "heard" itself: a partial transcript counted as
an interruption and the reply stopped after a word or two, and the echo of "नमस्ते" came back as a phantom "Hello." turn. With
ElevenLabs STT the page now sends the mic to the STT only when the bot is silent (plus a 0.7 s tail), or when the level is above the
barge-in threshold (-35 dBFS), so a real interruption still gets through (`echoGateEnabled` in `frontend/pipeline-stream.js`).
Tested with a fake mic at -40 dBFS (echo-like) and -20 dBFS (loud): while the bot talks 0 of 15 quiet chunks are sent and 10 of
10 loud ones are; sending resumes after the tail. Not tested with a real speaker and mic; a headset avoids the problem entirely.
Phone calls are unaffected (no acoustic path).

**Tested** (2026-11-20, real ElevenLabs, Sarvam Gemma 4 for the brain): all four STT x TTS combinations through
`/ws/pipeline-stream`; an incoming call through a scratch Asterisk with a scripted caller (ElevenLabs ears and voice,
fillers on): two turns, 0.97 s and 0.67 s from the caller's last word, reply played in full; the page's own playback code fed real
ElevenLabs audio through a fake socket (all 64,644 samples became playable buffers). Single runs: indicative, not a benchmark.
**Not tested:** a real phone, ElevenLabs over a noisy line, and how the voices sound (nobody has listened).
**Cost note:** the "send the mic only while talking" gate is Sarvam-only, so ElevenLabs STT is billed for all streamed audio
(about 3x Sarvam's billed seconds); enabling it for Scribe needs a test that the turn still ends.

