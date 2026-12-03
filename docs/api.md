# API

One server, one address. Everything below is relative to it (for example `http://localhost:8000`).

## Browsing the API (Swagger)

FastAPI builds interactive docs from the code, always in step with it:

| Address | What it is |
|---|---|
| `/docs` | **Swagger UI**: every REST endpoint grouped by tag (Calls, Announcement, Phone, System, Notes and reports, Earlier REST bot). Click an endpoint, **Try it out**, fill the fields, **Execute**. |
| `/redoc` | the same, as a read-only reference page |
| `/openapi.json` | the machine-readable spec, to generate a client in any language or import into Postman |

If the server sits behind nginx under a path prefix, open `<prefix>/docs`. Swagger shows only REST
endpoints; the WebSocket endpoints are described below.

## REST endpoints

| Method and path | Purpose |
|---|---|
| `GET /api/health` | which API keys are configured on the server |
| `GET /api/calls` | saved calls, newest first (up to 200) |
| `POST /api/calls` | save a call: `{"call": {...}, "turns": [...]}` returns `{"id"}` |
| `PUT /api/calls/{id}/recording` | upload the recording (raw `audio/wav` body) |
| `GET /api/calls/{id}/turns` | a call's turns with timings and cost |
| `GET /api/calls/{id}/recording` | the stereo recording (caller left, bot right) |
| `GET /api/calls/{id}/report` | Excel report of the call (Call sheet and Turns sheet) |
| `DELETE /api/calls/{id}` | delete a call and its recording |
| `POST /api/tts-only` | text to speech: `{"text", "tts_provider": "sarvam"\|"elevenlabs"\|"gemini"\|"gnani", "tts_voice"}` returns base64 WAV and metrics |
| `GET /api/phone/incoming` | is the incoming-call listener up, calls in progress, the saved agent |
| `POST /api/phone/incoming-profile` | set the agent that answers incoming calls (same options as a phone call, snake_case) |
| `GET /api/phone/status?endpoint=iphone` | is the phone endpoint registered with Asterisk |
| `GET /api/phone/recording/{call_id}` | recording of a phone call placed from the page |
| `POST /api/call-notes` | outcome and callback notes from a call's turns |
| `POST /api/export-report` | Excel report of a call |
| `POST /api/session/start`, `POST /api/converse` | the earlier non-streaming bot used by `/classic/` |

Example, saving and reading a call:

```bash
curl -s -X POST localhost:8000/api/calls -H 'content-type: application/json' \
  -d '{"call":{"mode":"browser","agent":"Test","duration_s":30},"turns":[{"caller":"hello","bot":"namaste","total_ms":900,"cost_inr":0.12}]}'
curl -s localhost:8000/api/calls
```

Call fields: `mode` (`browser`, `phone` or `incoming`), `agent`, `stt`, `llm`, `tts`, `voice`,
`duration_s`, `outcome`, `notes` (object), `caller` (incoming calls). Turn fields: `caller`, `bot`,
`stt_ms`, `llm_ms`, `tts_ms`, `total_ms`, `cost_inr`, `metrics` (object).

## WebSockets

Live calls are WebSocket conversations, so they are not in Swagger. Browser example:
`new WebSocket("wss://<host>/ws/pipeline-stream")` (use `ws://` on plain http). The reference client is
`frontend/pipeline-stream.js` (browser) and `frontend/phone-call.js` (phone).

### `/ws/pipeline-stream`: a call from a browser or any client with a microphone

1. **Client sends one JSON text frame first** (the options):
   `system_prompt`, `llm_provider` (`gemma4`, `gemini`, `sarvam`, ...), `stt_provider` (`sarvam`, `elevenlabs`,
   `deepgram`, `gnani`), `tts_provider` (`sarvam`, `elevenlabs`, `fonada`, ...), `tts_voice`, `tts_model`,
   `speculative_llm`, `casual_speech`, `numbers_in_english`, `callback_booking`, `off_topic_handling`.
2. **Server sends `{"type":"ready"}`** when the speech-to-text side is connected.
3. **Client then streams microphone audio as binary frames**: raw PCM16, mono, 16 kHz. Send a frame
   about every 100 ms, also during silence (the server ends the call after 45 s without audio).
4. **Server sends** (text frames, JSON):
   - `{"type":"speech_start"}`: the caller started talking
   - `{"type":"transcript","role":"user","text":...}`: what the caller said
   - `{"type":"transcript_partial","role":"bot","text":...}`: the bot's reply as it is written
   - `{"type":"turn_metrics","data":{...}}`: per turn: `stt`, `llm`, `tts` (each with `latency_ms` and
     cost), `total_latency_ms`, `total_cost_inr`
   - `{"type":"error","message":...}`
   - **binary frames**: the bot's voice, raw PCM16 mono 24 kHz for Sarvam, ElevenLabs, Gnani and Fonada
     (Speechify sends one small MP3 per sentence)
5. **Client may send text frames**: `{"type":"client_barge_in","heard":{...}}` when the caller cuts in,
   `{"type":"inject_user_text","text":...}` to speak for the caller, `{"type":"keepalive"}`.
6. Close the socket to end the call.

### `/ws/phone-call`: the page asks the server to ring a phone through Asterisk

The client sends the same options as above plus `dial` (for example `PJSIP/iphone`), `filler_sounds`,
`filler_voice`, `mic_gate`, `natural_interrupt`, `voice_tone` and `ambience` (`{"sound","level"}`).
No audio goes over this socket: the call audio runs phone to Asterisk to the server (AudioSocket).
The socket carries events only: `call_state` (`dialing`, `ringing`, `connected`, ...), `level`
(`caller` and `bot` loudness in dBFS, for a visualiser), plus `transcript`, `transcript_partial`,
`turn_metrics` and `error` as above. One page-placed phone call runs at a time.

### `/ws/live`: Gemini Live (one audio-to-audio model)

Used by the plain test page's Gemini Live mode. Same idea, different options; see `frontend/live.js`.

### Incoming calls

No socket: Asterisk connects to the server directly. Set the agent with
`POST /api/phone/incoming-profile`; each finished call lands in `GET /api/calls` with `mode`
`incoming` and the caller's number, and in `call_logs/incoming_calls.jsonl`.
