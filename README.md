# Voicebot

A Hindi/Hinglish voice bot: speech-to-text, LLM and text-to-speech streamed together. One server runs
all of it: the web app (set up an agent, call it from the browser or a phone, see saved calls, pricing),
the API, the call WebSockets, and the phone bridge for outbound and incoming calls through Asterisk.

- STT: Sarvam realtime (also ElevenLabs Scribe, Deepgram, Gnani)
- LLM: Gemma 4 via Sarvam (no fallback to another LLM); Groq, Cerebras and a self-hosted Gnani Evon are options
- TTS: Sarvam Bulbul, ElevenLabs Flash v2.5 (Tara voice), Fonada, Gnani, Speechify
- Phone: Asterisk (AMI + AudioSocket), tested with a softphone and a scripted SIP caller

This whole folder is the project: clone it to a server and run it. Nothing else is needed: no database
server, no cloud service besides the model APIs. Finished calls are kept in `data/` (SQLite + recordings).

## Hear it

**[Sample call (m4a)](https://github.com/visheshkapoor05/voicebot/raw/main/docs/sample-call.m4a)**: a test call with the bot
(browser call, Hindi/Hinglish, recorded by the author). Click to play it in your browser or download it.

## Quick start

```bash
cp .env.example .env      # put SARVAM_API_KEY and GEMINI_API_KEY in it
bash run.sh web           # creates .venv, installs requirements, starts the server
```

Open http://localhost:8000: the **Voicebot** tab (pick the ears, brain and voice, write or paste a prompt,
the call-centre sound, the agent for incoming calls; press Start and talk), **Samples**, **Announce**
(script to speech), **Pricing** and **Dashboard** (saved browser, phone and incoming calls with recording,
transcript, cost and latency per turn). The API's Swagger docs are at http://localhost:8000/docs. The earlier plain test page is still at `/classic/`.

| Command | What it does |
|---|---|
| `bash run.sh web` | the server only: web app, API, WebSockets, phone bridge (what a deployed server runs) |
| `bash run.sh` | local phone test: also sets up Asterisk + firewall (asks for sudo once), prints the phone-app login, starts the server and opens the page |
| `bash run.sh setup` | only creates `.venv` and installs `requirements.txt` |

Python 3.10 or newer. `run.sh` is safe to run again at any time.

## Folder layout

```
.
├── README.md  .env.example  requirements.txt  run.sh  .gitignore
├── .env                   your settings (not in git): the one settings file for everything
├── backend/               FastAPI server: main.py (page API, pipeline), phone_bridge.py (calls),
│                          phone_audio.py, call_behaviour.py (callback booking, off-topic), clients
├── frontend/              the browser audio engine (mic, streaming playback, barge-in, recording), the plain
│                          test page (/classic/), and the filler sounds and ambience WAVs they play
├── web/                   the web app (Next.js). web/out is the BUILT site the server serves at /;
│                          web/ also has the sources (app/, components/, lib/)
├── prompts/               example system prompt (example-store-birthday.txt)
├── docs/                  everything written down (below)
├── deploy/
│   ├── asterisk/          Asterisk setup scripts and config samples
│   ├── gnani-evon/        docker-compose to self-host Gnani Evon
│   └── voicebot.service   systemd unit
├── legacy/phone-agent-cli the original standalone outbound caller (kept for reference)
├── data/                  created at run time: calls.db + recordings/ (the Dashboard's calls). Keep on a persistent disk
├── call_logs/ call_notes/ created at run time: incoming-call records, recordings, callback notes
```

## Configuration

Everything is in `.env` (see `.env.example`, which documents every variable):

- **Required:** `SARVAM_API_KEY`, `GEMINI_API_KEY`
- **Optional providers:** ElevenLabs, Deepgram, Gnani, Groq, Cerebras, Speechify, Fonada, Gnani Evon
- **Server:** `HOST` (default 127.0.0.1), `PORT` (default 8000), `DATA_DIR` (default `data/`)
- **Phone calls:** `AMI_*`, `AUDIOSOCKET_*`, `PHONE_ACCEPT_INCOMING`, `PHONE_MAX_INCOMING`, `PHONE_MAX_CALL_SECONDS`

## Phone calls

Needs Asterisk on the same machine. Full explanation: [docs/asterisk-setup.md](docs/asterisk-setup.md).

