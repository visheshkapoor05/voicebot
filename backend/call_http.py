"""One HTTP client per call, for the LLM streams (Gemma 4 / Sarvam / Gemini / Groq / Cerebras).

Before this, every turn opened a new HTTPS connection to the model's API (TCP + TLS handshake,
roughly 100-300 ms) and closed it again. Now a call opens one client when it starts, every turn of
that call reuses its warm connection, and the client is closed when the call ends.

Isolation between simultaneous calls: the client lives in a ContextVar. Each call runs in its own
asyncio task, and tasks copy the context they were started from, so a call (and every task it
starts) only ever sees its own client, never another call's.

No leaks: call_session() closes the client in `finally`, so it is closed however the call ends
(hang-up, error, cancelled task, server shutdown). OPEN holds the clients that are open right now;
/api/health reports how many, so a leak would show up as a number that never goes back to the
number of calls in progress. Anything that runs after its call has ended (a late background task)
finds the client closed and uses a one-off client instead, which is closed right after.
"""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging

import httpx

logger = logging.getLogger("voicebot")

_CURRENT: contextvars.ContextVar[httpx.AsyncClient | None] = contextvars.ContextVar("call_http_client", default=None)
OPEN: set[httpx.AsyncClient] = set()

# Per call: a few connections at most (one per model API host in practice), kept alive between
# turns. keepalive_expiry is longer than a caller's typical pause so the connection is still warm.
_LIMITS = httpx.Limits(max_connections=8, max_keepalive_connections=4, keepalive_expiry=120.0)
_DEFAULT_TIMEOUT = 30.0  # each request passes its own timeout; this is only the fallback

# Model API hosts, to open the connection while the call is starting rather than on its first turn.
_WARM_URL = {
    "gemma4": "https://api.sarvam.ai/",
    "sarvam": "https://api.sarvam.ai/",
    "gemini": "https://generativelanguage.googleapis.com/",
}


@contextlib.asynccontextmanager
async def call_session():
    """Wrap a whole call in this. Opens the call's client and always closes it at the end."""
    client = httpx.AsyncClient(timeout=_DEFAULT_TIMEOUT, limits=_LIMITS)
    OPEN.add(client)
    token = _CURRENT.set(client)
    try:
        yield client
    finally:
        _CURRENT.reset(token)
        OPEN.discard(client)
        try:
            await client.aclose()
        except Exception:
            logger.exception("call_http: closing a call's client failed")


@contextlib.asynccontextmanager
async def client():
    """The current call's client, or (outside a call, or after it ended) a one-off client that is
    closed when the block ends. Pass a per-request timeout to .stream()/.post()."""
    current = _CURRENT.get()
    if current is not None and not current.is_closed:
        yield current
        return
    async with httpx.AsyncClient(timeout=_DEFAULT_TIMEOUT) as one_off:
        yield one_off


def warm(llm_provider: str) -> None:
    """Opens the connection to the model's API in the background, so the first turn doesn't pay
    for the handshake either. Best effort: any error is ignored, and it never outlives the call
    (closing the call's client ends it)."""
    current = _CURRENT.get()
    url = _WARM_URL.get(llm_provider)
    if current is None or url is None:
        return

    async def _go():
        try:
            await current.head(url, timeout=5.0)
        except Exception:
            pass

    task = asyncio.ensure_future(_go())
    _WARMING.add(task)
    task.add_done_callback(_WARMING.discard)


_WARMING: set[asyncio.Future] = set()  # keeps the warm-up tasks referenced until they finish
