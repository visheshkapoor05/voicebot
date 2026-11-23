"""Asterisk AudioSocket protocol server.

Protocol (https://docs.asterisk.org/Configuration/Channel-Drivers/AudioSocket/):
each packet is a 3-byte header (1-byte type, 2-byte big-endian length) followed
by `length` bytes of payload.

  0x00  hangup           (zero-length payload)
  0x01  uuid             (16-byte binary UUID, sent once at connection start)
  0x03  dtmf             (1-byte ascii digit)
  0x10  audio            (signed linear 16-bit, 8kHz, mono PCM, little-endian)
  0xff  error            (optional 1-byte app-specific code)

Only one call is handled at a time, per the project's local-MVP scope.
"""

from __future__ import annotations

import asyncio
import audioop
import logging
import uuid as uuid_mod

logger = logging.getLogger("ai_phone_agent.audio")

TYPE_HANGUP = 0x00
TYPE_UUID = 0x01
TYPE_DTMF = 0x03
TYPE_AUDIO = 0x10
TYPE_ERROR = 0xFF

SAMPLE_RATE = 8000
SAMPLE_WIDTH = 2
FRAME_MS = 20
FRAME_BYTES = SAMPLE_RATE * SAMPLE_WIDTH * FRAME_MS // 1000  # 320 bytes/frame


class CallHungUp(Exception):
    """Raised when the far end hangs up or the TCP connection drops."""


class AudioSocketConnection:
    """Wraps one accepted AudioSocket TCP connection for a single call."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self._reader = reader
        self._writer = writer
        self.call_uuid: uuid_mod.UUID | None = None
        self._incoming: asyncio.Queue[bytes | None] = asyncio.Queue()
        self._hung_up = asyncio.Event()
        self._playback_task: asyncio.Task | None = None
        self._reader_task = asyncio.ensure_future(self._read_loop())

    async def _read_loop(self) -> None:
        try:
            while True:
                header = await self._reader.readexactly(3)
                pkt_type = header[0]
                length = int.from_bytes(header[1:3], "big")
                payload = await self._reader.readexactly(length) if length else b""

                if pkt_type == TYPE_UUID:
                    self.call_uuid = uuid_mod.UUID(bytes=payload)
                    logger.info("AudioSocket connected, call uuid=%s", self.call_uuid)
                elif pkt_type == TYPE_AUDIO:
                    await self._incoming.put(payload)
                elif pkt_type == TYPE_HANGUP:
                    logger.info("received hangup packet")
                    break
                elif pkt_type == TYPE_DTMF:
                    logger.info("received DTMF digit: %s", payload.decode(errors="replace"))
                elif pkt_type == TYPE_ERROR:
                    logger.warning("AudioSocket error packet: %r", payload)
        except (asyncio.IncompleteReadError, ConnectionResetError):
            logger.info("AudioSocket connection closed by peer")
        finally:
            self._hung_up.set()
            # Unblock anything waiting on the queue with an end-of-stream sentinel.
            # Deliberately None rather than b"" so it can never be confused with a
            # legitimate (if unusual) zero-length audio packet already queued ahead
            # of it -- listen_utterance must drain real audio before treating this
            # as a hangup.
            await self._incoming.put(None)

    @property
    def hung_up(self) -> bool:
        return self._hung_up.is_set()

    def drain_incoming(self) -> None:
        """Discard any buffered mic audio (e.g. leftover from during our own playback)."""
        while not self._incoming.empty():
            self._incoming.get_nowait()

    async def listen_utterance(
        self,
        max_wait_seconds: float = 12.0,
        silence_ms: int = 700,
        max_utterance_ms: int = 15000,
        energy_threshold: int = 400,
    ) -> bytes:
        """Collect mic audio until the caller pauses, times out, or hangs up.

        Uses simple RMS-based end-pointing: waits for at least one frame whose
        energy clears `energy_threshold`, then stops `silence_ms` after energy
        drops back below it. Returns b"" if nothing but silence was captured
        (callers should skip STT in that case, per FR-03).
        """
        frames: list[bytes] = []
        silence_run_ms = 0
        speech_started = False
        elapsed_ms = 0
        frame_ms = FRAME_MS

        while True:
            try:
                payload = await asyncio.wait_for(self._incoming.get(), timeout=max_wait_seconds)
            except asyncio.TimeoutError:
                break
            if payload is None:
                # End of stream. Any real audio queued ahead of this sentinel has
                # already been consumed above, so if speech never started this is
                # a genuine hangup; otherwise just treat it as end-of-utterance.
                if not speech_started:
                    raise CallHungUp()
                break

            frames.append(payload)
            elapsed_ms += frame_ms
            energy = audioop.rms(payload, SAMPLE_WIDTH)

            if energy >= energy_threshold:
                speech_started = True
                silence_run_ms = 0
            elif speech_started:
                silence_run_ms += frame_ms
                if silence_run_ms >= silence_ms:
                    break

            if elapsed_ms >= max_utterance_ms:
                logger.info("max utterance length reached")
                break

        if not speech_started:
            return b""
        return b"".join(frames)

    async def play(self, pcm_audio: bytes) -> None:
        """Play PCM audio to the caller, cancelling any playback already in flight
        so a stale response can never talk over a new one (FR-02)."""
        await self.stop_playback()
        self._playback_task = asyncio.ensure_future(self._play_frames(pcm_audio))
        try:
            await self._playback_task
        except asyncio.CancelledError:
            pass

    async def stop_playback(self) -> None:
        if self._playback_task and not self._playback_task.done():
            self._playback_task.cancel()
            try:
                await self._playback_task
            except asyncio.CancelledError:
                pass
        self._playback_task = None

    async def _play_frames(self, pcm_audio: bytes) -> None:
        for offset in range(0, len(pcm_audio), FRAME_BYTES):
            chunk = pcm_audio[offset : offset + FRAME_BYTES]
            if len(chunk) < FRAME_BYTES:
                chunk = chunk + b"\x00" * (FRAME_BYTES - len(chunk))
            header = bytes([TYPE_AUDIO]) + len(chunk).to_bytes(2, "big")
            self._writer.write(header + chunk)
            await self._writer.drain()
            await asyncio.sleep(FRAME_MS / 1000)

    async def close(self) -> None:
        await self.stop_playback()
        self._reader_task.cancel()
        try:
            self._writer.close()
            await self._writer.wait_closed()
        except Exception:
            pass


class AudioSocketServer:
    """Accepts exactly one AudioSocket connection at a time."""

    def __init__(self, host: str, port: int):
        self._host = host
        self._port = port
        self._server: asyncio.base_events.Server | None = None
        self._connection_future: asyncio.Future[AudioSocketConnection] | None = None

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._on_client, self._host, self._port)
        logger.info("AudioSocket server listening on %s:%s", self._host, self._port)

    async def _on_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        conn = AudioSocketConnection(reader, writer)
        if self._connection_future and not self._connection_future.done():
            self._connection_future.set_result(conn)

    async def wait_for_connection(self, timeout_seconds: float) -> AudioSocketConnection:
        self._connection_future = asyncio.get_event_loop().create_future()
        try:
            return await asyncio.wait_for(self._connection_future, timeout=timeout_seconds)
        except asyncio.TimeoutError:
            raise CallHungUp("no AudioSocket connection within timeout (call likely not answered)")

    async def stop(self) -> None:
        if self._server:
            self._server.close()
            await self._server.wait_closed()