- **Outbound:** page → Realtime streaming → "A phone call" → Call Phone. Rings the phone through Asterisk.
- **Incoming:** the server answers calls that arrive (dial **700** from a phone app, or a carrier trunk
  later). It uses the prompt and options saved with the page's "Use these settings for incoming calls"
  button. Each call is recorded in `call_logs/` (who, transcript, cost, recording).
- **Options on the page:** callback booking (agrees a time, saves notes to `call_notes/`) and off-topic
  handling (a witty first reply, then short ones).

## The API

All under the one server's address. **Swagger UI: `/docs`** (try every endpoint in the browser),
`/redoc` (reference), `/openapi.json` (the spec). The WebSocket endpoints are not in Swagger: they are
described in [docs/api.md](docs/api.md). `GET /api/health` shows which keys are configured.

| | |
|---|---|
| `WS /ws/pipeline-stream` | a browser call (mic in, bot audio out) |
| `WS /ws/phone-call`, `POST /api/phone/*` | phone calls through Asterisk, incoming-call settings |
| `POST /api/call-notes` | outcome and callback notes for a finished call |
| `GET/POST /api/calls`, `GET /api/calls/{id}/turns`, `GET/PUT /api/calls/{id}/recording`, `DELETE /api/calls/{id}` | the Dashboard's saved calls (`backend/call_store.py`) |

## Changing the web app

`web/out` is committed, so the server needs no Node. To change the UI, edit `web/` and rebuild
(Node 20+):

```bash
cd web && npm install && npm run build     # writes web/out
```

The audio engine itself is `frontend/*.js`; the web app loads it from `/engine/`, so no copy step.

## Deploying to a server

1. Copy the folder (or `git clone`), `cp .env.example .env`, fill in the keys, `chmod 600 .env`.
2. `bash run.sh setup`, then install the service: [deploy/voicebot.service](deploy/voicebot.service)
   has the commands (set `User` and the `/opt/voicebot` path in it).
3. Put HTTPS in front (the browser only gives the microphone to https pages or localhost), for example
   nginx proxying to 127.0.0.1:8000. The proxy must pass WebSocket upgrades on `/ws/` (`Upgrade` and
   `Connection` headers, `proxy_http_version 1.1`) and allow long idle reads (`proxy_read_timeout 3600s`).
   The app has no login of its own: keep it on a private network or behind your proxy's authentication.
   Back up `DATA_DIR` (default `data/`), the only state the app keeps besides call logs.
4. **Telephony** (only if you use it): install Asterisk on the same server, follow
   [docs/asterisk-setup.md](docs/asterisk-setup.md). Keep the AMI port (5038) and AudioSocket port (9001)
   bound to 127.0.0.1. For a carrier SIP trunk, open only UDP 5060/5061 to the carrier's IPs and the RTP
   range (10000-20000/UDP) as the carrier requires.
5. Rotate any API key or AMI secret that has ever appeared in a chat, README or screenshot.

## Docs

- [docs/api.md](docs/api.md): the REST endpoints, Swagger, and the WebSocket protocols
- [docs/voicebot-reference.md](docs/voicebot-reference.md): how turn-taking, streaming, TTS voices, cost and
  latency work; measurements; known gaps
- [docs/asterisk-setup.md](docs/asterisk-setup.md): Asterisk, phone app, SIP trunk, legacy agent
- [deploy/gnani-evon/README.md](deploy/gnani-evon/README.md): self-hosting Gnani Evon
- `docs/Voicebot_How_It_Works.docx`, `Voicebot_Pipeline_Journey.docx`, `Voicebot_Pipeline_Comparison.xlsx`:
  explainers and the provider comparison
- [docs/notes.md](docs/notes.md): research list and to-dos
- `docs/*-samples/`: audio samples (ambience, headset tone); regenerate with `backend/generate_*.py`

## Checking it works

```bash
curl -s localhost:8000/api/health            # which keys are configured
curl -s localhost:8000/api/phone/incoming    # is the incoming-call listener up
```

Telephony needs Asterisk: `sudo asterisk -rx "pjsip show contacts"` lists the registered phone.

## Known limits

The bot cannot hang up by itself yet (it waits for the caller), there is no hand-over to a human agent,
and the carrier SIP trunk is not configured yet. Details: [docs/voicebot-reference.md](docs/voicebot-reference.md#known-gaps--things-to-verify-yourself).

## Licence

MIT. See [LICENSE](LICENSE). A proof of concept for a REST-pipeline voicebot, not a production-hardened product: it has no built-in login (set `DEMO_PASSWORD` before exposing it) and phone calls need your own carrier and Asterisk setup.
