# Voicebot · Dhinchak Pooja

A Hindi/Hinglish voice bot: speech-to-text, LLM and text-to-speech streamed together, with a browser
test page, outbound phone calls, and incoming calls (a phone or a carrier's SIP trunk calling the bot).

- STT: Sarvam realtime (also ElevenLabs Scribe, Deepgram, Gnani)
- LLM: Gemma 4 via Sarvam (Gemini fallback); Groq, Cerebras and a self-hosted Gnani Evon are options
- TTS: Sarvam Bulbul, ElevenLabs Flash v2.5, Fonada, Gnani, Speechify
- Phone: Asterisk (AMI + AudioSocket), tested with a softphone and a scripted SIP caller

This whole folder is the project: copy or clone it to a server and run it.

## Quick start

```bash
cp .env.example .env      # put SARVAM_API_KEY and GEMINI_API_KEY in it
bash run.sh web           # creates .venv, installs requirements, starts the server
```

Open http://localhost:8000. Choose **Realtime streaming**, write or paste a prompt, press Start and talk.

| Command | What it does |
|---|---|
| `bash run.sh web` | server only: the page and the API (what a deployed server runs) |
| `bash run.sh` | local phone test: also sets up Asterisk + firewall (asks for sudo once), prints the phone-app login, starts the server and opens the page |
| `bash run.sh setup` | only creates `.venv` and installs `requirements.txt` |

Python 3.10 or newer. `run.sh` is safe to run again at any time.

## Web app

A full front end lives in [web/](web/README.md): set up an agent and call (browser or phone), example
calls, a pricing comparison, and a Dashboard of saved calls with recordings, transcripts and per-turn
cost and latency. It is deployed on Vercel, saves calls to Supabase (email sign-in, private per user),
and talks to this backend (`bash run.sh web`) for the calls themselves. API keys can be entered in the
web app; they are sent with each call and override this server's `.env` for that call only.

## Folder layout

```
.
├── README.md  .env.example  requirements.txt  run.sh  .gitignore
├── .env                   your settings (not in git): the one settings file for everything
├── backend/               FastAPI server: main.py (page API, pipeline), phone_bridge.py (calls),
│                          phone_audio.py, call_behaviour.py (callback booking, off-topic), clients
├── frontend/              the test page (plain HTML/JS), plus filler sounds and ambience WAVs it plays
├── prompts/               example system prompt (bata-birthday-dhinchak-pooja.txt)
├── docs/                  everything written down (below)
├── web/                  Next.js web app (Vercel) — see web/README.md
├── supabase/schema.sql   tables, security rules and storage bucket for saved calls
├── deploy/
│   ├── asterisk/          Asterisk setup scripts and config samples
│   ├── gnani-evon/        docker-compose to self-host Gnani Evon
│   └── voicebot.service   systemd unit
├── legacy/phone-agent-cli the original standalone outbound caller (kept for reference)
├── call_logs/ call_notes/ created at run time: incoming-call records, recordings, callback notes
```

## Configuration

Everything is in `.env` (see `.env.example`, which documents every variable):

- **Required:** `SARVAM_API_KEY`, `GEMINI_API_KEY`
- **Optional providers:** ElevenLabs, Deepgram, Gnani, Groq, Cerebras, Speechify, Fonada, Gnani Evon
- **ElevenLabs:** `ELEVENLABS_API_KEY`, and `ELEVENLABS_VOICE_ID` for the voice used when the page says "Server default". The default voice is Tara (a library voice, which needs a paid ElevenLabs plan: free plans get HTTP 402). `ELEVENLABS_KEEPWARM_S` keeps it from going cold. See the ElevenLabs section of [docs/voicebot-reference.md](docs/voicebot-reference.md).
- **Server:** `PORT` (default 8000)
- **Phone calls:** `AMI_*`, `AUDIOSOCKET_*`, `PHONE_ACCEPT_INCOMING`, `PHONE_MAX_INCOMING`, `PHONE_MAX_CALL_SECONDS`

## Phone calls

Needs Asterisk on the same machine. Full explanation: [docs/asterisk-setup.md](docs/asterisk-setup.md).

- **Outbound:** page → Realtime streaming → "A phone call" → Call Phone. Rings the phone through Asterisk.
- **Incoming:** the server answers calls that arrive (dial **700** from a phone app, or a carrier trunk
  later). It uses the prompt and options saved with the page's "Use these settings for incoming calls"
  button. Each call is recorded in `call_logs/` (who, transcript, cost, recording).
- **Options on the page:** callback booking (agrees a time, saves notes to `call_notes/`) and off-topic
  handling (a witty first reply, then short ones).

## Deploying to a server

1. Copy the folder (or `git clone`), `cp .env.example .env`, fill in the keys, `chmod 600 .env`.
2. `bash run.sh setup`, then install the service: [deploy/voicebot.service](deploy/voicebot.service)
   has the commands (set `User` and the `/opt/voicebot` path in it).
3. Put HTTPS in front of the page if it is reachable from outside (the browser needs HTTPS for the
   microphone on anything but localhost), for example nginx proxying to port 8000. The page has no login
   of its own: keep it on a private network or behind your proxy's authentication.
4. **Telephony** (only if you use it): install Asterisk on the same server, follow
   [docs/asterisk-setup.md](docs/asterisk-setup.md). Keep the AMI port (5038) and AudioSocket port (9001)
   bound to 127.0.0.1. For a carrier SIP trunk, open only UDP 5060/5061 to the carrier's IPs and the RTP
   range (10000-20000/UDP) as the carrier requires.
5. Rotate any API key or AMI secret that has ever appeared in a chat, README or screenshot.

## Docs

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
and the Ozonetel SIP trunk is not configured yet. Details: [docs/voicebot-reference.md](docs/voicebot-reference.md#known-gaps--things-to-verify-yourself).
