# Asterisk setup, and the original phone agent

This is the telephony guide for the project: sections 1-2b install and configure Asterisk (used by the
voicebot's phone-call mode and incoming calls; `bash run.sh` runs most of it for you). Sections 3-5
cover the original standalone caller in `legacy/phone-agent-cli/`. Paths are relative to the project root.

The legacy agent calls your own mobile number, plays an AI greeting, and holds a short Hindi/
Hinglish conversation using Sarvam STT -> LLM -> TTS, over Asterisk +
AudioSocket. No dashboard, no database -- this is a terminal app for proving
the end-to-end flow works.

Follow the steps below **in order**. Each one is independently testable, so
don't move to the next until the current one works -- that's the whole point
of the implementation order in the project spec.

## 0. Prerequisites

- A Linux machine with `sudo` access (for installing Asterisk).
- A SIP trunk account authorized to place the call to your mobile number.
- A Sarvam API key: https://docs.sarvam.ai/
- Python 3.10+.

## 1. Install Asterisk

```bash
sudo apt update
sudo apt install asterisk
```

This needs your sudo password, so run it yourself rather than through an
agent. Once installed:

```bash
sudo systemctl enable --now asterisk
sudo asterisk -rvvv   # attach to the running instance; Ctrl+C to detach (not stop)
```

## 2. Run the setup script

`deploy/asterisk/setup_asterisk.sh` merges this project's dialplan, enables AMI,
and adds the `ai-agent` AMI user into your system's `/etc/asterisk/*.conf`
files, then reloads. It backs up every file it touches first and is safe
to re-run (it skips anything already merged):

```bash
sudo bash deploy/asterisk/setup_asterisk.sh
```

This needs your sudo password, so run it yourself. It does **not** fill in
your SIP trunk credentials -- it appends a `pjsip.conf` block with
`<PLACEHOLDER>` values. Edit those yourself:

```bash
sudo nano /etc/asterisk/pjsip.conf   # replace every <PLACEHOLDER> under the
                                      # "ai-phone-agent begin" marker with your
                                      # trunk provider's host/username/password
sudo asterisk -rx "pjsip reload"
sudo asterisk -rx "pjsip show registrations"   # confirm it registers
```

The script prints a random AMI secret. Put it in `.env` as `AMI_SECRET` (it must
match the `[ai-agent]` section of `/etc/asterisk/manager.conf`, which the script
writes for you).

### 2a. Prove Asterisk can call your phone and play audio (no Python yet)

```bash
sudo asterisk -rx "channel originate PJSIP/<your-number>@mytrunk extension s@ai-agent-test-playback"
```

Your phone should ring, and answering it should play Asterisk's stock
"demo-congrats" message. **Don't move on until this works** -- it's the
cheapest way to confirm the trunk and dialplan are both wired correctly
before any Python or Sarvam complexity is in the picture.

### 2b. No SIP trunk yet? Use a phone app instead (free)

A free SIP app on your phone (Zoiper or Linphone) can stand in for the
mobile number: it registers to this Asterisk over Wi-Fi, and the agent calls
it. This tests everything except the mobile network itself.

```bash
sudo bash deploy/asterisk/setup_softphone.sh # prints the account to enter in the app
sudo ufw allow 5060/udp                    # only if ufw is on; the script says so
sudo ufw allow 10000:20000/udp             #   (RTP audio)
sudo asterisk -rx "pjsip show contacts"    # the phone should be listed
```

In the app, add a generic SIP account with the values the script printed
(username `iphone`), keep the app open on screen, then:
- Dial **600**: you hear your own voice back, so the audio path works.
- Dial **601**: plays a recorded message.
- Dial **700**: the voicebot answers (incoming-call mode; the server must be running: `bash run.sh`).
- Or let the voicebot page call the phone: Realtime streaming -> "A phone call" -> "Call Phone".
- Or run the legacy agent against it. Shell variables win over `.env`, so nothing is edited:

```bash
cd legacy/phone-agent-cli && SIP_TRUNK_ENDPOINT=PJSIP DEST_NUMBER=iphone python main.py
```

Notes:
- The phone and laptop need to reach each other directly. Some office Wi-Fi
  networks isolate devices from each other; if the app cannot register, join
  the laptop to the phone's Personal Hotspot instead (the script prints the
  laptop's address each time you run it).
- `qualify_frequency=0` is set on purpose: with the keep-alive check on,
  Asterisk marks a suspended iPhone app "Unavailable" and refuses to dial it.
- Checked against a scratch Asterisk 18.10 with a scripted phone (registers;
  echo call returns 100 of 100 audio packets at identical loudness; Asterisk
  can call the phone; this project's AudioSocket code passes audio both ways
  with no playback gap over 21 ms). Not yet checked with a real phone app
  or over Wi-Fi.
- This agent is the original record-then-reply design, not the streaming
  pipeline in `backend/`.

## 3. Set up the Python app (legacy agent)

```bash
bash run.sh setup          # from the project root: .venv + requirements
source .venv/bin/activate
cd legacy/phone-agent-cli
```

It reads the project's one `.env` (the legacy values are listed, commented out, at the bottom of `.env.example`). Defaults exist for everything except the values below. Make
sure `AMI_SECRET` matches the one the setup script printed. You still need to set:

- `DEST_NUMBER` -- the mobile number to call
- `SIP_TRUNK_ENDPOINT` -- must match the endpoint name used in your merged
  `pjsip.conf` block (default: `mytrunk`, i.e. `PJSIP/mytrunk`)
- `SARVAM_API_KEY`

## 4. Test each Sarvam API independently

Before running the full call loop, confirm your API key and chosen
models/voices actually work:

```bash
export SARVAM_API_KEY=<your key>
python sarvam_client.py tts "नमस्ते, kaise ho?" /tmp/test.wav
aplay /tmp/test.wav   # or copy it somewhere you can play it

python sarvam_client.py chat "Namaste, aap kaise ho?"
```

If either 4xxs, check https://docs.sarvam.ai/ for the current model/voice
catalog -- it changes fairly often -- and update the `SARVAM_*` values in
`.env` to match.

## 5. Test the full AudioSocket bridge manually

```bash
python main.py
```

This will: start the local AudioSocket TCP server, log into AMI, and
originate the call into the `ai-agent-outbound` context (which answers,
then runs `AudioSocket(...)` to bridge media to Python). Answer the call on
your phone -- you should hear the configured `GREETING_TEXT`, then be able
to speak and get a reply. Say something like "bye" or "alvida" to end the
call cleanly, or just hang up.

Watch the terminal: every turn logs the transcript, the reply, and the
latency between end-of-speech and the TTS reply starting (the metric called
out in the spec's non-functional requirements).

## Configuration reference

All runtime config lives in `.env` -- see `.env.example` for
every variable and its default. Nothing here needs code changes to tune: call duration cap,
greeting text, system prompt (edit `DEFAULT_SYSTEM_PROMPT` in
`conversation.py` if you want a different persona), STT/TTS/chat models and
voice.

## Files

```
deploy/asterisk/
├── setup_asterisk.sh       # merges everything below into /etc/asterisk and reloads (SIP trunk)
├── setup_softphone.sh      # phone-app account + extensions 600/601/700 + voicebot contexts; safe to re-run
├── extensions.conf         # dialplan: test-playback + outbound-to-AudioSocket contexts
├── softphone.conf.sample   # phone-app endpoint, [ai-agent-bridge] and [voicebot-in] dialplan
├── pjsip.conf.sample       # SIP trunk registration template
└── manager.conf.sample     # AMI user template
legacy/phone-agent-cli/
├── main.py            # call orchestration: AMI originate, AudioSocket wait, conversation loop
├── sarvam_client.py   # STT / chat / TTS HTTP clients
├── audio_handler.py   # AudioSocket protocol server, VAD-based utterance capture, paced playback
└── conversation.py    # history, system prompt, goodbye detection
```

## Troubleshooting

- **"Missing required env var"** -- `.env` isn't filled in (see step 3).
- **Originate rejected / AMI login failed** -- check `AMI_SECRET` in `.env`
  matches the secret in `/etc/asterisk/manager.conf`'s `[ai-agent]` section
  (`setup_asterisk.sh` keeps these in sync by default; if you re-run it with
  a different `AMI_SECRET=... sudo -E bash deploy/asterisk/setup_asterisk.sh`,
  update `.env` to match).
- **Call rings but nothing happens / no AudioSocket connection** -- check
  `asterisk -rx "core show channels"` while the call is ringing, and tail
  `/var/log/asterisk/full` for dialplan errors; most often this is a typo'd
  context name or the AudioSocket port not matching `.env`.
- **STT returns empty transcripts constantly** -- the VAD energy threshold
  in `audio_handler.listen_utterance` (`energy_threshold=400`) may need
  tuning for your line's noise floor; raise it if background noise is
  triggering false "speech started" detection, lower it if real speech isn't
  being picked up.
