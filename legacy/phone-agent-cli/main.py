"""Entry point: originates the call via Asterisk AMI, bridges it to the
AudioSocket server, and runs the Sarvam STT -> LLM -> TTS conversation loop
until either party ends the call.

Run: python main.py
Config is read entirely from the environment / .env (see .env.example).
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import time
import uuid
from dataclasses import dataclass

from dotenv import load_dotenv

from audio_handler import AudioSocketServer, CallHungUp
from conversation import CLOSING_LINE, Conversation
from sarvam_client import SarvamAPIError, SarvamClient, SarvamConfig

logger = logging.getLogger("ai_phone_agent")


@dataclass
class Config:
    dest_number: str
    sip_trunk_endpoint: str  # e.g. "PJSIP/mytrunk" -- dials as f"{endpoint}/{dest_number}"
    dialplan_context: str
    ami_host: str
    ami_port: int
    ami_username: str
    ami_secret: str
    audiosocket_bind_host: str
    audiosocket_port: int
    audiosocket_advertise_host: str
    max_call_duration_seconds: int
    answer_timeout_seconds: int
    greeting_text: str
    sarvam: SarvamConfig

    @classmethod
    def from_env(cls) -> "Config":
        def _require(name: str) -> str:
            value = os.environ.get(name, "").strip()
            if not value:
                raise SystemExit(f"Missing required env var: {name}")
            return value

        return cls(
            dest_number=_require("DEST_NUMBER"),
            sip_trunk_endpoint=os.environ.get("SIP_TRUNK_ENDPOINT", "PJSIP/mytrunk"),
            dialplan_context=os.environ.get("DIALPLAN_CONTEXT", "ai-agent-outbound"),
            ami_host=os.environ.get("AMI_HOST", "127.0.0.1"),
            ami_port=int(os.environ.get("AMI_PORT", "5038")),
            ami_username=os.environ.get("AMI_USERNAME", "ai-agent"),
            ami_secret=_require("AMI_SECRET"),
            audiosocket_bind_host=os.environ.get("AUDIOSOCKET_BIND_HOST", "0.0.0.0"),
            audiosocket_port=int(os.environ.get("AUDIOSOCKET_PORT", "9001")),
            audiosocket_advertise_host=os.environ.get("AUDIOSOCKET_ADVERTISE_HOST", "127.0.0.1"),
            max_call_duration_seconds=int(os.environ.get("MAX_CALL_DURATION_SECONDS", "180")),
            answer_timeout_seconds=int(os.environ.get("ANSWER_TIMEOUT_SECONDS", "30")),
            greeting_text=os.environ.get(
                "GREETING_TEXT", "Namaste! Main aapka AI assistant hoon. Aap kaise hain?"
            ),
            sarvam=SarvamConfig(
                api_key=_require("SARVAM_API_KEY"),
                stt_model=os.environ.get("SARVAM_STT_MODEL", "saaras:v4"),
                stt_language=os.environ.get("SARVAM_STT_LANGUAGE", "hi-IN"),
                chat_model=os.environ.get("SARVAM_CHAT_MODEL", "sarvam-105b-conversations"),
                tts_model=os.environ.get("SARVAM_TTS_MODEL", "bulbul:v2"),
                tts_language=os.environ.get("SARVAM_TTS_LANGUAGE", "hi-IN"),
                tts_speaker=os.environ.get("SARVAM_TTS_SPEAKER", "shubh"),
            ),
        )


class AMIError(RuntimeError):
    """Raised on AMI login failure or an Originate the dialer rejects outright."""


class AMIClient:
    """Minimal Asterisk Manager Interface client: just enough to log in,
    originate a call into a dialplan context, and watch for the events that
    tell us whether it was answered, busy, failed, or disconnected (FR-01)."""

    def __init__(self, host: str, port: int, username: str, secret: str):
        self._host = host
        self._port = port
        self._username = username
        self._secret = secret
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._events: asyncio.Queue[dict] = asyncio.Queue()
        self._pump_task: asyncio.Task | None = None

    async def connect_and_login(self) -> None:
        self._reader, self._writer = await asyncio.open_connection(self._host, self._port)
        await self._reader.readline()  # banner line, e.g. "Asterisk Call Manager/x.y.z"
        self._pump_task = asyncio.ensure_future(self._pump())
        resp = await self._send_action(
            {"Action": "Login", "Username": self._username, "Secret": self._secret}
        )
        if resp.get("Response") != "Success":
            raise AMIError(f"AMI login failed: {resp.get('Message', 'unknown error')}")
        logger.info("AMI login successful")

    async def _pump(self) -> None:
        """Continuously parse AMI's blank-line-delimited key:value blocks."""
        assert self._reader is not None
        block: dict[str, str] = {}
        try:
            while True:
                line = await self._reader.readline()
                if not line:
                    break
                line = line.decode(errors="replace").rstrip("\r\n")
                if not line:
                    if block:
                        await self._events.put(block)
                        block = {}
                    continue
                if ":" in line:
                    key, _, value = line.partition(":")
                    block[key.strip()] = value.strip()
        except (asyncio.IncompleteReadError, ConnectionResetError):
            pass
        finally:
            await self._events.put({"__disconnected__": "true"})

    async def _send_action(self, fields: dict) -> dict:
        assert self._writer is not None
        lines = "".join(f"{k}: {v}\r\n" for k, v in fields.items()) + "\r\n"
        self._writer.write(lines.encode())
        await self._writer.drain()
        return await self._next_response()

    async def _next_response(self) -> dict:
        while True:
            block = await self._events.get()
            if "Response" in block:
                return block
            # Not a direct response (an unsolicited Event) -- put it back for
            # whoever's watching the event stream and keep waiting.
            await self._events.put(block)
            await asyncio.sleep(0)

    async def originate(
        self,
        channel: str,
        context: str,
        exten: str,
        variables: dict[str, str],
        timeout_ms: int,
    ) -> str:
        """Send an async Originate. Returns the ActionID to correlate events with."""
        action_id = str(uuid.uuid4())
        var_str = ",".join(f"{k}={v}" for k, v in variables.items())
        fields = {
            "Action": "Originate",
            "ActionID": action_id,
            "Channel": channel,
            "Context": context,
            "Exten": exten,
            "Priority": "1",
            "Async": "true",
            "Timeout": str(timeout_ms),
        }
        if var_str:
            fields["Variable"] = var_str
        resp = await self._send_action(fields)
        if resp.get("Response") != "Success":
            raise AMIError(f"Originate rejected: {resp.get('Message', 'unknown error')}")
        return action_id

    async def wait_for_call_outcome(self, action_id: str, timeout_seconds: float) -> str:
        """Watch events until we see this Originate's OriginateResponse.
        Returns one of: "answered", "busy", "failed", "no-answer", "disconnected"."""
        deadline = asyncio.get_event_loop().time() + timeout_seconds
        while True:
            remaining = deadline - asyncio.get_event_loop().time()
            if remaining <= 0:
                return "no-answer"
            try:
                block = await asyncio.wait_for(self._events.get(), timeout=remaining)
            except asyncio.TimeoutError:
                return "no-answer"

            if block.get("__disconnected__"):
                return "disconnected"
            if block.get("Event") == "OriginateResponse" and block.get("ActionID") == action_id:
                # Reason-code mapping is best-effort and varies a bit by Asterisk
                # version (4=Answered and 5=Busy are the commonly documented
                # values). This result is only used for logging -- the actual
                # "answered" determination the call loop relies on is whether
                # the AudioSocket connection shows up, checked by the caller.
                reason = block.get("Reason", "")
                if block.get("Response") == "Success" and reason == "4":
                    return "answered"
                if (block.get("Response") or "").lower() == "failure":
                    return "failed"
                return "busy" if reason == "5" else "no-answer"

    async def close(self) -> None:
        if self._writer:
            try:
                await self._send_action({"Action": "Logoff"})
            except Exception:
                pass
            self._writer.close()
        if self._pump_task:
            self._pump_task.cancel()


