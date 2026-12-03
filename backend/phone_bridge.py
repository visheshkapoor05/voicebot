"""Phone calls for the voicebot: clicking "Call" on the page rings a phone (through
Asterisk) and connects the call to the same realtime pipeline the browser uses.

How it fits together (one call at a time):

  page  --/ws/phone-call-->  PhoneCallSession  --AMI Originate-->  Asterisk  --rings--> phone
                                   |                                  |
                                   |   <---- AudioSocket (8 kHz) -----+   (the call's audio)
                                   |
                                   +--/ws/pipeline-stream-->  the normal pipeline (STT -> LLM -> TTS)

The pipeline code is not touched: this module connects to it over a loopback
WebSocket exactly as the browser page does, and does for the phone what the page's
JavaScript does for the browser (phone_audio.py: loudness gating, interruption,
trail-off, "heard" report, fillers, headset voice, ambience). The page gets the same
events it gets in browser mode (transcripts, metrics), relayed.

Needs: Asterisk with the AudioSocket modules, an AMI user, and a dialplan context
that bridges the answered call to AudioSocket (asterisk/softphone.conf.sample adds
[ai-agent-bridge]); see docs/asterisk-setup.md section 2b.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import shutil
import tempfile
import time
import urllib.parse
import uuid
import re
import wave

import numpy as np
import websockets
from fastapi import WebSocket, WebSocketDisconnect

import phone_audio as pa

logger = logging.getLogger("voicebot.phone")

HERE = os.path.dirname(os.path.abspath(__file__))
FRONTEND = os.path.join(HERE, "..", "frontend")
RECORDINGS: dict[str, str] = {}  # call id -> WAV path (this process only)

TYPE_HANGUP, TYPE_UUID, TYPE_DTMF, TYPE_AUDIO, TYPE_ERROR = 0x00, 0x01, 0x03, 0x10, 0xFF

# What the pipeline's init message takes; everything else in the page's options is for this module.
PIPELINE_KEYS = ("system_prompt", "llm_provider", "tts_provider", "stt_provider", "tts_voice", "tts_model",
                 "speculative_llm", "casual_speech", "numbers_in_english", "callback_booking", "off_topic_handling",
                 "api_keys")


def settings() -> dict:
    """From the environment (the project's .env is loaded into it at startup)."""
    def get(key: str, default=None):
        return os.environ.get(key) or default

    return {
        "ami_host": get("AMI_HOST", "127.0.0.1"), "ami_port": int(get("AMI_PORT", "5038")),
        "ami_user": get("AMI_USERNAME", "ai-agent"), "ami_secret": get("AMI_SECRET", ""),
        "as_bind": get("PHONE_AUDIOSOCKET_BIND", "127.0.0.1"),
        "as_port": int(get("PHONE_AUDIOSOCKET_PORT") or get("AUDIOSOCKET_PORT", "9001")),
        "as_advertise": get("AUDIOSOCKET_ADVERTISE_HOST", "127.0.0.1"),
        "context": get("PHONE_DIALPLAN_CONTEXT", "ai-agent-bridge"),
        "answer_timeout_s": int(get("ANSWER_TIMEOUT_SECONDS", "30")),
        "max_call_s": int(get("PHONE_MAX_CALL_SECONDS", "900")),
        # Phone audio is not laptop-mic audio: these may need tuning for your line.
        "lag_s": float(get("PHONE_PLAYBACK_LAG_S", "0.25")),
        "hello_after_s": float(get("PHONE_AUTO_HELLO_AFTER_S", "1.5")),
        "hello_text": get("PHONE_AUTO_HELLO_TEXT", "हेलो।"),
        "barge_dbfs": float(get("PHONE_BARGE_IN_DBFS", pa.BARGE_IN_DBFS)),
        # Incoming calls (a phone or a carrier's SIP trunk calling the bot)
        "accept_incoming": get("PHONE_ACCEPT_INCOMING", "1") not in ("0", "false", "no"),
        "incoming_max": int(get("PHONE_MAX_INCOMING", "3")),
        "self_port": int(get("PHONE_SELF_PORT") or get("PORT", "8000")),  # this server's own port (the bridge connects to its pipeline)
    }


# ---------------------------------------------------------------- Asterisk Manager Interface

class AMIError(RuntimeError):
    pass


class AMI:
    """Just enough AMI: log in, originate a call, wait for its outcome, hang up,
    list registered phones. (Adapted from legacy/phone-agent-cli/main.py.)"""

    def __init__(self, host: str, port: int, username: str, secret: str):
        self.host, self.port, self.username, self.secret = host, port, username, secret
        self.reader: asyncio.StreamReader | None = None
        self.writer: asyncio.StreamWriter | None = None
        self.responses: asyncio.Queue[dict] = asyncio.Queue()
        self.events: asyncio.Queue[dict] = asyncio.Queue()
        self.pump_task: asyncio.Task | None = None

    async def connect_and_login(self) -> None:
        self.reader, self.writer = await asyncio.open_connection(self.host, self.port)
        await self.reader.readline()  # banner
        self.pump_task = asyncio.ensure_future(self._pump())
        resp = await self.action({"Action": "Login", "Username": self.username, "Secret": self.secret})
        if resp.get("Response") != "Success":
            raise AMIError(f"AMI login failed: {resp.get('Message', 'unknown error')}")

    async def _pump(self) -> None:
        block: dict[str, str] = {}
        try:
            while True:
                line = await self.reader.readline()
                if not line:
                    break
                line = line.decode(errors="replace").rstrip("\r\n")
                if not line:
                    if block:
                        # An OriginateResponse EVENT carries a "Response:" field too: it is an event,
                        # not the reply to an action (misrouting it lost "call failed" and, worse,
                        # left a stray reply for the next action to pick up).
                        is_reply = "Response" in block and "Event" not in block
                        await (self.responses if is_reply else self.events).put(block)
                        block = {}
                    continue
                if ":" in line:
                    k, _, v = line.partition(":")
                    block[k.strip()] = v.strip()
        except (asyncio.IncompleteReadError, ConnectionResetError):
            pass
        finally:
            await self.events.put({"__disconnected__": "true"})

    async def action(self, fields: dict, timeout: float = 10.0) -> dict:
        self.writer.write(("".join(f"{k}: {v}\r\n" for k, v in fields.items()) + "\r\n").encode())
        await self.writer.drain()
        return await asyncio.wait_for(self.responses.get(), timeout)

    async def originate(self, channel: str, context: str, variables: dict, timeout_ms: int) -> str:
        action_id = str(uuid.uuid4())
        resp = await self.action({
            "Action": "Originate", "ActionID": action_id, "Channel": channel, "Context": context, "Exten": "s", "Priority": "1",
            "Async": "true", "Timeout": str(timeout_ms), "Variable": ",".join(f"{k}={v}" for k, v in variables.items()),
        })
        if resp.get("Response") != "Success":
            raise AMIError(f"Originate rejected: {resp.get('Message', 'unknown error')}")
        return action_id

    async def wait_for_outcome(self, action_id: str, timeout_s: float) -> str:
        """"answered" | "busy" | "failed" | "no-answer" | "disconnected" """
        deadline = asyncio.get_event_loop().time() + timeout_s
        while True:
            remaining = deadline - asyncio.get_event_loop().time()
            if remaining <= 0:
                return "no-answer"
            try:
                block = await asyncio.wait_for(self.events.get(), remaining)
            except asyncio.TimeoutError:
                return "no-answer"
            if block.get("__disconnected__"):
                return "disconnected"
            if block.get("Event") == "OriginateResponse" and block.get("ActionID") == action_id:
                if block.get("Response") == "Success" and block.get("Reason") == "4":
                    return "answered"
                if (block.get("Response") or "").lower() == "failure":
                    return "failed"
                return "busy" if block.get("Reason") == "5" else "no-answer"

    async def hangup_matching(self, channel_regex: str) -> None:
        try:
            await self.action({"Action": "Hangup", "Channel": f"/{channel_regex}/"}, timeout=3)
        except Exception:
            pass

    async def contacts(self) -> list[dict] | None:
        """Registered phones, or None if this AMI user is not allowed to ask."""
        action_id = str(uuid.uuid4())
        resp = await self.action({"Action": "PJSIPShowContacts", "ActionID": action_id}, timeout=4)
        if resp.get("Response") != "Success":
            # Asterisk answers "Error: No Contacts found" when nothing is registered: that is an answer, not a refusal
            return [] if "no contacts" in (resp.get("Message") or "").lower() else None
        found = []
        while True:
            block = await asyncio.wait_for(self.events.get(), 4)
            if block.get("Event") == "ContactList":
                found.append({"name": block.get("ObjectName", ""), "uri": block.get("Uri", ""), "status": block.get("Status", "")})
            elif block.get("Event") == "ContactListComplete":
                return found

    async def close(self) -> None:
        if self.writer:
            try:
                await asyncio.wait_for(self.action({"Action": "Logoff"}), 2)
            except Exception:
                pass
            self.writer.close()
        if self.pump_task:
            self.pump_task.cancel()


# ---------------------------------------------------------------- AudioSocket

class AudioSocketLink:
    """One answered call's audio: 20 ms packets of 8 kHz 16-bit mono each way."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, call_uuid: str):
        self.reader, self.writer, self.call_uuid = reader, writer, call_uuid

    async def read_packet(self) -> tuple[int, bytes] | None:
        try:
            header = await self.reader.readexactly(3)
            length = int.from_bytes(header[1:3], "big")
            return header[0], (await self.reader.readexactly(length) if length else b"")
        except (asyncio.IncompleteReadError, ConnectionResetError):
            return None

    def write_audio(self, frame: bytes) -> None:
        self.writer.write(bytes([TYPE_AUDIO]) + len(frame).to_bytes(2, "big") + frame)

    async def close(self) -> None:
        """End the call. The hangup packet (type 0x00) is what makes Asterisk hang up the
        phone; merely closing the connection left the call standing (found in testing:
        the phone was never told the page had pressed Stop)."""
        try:
            self.writer.write(bytes([TYPE_HANGUP, 0, 0]))
            await asyncio.wait_for(self.writer.drain(), 2)
        except Exception:
            pass
        try:
            self.writer.close()
            await self.writer.wait_closed()
        except Exception:
            pass


class AudioSocketHub:
    """The TCP server Asterisk's AudioSocket() connects to. Calls are told apart by
    the UUID we pass in the Originate, which Asterisk sends as its first packet."""

    def __init__(self) -> None:
        self.server: asyncio.base_events.Server | None = None
        self.waiting: dict[str, asyncio.Future] = {}
        self.bound: tuple[str, int] | None = None
        self.on_incoming = None  # async callable(AudioSocketLink): a call nobody asked for (incoming-call mode)

    async def ensure_started(self, host: str, port: int) -> None:
        if self.server is not None and self.bound == (host, port):
            return
        if self.server is not None:
            self.server.close()
        self.server = await asyncio.start_server(self._on_client, host, port)
        self.bound = (host, port)
        logger.info("phone: AudioSocket listening on %s:%s", host, port)

    def expect(self, call_uuid: str) -> asyncio.Future:
        fut = asyncio.get_event_loop().create_future()
        self.waiting[call_uuid] = fut
        return fut

    async def _on_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            header = await asyncio.wait_for(reader.readexactly(3), 5)
            payload = await reader.readexactly(int.from_bytes(header[1:3], "big"))
            call_uuid = str(uuid.UUID(bytes=payload)) if header[0] == TYPE_UUID and len(payload) == 16 else ""
        except Exception:
            writer.close()
            return
        link = AudioSocketLink(reader, writer, call_uuid)
        fut = self.waiting.pop(call_uuid, None)
        if fut is not None and not fut.done():
            fut.set_result(link)
        elif self.on_incoming is not None and call_uuid:
            asyncio.ensure_future(self.on_incoming(link))
        else:
            writer.close()


HUB = AudioSocketHub()
ACTIVE: "PhoneCallSession | None" = None


# ---------------------------------------------------------------- a call

class CallFailed(RuntimeError):
    pass


def _load_filler_clips(voice: str) -> list[np.ndarray]:
    files = pa.FILLER_CLIP_FILES.get(voice) or pa.FILLER_CLIP_FILES["gnani"]  # Speechify's clips are MP3: use Nalini's
    return [pa.load_clip8k(os.path.join(FRONTEND, "filler-sounds", f)) for f in files]


class PhoneCallSession:
    def __init__(self, options: dict, send_ui, server_addr: tuple[str, int]):
        self.o = options
        self.ui = send_ui
        self.server_addr = server_addr
        self.cfg = settings()
        self.call_id = uuid.uuid4().hex[:10]
        self.ending = asyncio.Event()
        self.end_reason = ""
        self.link: AudioSocketLink | None = None
        self.pipe = None  # websocket to /ws/pipeline-stream
        self.tasks: list[asyncio.Task] = []
        self.ami: AMI | None = None
        self.channel_re = ""
        self.suppress = False  # drop bot audio between a barge-in and the next transcript (as the page does)
        self.caller_active = False
        self.rec_caller: list[np.ndarray] = []
        self.rec_bot: list[bytes] = []
        self.mic = np.zeros(0, np.int16)
        self.up = pa.Upsampler2x()

    # -- setup
    def _validate(self) -> None:
        if self.o.get("tts_provider") == "speechify":
            raise CallFailed("Speechify (MP3) can't be played on a phone call yet; pick Sarvam, Gnani, Fonada or Gemini TTS.")
        if not self.cfg["ami_secret"]:
            raise CallFailed("No AMI secret: set AMI_SECRET (in .env or the environment).")

    def _build_media(self) -> None:
        o, now = self.o, time.monotonic()
        tone = None
        if o.get("voice_tone"):
            presets = pa.load_tone_presets(os.path.join(FRONTEND, "voice-tone.js"))
            if o["voice_tone"] in presets:
                tone = pa.ToneFilter(presets[o["voice_tone"]])
        amb = None
        a = o.get("ambience") or {}
        if a.get("sound") and float(a.get("level", 0)) > 0:
            amb = pa.AmbienceLoop(os.path.join(FRONTEND, "ambience", f"{a['sound']}.wav"), float(a["level"]))
        self.playout = pa.Playout(tone=tone, ambience=amb, natural=bool(o.get("natural_interrupt")), lag_s=self.cfg["lag_s"])
        self.barge = pa.BargeInDetector(self.cfg["barge_dbfs"])
        self.clips = _load_filler_clips(o.get("filler_voice") or "gnani") if o.get("filler_sounds") else []
        self.fillers = pa.FillerController(bool(o.get("filler_sounds")), len(self.clips), self.cfg["barge_dbfs"])
        self.gate = pa.MicGate(bool(o.get("mic_gate")) and (o.get("stt_provider") or "sarvam") == "sarvam", now)

    async def _ui(self, msg: dict) -> None:
        try:
            await self.ui(msg)
        except Exception:
            pass

    async def _state(self, state: str, detail: str = "") -> None:
        await self._ui({"type": "call_state", "state": state, "detail": detail, "call_id": self.call_id})

    # -- the call
    async def run(self) -> None:
        try:
            self._validate()
            self._build_media()
            await self._dial()
            await self._connect_pipeline()
            await self._state("connected")
            logger.info("phone: call %s connected, pipeline ready", self.call_id)
            loop_tasks = [self._phone_rx(), self._pipeline_rx(), self._playout_clock(), self._auto_hello(), self._watchdog()]
            self.tasks = [asyncio.ensure_future(t) for t in loop_tasks]
            await self.ending.wait()
        except CallFailed as exc:
            self.end_reason = str(exc)
            await self._ui({"type": "error", "message": str(exc)})
        except Exception as exc:
            logger.exception("phone: call %s failed", self.call_id)
            self.end_reason = f"{type(exc).__name__}: {exc}"
            await self._ui({"type": "error", "message": f"Call failed: {exc}"})
        finally:
            await self._cleanup()

    async def _dial(self) -> None:
        cfg = self.cfg
        await self._state("dialing")
        await HUB.ensure_started(cfg["as_bind"], cfg["as_port"])
        self.ami = AMI(cfg["ami_host"], cfg["ami_port"], cfg["ami_user"], cfg["ami_secret"])
        try:
            await asyncio.wait_for(self.ami.connect_and_login(), 5)
        except Exception as exc:
            raise CallFailed(f"Can't reach Asterisk's manager port ({cfg['ami_host']}:{cfg['ami_port']}): {exc}. Is Asterisk running, and AMI_SECRET right?")
        channel = (self.o.get("dial") or "PJSIP/iphone").strip()
        self.channel_re = "^" + channel.replace("/", r"\/") + "-"
        call_uuid = str(uuid.uuid4())
        fut = HUB.expect(call_uuid)
        action_id = await self.ami.originate(channel, cfg["context"],
                                             {"AUDIOSOCKET_UUID": call_uuid, "AUDIOSOCKET_HOST_PORT": f"{cfg['as_advertise']}:{cfg['as_port']}"},
                                             cfg["answer_timeout_s"] * 1000)
        await self._state("ringing", "Accept the call on your phone")
        outcome_task = asyncio.ensure_future(self.ami.wait_for_outcome(action_id, cfg["answer_timeout_s"] + 5))
        cancel_task = asyncio.ensure_future(self.ending.wait())  # Stop pressed while it rings
        answered_at = None
        try:
            while self.link is None:
                waiters = {fut, cancel_task} if answered_at else {fut, outcome_task, cancel_task}
                done, _ = await asyncio.wait(waiters, timeout=(10 if answered_at else cfg["answer_timeout_s"] + 10), return_when=asyncio.FIRST_COMPLETED)
                if cancel_task in done:
                    raise CallFailed("Call cancelled.")
                if fut in done:
                    self.link = fut.result()
                elif outcome_task in done:
                    outcome = outcome_task.result()
                    if outcome != "answered":
                        raise CallFailed({"busy": "The phone is busy / declined the call.", "no-answer": "Nobody answered (the phone didn't ring or the call was not accepted).",
                                          "failed": "Asterisk could not reach the phone: is the app open and registered? (sudo asterisk -rx 'pjsip show contacts')"}.get(outcome, f"Call {outcome}."))
                    answered_at = time.monotonic()
                else:
                    raise CallFailed("The call was answered but its audio never connected (check the dialplan context and the AudioSocket port).")
        finally:
            outcome_task.cancel()
            cancel_task.cancel()
        logger.info("phone: call %s answered, AudioSocket connected", self.call_id)

    async def _connect_pipeline(self) -> None:
        host, port = self.server_addr
        self.pipe = await websockets.connect(f"ws://{'127.0.0.1' if host in ('0.0.0.0', '') else host}:{port}/ws/pipeline-stream", max_size=None)
        await self.pipe.send(json.dumps({k: self.o[k] for k in PIPELINE_KEYS if k in self.o}))
        first = json.loads(await asyncio.wait_for(self.pipe.recv(), 15))
        if first.get("type") != "ready":
            raise CallFailed(first.get("message") or f"The pipeline did not start: {first}")

    # -- phone -> pipeline
    async def _phone_rx(self) -> None:
        while not self.ending.is_set():
            pkt = await self.link.read_packet()
            if pkt is None or pkt[0] == TYPE_HANGUP:
                self.end_reason = self.end_reason or "The phone hung up."
                self.ending.set()
                return
            if pkt[0] == TYPE_AUDIO and pkt[1]:
                frame = np.frombuffer(pkt[1][: len(pkt[1]) // 2 * 2], dtype="<i2")
                self.rec_caller.append(frame)
                self.mic = np.concatenate((self.mic, frame))
                while len(self.mic) >= pa.CHUNK_SAMPLES:
                    chunk, self.mic = self.mic[: pa.CHUNK_SAMPLES], self.mic[pa.CHUNK_SAMPLES:]
                    await self._on_mic_chunk(chunk)

    async def _on_mic_chunk(self, chunk: np.ndarray) -> None:
        now = time.monotonic()
        level = pa.dbfs16(chunk)
        self.caller_dbfs = level  # for the page's orb (see _playout_clock)
        speaking = self.playout.bot_speaking()
        if level > self.cfg["barge_dbfs"]:
            self.caller_active = True
        if self.barge.update(level, speaking):
            await self._barge_in(f"caller louder than {self.cfg['barge_dbfs']:.0f} dBFS for 0.3 s")
        act = self.fillers.on_chunk(level, speaking, now, self.playout.filler_active())
        if act:
            self.playout.start_filler(self.clips[act[0]], act[1])
        pcm16k = np.clip(self.up.process(chunk.astype(np.float32)), -32768, 32767).astype("<i2").tobytes()
        messages, keepalive = self.gate.process(pcm16k, level, now)
        for m in messages:
            await self.pipe.send(m)
        if keepalive:
            await self.pipe.send(json.dumps({"type": "keepalive"}))

    async def _barge_in(self, reason: str) -> None:
        """reportBargeIn() in pipeline-stream.js: the report is taken BEFORE the audio is
        stopped, it is only sent while the bot was actually speaking, and bot audio is
        dropped until the next transcript either way."""
        was_speaking = self.playout.bot_speaking()
        heard = self.playout.heard_report() if was_speaking else None
        logger.info("phone: call %s barge-in (%s), bot %s%s", self.call_id, reason, "speaking" if was_speaking else "not speaking",
                    f", {heard['played_samples'] / pa.BOT_RATE:.2f}s of the reply heard" if heard else "")
        self.playout.interrupt()
        self.suppress = True
        self.fillers.reset_cycle()
        if was_speaking:
            await self.pipe.send(json.dumps({"type": "client_barge_in", "heard": heard}))

    # -- pipeline -> phone
    async def _pipeline_rx(self) -> None:
        try:
            async for msg in self.pipe:
                if isinstance(msg, bytes):
                    if self.suppress:
                        continue
                    audio = pa.decode_bot_audio(msg)
                    self.fillers.cancel_timer()  # the reply has started: no new filler
                    self.playout.push_bot(audio, time.monotonic())
                    continue
                j = json.loads(msg)
                if j.get("type") == "speech_start":
                    self.caller_active = True
                    await self._barge_in("speech detected by the STT")
                elif j.get("type") == "transcript" and j.get("role") == "user":
                    self.suppress = False
                    self.playout.reset_reply()
                await self._ui(j)
        except websockets.exceptions.ConnectionClosed:
            pass
        self.end_reason = self.end_reason or "The pipeline connection closed."
        self.ending.set()

    async def _playout_clock(self) -> None:
        loop = asyncio.get_event_loop()
        next_t = loop.time()
        while not self.ending.is_set():
            now = loop.time()
            frame, bot_only = self.playout.tick(now)
            try:
                self.link.write_audio(frame)
                await self.link.writer.drain()
            except (ConnectionResetError, BrokenPipeError):
                self.end_reason = self.end_reason or "The phone hung up."
                self.ending.set()
                return
            self.rec_bot.append(bot_only)
            # Live loudness for the page's orb, ~12 times a second: the caller's latest chunk and
            # what the phone is hearing from the bot right now (voice and fillers).
            self._level_ticks = getattr(self, "_level_ticks", 0) + 1
            if self._level_ticks % 4 == 0:
                bot_db = pa.dbfs16(np.frombuffer(frame, dtype="<i2")) if frame else -100.0
                asyncio.ensure_future(self._ui({"type": "level", "caller": round(getattr(self, "caller_dbfs", -100.0), 1),
                                                "bot": round(bot_db, 1)}))
            act = self.fillers.due(now, self.playout.filler_active())
            if act:
                self.playout.start_filler(self.clips[act[0]], act[1])
            next_t += pa.FRAME_SAMPLES / pa.PHONE_RATE
            delay = next_t - loop.time()
            if delay < -0.2:
                next_t = loop.time()  # fell behind (a stall): resync rather than burst
            await asyncio.sleep(max(0.0, delay))

    async def _auto_hello(self) -> None:
        """A real outbound call opens with the customer's "hello". If the caller says
        nothing, send one for them, so the bot opens the conversation instead of waiting."""
        await asyncio.sleep(self.cfg["hello_after_s"])
        if not self.caller_active and not self.ending.is_set():
            logger.info("phone: call %s: caller silent, sending the opening hello", self.call_id)
            await self.pipe.send(json.dumps({"type": "inject_user_text", "text": self.cfg["hello_text"]}))

    async def _watchdog(self) -> None:
        await asyncio.sleep(self.cfg["max_call_s"])
        self.end_reason = self.end_reason or f"Call reached the {self.cfg['max_call_s']}s limit."
        self.ending.set()

    # -- ending
    async def hangup(self) -> None:
        self.end_reason = self.end_reason or "Call ended from the page."
        self.ending.set()

    async def _cleanup(self) -> None:
        for t in self.tasks:
            t.cancel()
        if self.link is None and self.ami is not None and self.channel_re:
            await self.ami.hangup_matching(self.channel_re)  # still ringing: stop it
        for closer in (self._close_pipe, self._close_link, self._close_ami):
            try:
                await closer()
            except Exception:
                pass
        self._save_recording()
        await self._state("ended", self.end_reason)
        logger.info("phone: call %s ended: %s", self.call_id, self.end_reason or "ok")

    async def _close_pipe(self) -> None:
        if self.pipe is not None:
            await self.pipe.close()

    async def _close_link(self) -> None:
        if self.link is not None:
            await self.link.close()  # closing AudioSocket ends the call: the dialplan then runs Hangup()

    async def _close_ami(self) -> None:
        if self.ami is not None:
            await self.ami.close()

    def _save_recording(self) -> None:
        if not self.rec_caller and not self.rec_bot:
            return
        caller = np.concatenate(self.rec_caller) if self.rec_caller else np.zeros(0, "<i2")
        bot = np.frombuffer(b"".join(self.rec_bot), "<i2") if self.rec_bot else np.zeros(0, "<i2")
        n = max(len(caller), len(bot))
        stereo = np.zeros((n, 2), "<i2")
        stereo[: len(caller), 0] = caller  # caller left, bot right, like the browser's recording; no filler or ambience in it
        stereo[: len(bot), 1] = bot
        path = os.path.join(tempfile.gettempdir(), f"voicebot_phone_{self.call_id}.wav")
        with wave.open(path, "wb") as w:
            w.setnchannels(2)
            w.setsampwidth(2)
            w.setframerate(pa.PHONE_RATE)
            w.writeframes(stereo.tobytes())
        RECORDINGS[self.call_id] = path


# ---------------------------------------------------------------- incoming calls

INCOMING_PROFILE_FILE = os.path.join(HERE, "incoming_profile.json")
CALL_LOG_DIR = os.path.join(HERE, "..", "call_logs")
CALL_LOG_FILE = os.path.join(CALL_LOG_DIR, "incoming_calls.jsonl")
DEFAULT_PROMPT_FILE = os.path.join(HERE, "..", "prompts", "bata-birthday-dhinchak-pooja.txt")
DEFAULT_PROFILE = {
    "llm_provider": "gemma4", "tts_provider": "sarvam", "stt_provider": "sarvam", "casual_speech": True,
    "numbers_in_english": False, "speculative_llm": False, "mic_gate": True, "natural_interrupt": True,
    "filler_sounds": True, "filler_voice": "gnani", "voice_tone": None, "ambience": None,
    "callback_booking": False, "off_topic_handling": False, "defaults": {"name": ""},
}
INCOMING: dict[str, "IncomingCallSession"] = {}
CALL_META: dict[str, tuple[float, dict]] = {}  # call uuid -> (arrived at, who is calling), from the dialplan's UserEvent
SERVICE: dict = {"task": None, "listening": False, "detail": "not started"}
notes_writer = None  # set by main.py: (turns, llm_provider) -> notes dict (the model call lives there)


def load_profile() -> dict:
    """The bot's settings for incoming calls: what the page's "Use these settings for incoming
    calls" button saved, on top of defaults (the Bata birthday prompt, Sarvam voice and STT)."""
    prof = dict(DEFAULT_PROFILE)
    try:
        with open(INCOMING_PROFILE_FILE, encoding="utf-8") as f:
            prof.update(json.load(f))
    except (OSError, ValueError):
        pass
    if not (prof.get("system_prompt") or "").strip():
        try:
            with open(DEFAULT_PROMPT_FILE, encoding="utf-8") as f:
                prof["system_prompt"] = f.read().strip()
        except OSError:
            prof["system_prompt"] = ""
    return prof


def save_profile(options: dict) -> dict:
    keep = {k: options[k] for k in options if k in PIPELINE_KEYS or k in (
        "filler_sounds", "filler_voice", "mic_gate", "natural_interrupt", "voice_tone", "ambience", "defaults")}
    with open(INCOMING_PROFILE_FILE, "w", encoding="utf-8") as f:
        json.dump(keep, f, ensure_ascii=False, indent=1)
    return keep


def _decode(v: str | None) -> str:
    return urllib.parse.unquote(v or "").strip()


def who_is_calling(fields: dict) -> dict:
    """The dialplan's UserEvent -> what the prompt can use: {{callerno}}, {{did}}, {{ucid}},
    {{account}}, {{uui}}, {{callername}} and {{name}} (from the UUI: JSON with "name", or name=...)."""
    callerno = _decode(fields.get("Callerno")) or (fields.get("CallerNum") or "").strip()
    uui = _decode(fields.get("Uui"))
    name = ""
    if uui:
        try:
            data = json.loads(uui)
            name = str(data.get("name") or data.get("customer_name") or "") if isinstance(data, dict) else ""
        except ValueError:
            m = re.search(r"(?:^|[&;,])(?:customer_)?name=([^&;,]+)", uui)
            name = urllib.parse.unquote_plus(m.group(1)) if m else ""
    # {{name}} comes only from the UUI: a SIP display name is whatever the carrier or the phone app
    # calls itself ("Caller", the app's account name), and greeting a customer by it would be wrong.
    return {"callername": _decode(fields.get("CallerName")),
            "callerno": callerno, "did": _decode(fields.get("XDid")) or (fields.get("Did") or "").strip(),
            "ucid": _decode(fields.get("Ucid")), "account": _decode(fields.get("Account")), "uui": uui, "name": name}


def render_prompt(prompt: str, meta: dict, defaults: dict) -> str:
    """{{name}}, {{callerno}} ... in the prompt become this call's values (or the profile's
    default, or nothing), so one prompt serves every customer."""
    return re.sub(r"\{\{\s*(\w+)\s*\}\}", lambda m: str(meta.get(m.group(1)) or (defaults or {}).get(m.group(1)) or ""), prompt)


class IncomingCallSession(PhoneCallSession):
    """A call that arrived by itself (someone dialled the bot). Same pipeline and the same audio
    handling as a call the page placed; there is no page, so what the page would show goes to
    the log (call_logs/incoming_calls.jsonl) instead."""

    def __init__(self, link: AudioSocketLink, meta: dict, profile: dict, server_addr: tuple[str, int]):
        options = {k: v for k, v in profile.items() if k != "defaults"}
        options["system_prompt"] = render_prompt(profile.get("system_prompt", ""), meta, profile.get("defaults") or {})
        super().__init__(options, self._collect, server_addr)
        self.link, self.meta, self.profile = link, meta, profile
        self.turns: list[dict] = []
        self.started_at = time.time()

    async def _collect(self, msg: dict) -> None:
        t = msg.get("type")
        if t == "transcript" and msg.get("role") == "user":
            self.turns.append({"transcript": msg.get("text", ""), "reply_text": "", "metrics": None})
        elif t == "transcript_partial" and msg.get("role") == "bot" and self.turns:
            self.turns[-1]["reply_text"] += msg.get("text", "")
        elif t == "turn_metrics" and self.turns:
            self.turns[-1]["metrics"] = msg.get("data")
        elif t == "error":
            logger.warning("phone: incoming call %s: %s", self.call_id, msg.get("message"))

    def _validate(self) -> None:
        if self.o.get("tts_provider") == "speechify":
            raise CallFailed("Speechify (MP3) can't be played on a phone call yet.")

    async def _dial(self) -> None:
        logger.info("phone: incoming call %s from %s to %s (ucid %s, name %r)", self.call_id, self.meta.get("callerno") or "?",
                    self.meta.get("did") or "?", self.meta.get("ucid") or "-", self.meta.get("name") or "")

    async def _cleanup(self) -> None:
        await super()._cleanup()
        try:
            await self._finish()
        except Exception:
            logger.exception("phone: incoming call %s: writing the call log failed", self.call_id)

    async def _finish(self) -> None:
        notes = None
        if self.profile.get("callback_booking") and notes_writer is not None and any(t["transcript"] for t in self.turns):
            try:
                notes = await asyncio.to_thread(notes_writer, [dict(t) for t in self.turns], self.o.get("llm_provider"))
            except Exception as exc:
                notes = {"error": str(exc)}
        os.makedirs(CALL_LOG_DIR, exist_ok=True)
        rec = RECORDINGS.get(self.call_id)
        if rec and os.path.exists(rec):
            shutil.copyfile(rec, os.path.join(CALL_LOG_DIR, f"{self.call_id}.wav"))
        cost = sum(((t.get("metrics") or {}).get("total_cost_inr") or 0) for t in self.turns)
        row = {"time": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "call_id": self.call_id, "seconds": round(time.time() - self.started_at, 1),
               "ended_because": self.end_reason, "who": self.meta, "turns": self.turns, "recording": f"{self.call_id}.wav" if rec else None,
               "cost_inr": round(cost, 4), "notes": notes}
        with open(CALL_LOG_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        try:  # also into the Dashboard's call store
            await asyncio.to_thread(self._save_to_store, notes, cost, rec)
        except Exception:
            logger.exception("phone: incoming call %s: saving it to the Dashboard failed", self.call_id)

    def _save_to_store(self, notes: dict | None, cost: float, rec: str | None) -> None:
        import call_store

        def ms(t, stage):
            return ((t.get("metrics") or {}).get(stage) or {}).get("latency_ms")

        turns = [{
            "caller": t.get("transcript"), "bot": t.get("reply_text"),
            "stt_ms": ms(t, "stt"), "llm_ms": ms(t, "llm"), "tts_ms": ms(t, "tts"),
            "total_ms": (t.get("metrics") or {}).get("total_latency_ms"),
            "cost_inr": (t.get("metrics") or {}).get("total_cost_inr"), "metrics": t.get("metrics"),
        } for t in self.turns if t.get("transcript") or t.get("reply_text")]
        who = self.meta or {}
        call_store.insert_call({
            "mode": "incoming", "agent": "Incoming call", "stt": self.o.get("stt_provider"), "llm": self.o.get("llm_provider"),
            "tts": self.o.get("tts_provider"), "voice": self.o.get("tts_provider"),
            "duration_s": round(time.time() - self.started_at, 1),
            "outcome": (notes or {}).get("outcome") if isinstance(notes, dict) else None,
            "notes": notes if isinstance(notes, dict) and "error" not in notes else None,
            "caller": who.get("callerno") or who.get("name") or None,
        }, turns, rec if rec and os.path.exists(rec) else None)


async def _wait_for_meta(call_uuid: str) -> dict:
    """The dialplan sends the UserEvent just before AudioSocket connects; allow a moment for it to arrive."""
    for _ in range(30):
        if call_uuid in CALL_META:
            return CALL_META.pop(call_uuid)[1]
        await asyncio.sleep(0.1)
    logger.warning("phone: no caller details arrived for %s (does the AMI user have 'user' in read=?)", call_uuid)
    return {}


async def _on_incoming_link(link: AudioSocketLink, self_port: int) -> None:
    cfg = settings()
    if len(INCOMING) >= cfg["incoming_max"]:
        logger.warning("phone: incoming call refused: %d calls already in progress", len(INCOMING))
        await link.close()
        return
    meta = await _wait_for_meta(link.call_uuid)
    session = IncomingCallSession(link, meta, load_profile(), ("127.0.0.1", self_port))
    INCOMING[session.call_id] = session
    try:
        await session.run()
    finally:
        INCOMING.pop(session.call_id, None)


async def _incoming_service() -> None:
    """Stays connected to Asterisk's manager port, listening for the dialplan's VoicebotCall
    events; retries quietly if Asterisk is not up yet."""
    first = True
    while True:
        cfg = settings()
        ami = AMI(cfg["ami_host"], cfg["ami_port"], cfg["ami_user"], cfg["ami_secret"])
        try:
            await asyncio.wait_for(ami.connect_and_login(), 5)
            SERVICE.update(listening=True, detail="listening for incoming calls")
            logger.info("phone: ready for incoming calls (AMI %s:%s, AudioSocket %s:%s)", cfg["ami_host"], cfg["ami_port"], cfg["as_bind"], cfg["as_port"])
            while True:
                block = await ami.events.get()
                if block.get("__disconnected__"):
                    break
                if block.get("Event") == "UserEvent" and block.get("UserEvent") == "VoicebotCall" and block.get("Uuid"):
                    now = time.monotonic()
                    for k in [k for k, (t, _) in CALL_META.items() if now - t > 60]:
                        CALL_META.pop(k, None)
                    CALL_META[block["Uuid"]] = (now, who_is_calling(block))
        except asyncio.CancelledError:
            await ami.close()
            raise
        except Exception as exc:
            SERVICE.update(listening=False, detail=f"waiting for Asterisk: {exc}")
            if first:
                logger.info("phone: incoming calls not available yet (%s); will keep trying", exc)
        finally:
            SERVICE["listening"] = False
            try:
                await ami.close()
            except Exception:
                pass
        first = False
        await asyncio.sleep(5)


async def start_incoming() -> None:
    """Called when the server starts: accept calls that arrive by themselves."""
    cfg = settings()
    if not cfg["accept_incoming"] or not cfg["ami_secret"]:
        SERVICE["detail"] = "off (PHONE_ACCEPT_INCOMING=0)" if not cfg["accept_incoming"] else "off (no AMI_SECRET)"
        logger.info("phone: incoming calls %s", SERVICE["detail"])
        return
    await HUB.ensure_started(cfg["as_bind"], cfg["as_port"])
    HUB.on_incoming = lambda link: _on_incoming_link(link, settings()["self_port"])
    SERVICE["task"] = asyncio.ensure_future(_incoming_service())


async def stop_incoming() -> None:
    if SERVICE.get("task"):
        SERVICE["task"].cancel()


def incoming_status() -> dict:
    return {"listening": SERVICE["listening"], "detail": SERVICE["detail"], "calls_now": len(INCOMING)}


# ---------------------------------------------------------------- routes (called from main.py)

async def handle_ui_socket(websocket: WebSocket) -> None:
    """The page's end of a call: it sends the same options as for a browser call and
    gets the same events back."""
    global ACTIVE
    await websocket.accept()

    async def send_ui(msg: dict) -> None:
        await websocket.send_json(msg)

    try:
        options = await websocket.receive_json()
    except Exception:
        await websocket.close()
        return
    if ACTIVE is not None:
        await websocket.send_json({"type": "error", "message": "A phone call is already in progress."})
        await websocket.close()
        return
    session = PhoneCallSession(options, send_ui, tuple(websocket.scope.get("server") or ("127.0.0.1", 8000)))
    ACTIVE = session
    run_task = asyncio.ensure_future(session.run())

    async def listen() -> None:
        try:
            while True:
                msg = await websocket.receive_json()
                if msg.get("type") == "hangup":
                    await session.hangup()
                    return
        except (WebSocketDisconnect, Exception):
            await session.hangup()  # the page went away: end the call

    listen_task = asyncio.ensure_future(listen())
    try:
        await asyncio.wait({run_task, listen_task}, return_when=asyncio.FIRST_COMPLETED)
        if not run_task.done():
            await session.hangup()
            await asyncio.wait_for(run_task, 10)
    finally:
        listen_task.cancel()
        ACTIVE = None
        try:
            await websocket.close()
        except Exception:
            pass


async def status(endpoint: str = "iphone") -> dict:
    """For the page's "Check phone" button: is Asterisk up, and is the phone registered?"""
    cfg = settings()
    out = {"asterisk": False, "registered": None, "detail": ""}
    if not cfg["ami_secret"]:
        out["detail"] = "No AMI secret configured (AMI_SECRET)."
        return out
    ami = AMI(cfg["ami_host"], cfg["ami_port"], cfg["ami_user"], cfg["ami_secret"])
    try:
        await asyncio.wait_for(ami.connect_and_login(), 3)
        out["asterisk"] = True
        contacts = await ami.contacts()
        if contacts is None:
            out["detail"] = "Asterisk is up, but this AMI user can't list phones; just try the call."
        else:
            mine = [c for c in contacts if c["name"].split(";")[0] == endpoint]  # contacts are named "iphone;@<hash>"
            out["registered"] = bool(mine)
            out["detail"] = f"{endpoint} is registered ({mine[0]['uri']})." if mine else f"{endpoint} is not registered: open the phone app and check its account."
    except Exception as exc:
        out["detail"] = f"Can't reach Asterisk ({cfg['ami_host']}:{cfg['ami_port']}): {exc}"
    finally:
        await ami.close()
    return out