async def run_conversation_loop(conn, client: SarvamClient, config: Config) -> None:
    convo = Conversation()
    start_time = time.monotonic()
    turn_count = 0

    greeting_pcm = client.synthesize(config.greeting_text)
    await conn.play(greeting_pcm)
    convo.add_assistant(config.greeting_text)

    while True:
        if time.monotonic() - start_time >= config.max_call_duration_seconds:
            logger.info("max call duration reached, closing out")
            await conn.play(client.synthesize(CLOSING_LINE))
            return

        conn.drain_incoming()
        pcm = await conn.listen_utterance()
        if not pcm:
            logger.info("silence / empty utterance, skipping STT call")
            continue

        t0 = time.monotonic()
        try:
            transcript = client.transcribe(pcm)
        except SarvamAPIError as exc:
            logger.error("STT failed: %s", exc)
            continue
        if not transcript:
            continue

        turn_count += 1
        logger.info("user said: %s", transcript)
        convo.add_user(transcript)

        if Conversation.is_goodbye(transcript):
            await conn.play(client.synthesize(CLOSING_LINE))
            logger.info("call ended by caller goodbye after %d turn(s)", turn_count)
            return

        try:
            reply = client.chat(convo.messages())
        except SarvamAPIError as exc:
            logger.error("LLM failed: %s", exc)
            reply = "Mujhe samajhne me thodi dikkat hui, kya aap phir se bol sakte hain?"
        convo.add_assistant(reply)

        try:
            reply_pcm = client.synthesize(reply)
        except SarvamAPIError as exc:
            logger.error("TTS failed: %s", exc)
            continue

        latency_ms = (time.monotonic() - t0) * 1000
        logger.info("assistant replied in %.0fms: %s", latency_ms, reply)
        await conn.play(reply_pcm)


async def main_async() -> int:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    load_dotenv()
    config = Config.from_env()
    client = SarvamClient(config.sarvam)

    server = AudioSocketServer(config.audiosocket_bind_host, config.audiosocket_port)
    await server.start()

    ami = AMIClient(config.ami_host, config.ami_port, config.ami_username, config.ami_secret)
    await ami.connect_and_login()

    call_uuid = uuid.uuid4()
    channel = f"{config.sip_trunk_endpoint}/{config.dest_number}"
    advertise = f"{config.audiosocket_advertise_host}:{config.audiosocket_port}"
    logger.info("originating %s -> context %s", channel, config.dialplan_context)

    try:
        action_id = await ami.originate(
            channel=channel,
            context=config.dialplan_context,
            exten="s",
            variables={"AUDIOSOCKET_UUID": str(call_uuid), "AUDIOSOCKET_HOST_PORT": advertise},
            timeout_ms=config.answer_timeout_seconds * 1000,
        )
    except AMIError as exc:
        logger.error("could not originate call: %s", exc)
        await ami.close()
        await server.stop()
        return 1

    outcome_task = asyncio.ensure_future(
        ami.wait_for_call_outcome(action_id, config.answer_timeout_seconds)
    )
    connection_task = asyncio.ensure_future(
        server.wait_for_connection(config.answer_timeout_seconds)
    )

    done, pending = await asyncio.wait(
        {outcome_task, connection_task}, return_when=asyncio.FIRST_COMPLETED
    )

    conn = None
    if connection_task in done and not connection_task.exception():
        conn = connection_task.result()
    else:
        outcome = "failed"
        if outcome_task in done and not outcome_task.exception():
            outcome = outcome_task.result()
        logger.error("call did not connect to AudioSocket (outcome=%s)", outcome)
        for task in pending:
            task.cancel()
        await ami.close()
        await server.stop()
        return 1

    for task in pending:
        task.cancel()

    logger.info("call answered and bridged, starting conversation loop")
    try:
        await run_conversation_loop(conn, client, config)
    except CallHungUp:
        logger.info("caller hung up")
    finally:
        await conn.close()
        await ami.close()
        await server.stop()

    return 0


def main() -> int:
    try:
        return asyncio.run(main_async())
    except KeyboardInterrupt:
        logger.info("interrupted")
        return 130


if __name__ == "__main__":
    sys.exit(main())
