"""Shared HTTP retry helper for government site clients.

Italian government sites (Italgiure, GA, CeRDEF, CONSOB) are notoriously
unreliable. This module provides a simple retry-with-backoff wrapper around
httpx requests.

Every successful response is also noted as provenance for the current call
(`src.lib._sources`): the middleware turns the note into the answer's
`fonti_consultate` declaration. `dataset` is the stable source name the audit
policy uses (TOOL_SOURCES in `src/table_bindings.py`), so a fetcher that skips
the note shows up as a difference between observation and policy and the suite
fails on it.
"""

import asyncio
import re

import httpx

from . import _sources


def note_source(dataset: str, url: str | None) -> None:
    """Declare one online consult for the current call (no-op outside one)."""
    _sources.note(dataset, url)


#: The connection failed or was cut: a second try usually works. A source that is slow to
#: answer (read timeout) is not here: trying again would double an already long wait.
CONNECTION_DROPPED = (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadError, httpx.RemoteProtocolError)


class SourceBlocked(httpx.TransportError):
    """The site answered with its anti-bot check instead of the page.

    Such a page comes with HTTP 200, so a client that parses it finds no results, or takes
    its text for the document. It is a transport error: the callers that report an
    unreachable source report this too. Never retried, never worked around.
    """


_BLOCKED_MESSAGE = (
    "il sito rifiuta gli accessi automatici da questo server e chiede una verifica CAPTCHA: "
    "il contenuto non e' stato letto (non equivale a zero risultati)"
)
# Radware Bot Manager, the page www.consob.it serves to cloud servers (read on 2027-01-01):
# "...but your activity and behavior on this site made us think that you are a bot."
_BOT_WALL_TEXT = re.compile(r"made us think that you are a bot", re.I)
_BOT_WALL_HOST = "perfdrive.com"
# The check is a small page: a long document that quotes the sentence is not one.
_BOT_WALL_MAX_LENGTH = 100_000


def _is_bot_wall(resp) -> bool:
    host = getattr(getattr(resp, "url", None), "host", None)
    if isinstance(host, str) and (host == _BOT_WALL_HOST or host.endswith("." + _BOT_WALL_HOST)):
        return True
    content = getattr(resp, "content", None)
    if isinstance(content, bytes):
        if len(content) > _BOT_WALL_MAX_LENGTH or content.startswith(b"%PDF"):
            return False
        text = content.decode("utf-8", "replace")
    else:
        text = getattr(resp, "text", None)
        if not isinstance(text, str) or len(text) > _BOT_WALL_MAX_LENGTH:
            return False
    return _BOT_WALL_TEXT.search(re.sub(r"(?:<[^<>]*>|\s)+", " ", text)) is not None


def describe_error(exc: Exception) -> str:
    """Text of an error for the user: httpx timeouts have an empty message."""
    if str(exc):
        return str(exc)
    if isinstance(exc, httpx.TimeoutException):
        return "la fonte non ha risposto in tempo: riprovare tra qualche minuto"
    return type(exc).__name__


async def retry_request(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    dataset: str = "",
    max_retries: int = 2,
    backoff_base: float = 1.0,
    retry_on: "tuple[type[httpx.TransportError], ...]" = (httpx.TransportError,),
    total_timeout: float | None = None,
    **kwargs,
) -> httpx.Response:
    """HTTP request with retry and exponential backoff.

    Retries on transport errors (connection, timeout) and 5xx status codes. `retry_on`
    narrows the transport errors retried, e.g. to `CONNECTION_DROPPED`.
    Does NOT retry on 4xx (client errors are not transient). On success, notes
    the consult as provenance for the current call when `dataset` is given.

    `total_timeout` (seconds) bounds the whole call, attempts and pauses included: the MCP
    client gives up after 60 seconds and the user would see no explanation at all.
    An anti-bot page raises `SourceBlocked` at once and is not noted as a consult.

    Returns the successful response or re-raises the last exception.
    """
    if total_timeout is not None:
        try:
            return await asyncio.wait_for(
                retry_request(
                    client, method, url, dataset=dataset, max_retries=max_retries,
                    backoff_base=backoff_base, retry_on=retry_on, **kwargs,
                ),
                total_timeout,
            )
        except asyncio.TimeoutError:
            raise httpx.ReadTimeout(f"la fonte non ha risposto entro {total_timeout:g} secondi") from None

    last_exc: Exception | None = None
    for attempt in range(max_retries + 1):
        try:
            fn = getattr(client, method.lower())
            resp = await fn(url, **kwargs)
            if _is_bot_wall(resp):
                raise SourceBlocked(_BLOCKED_MESSAGE)
            resp.raise_for_status()
            if dataset:
                note_source(dataset, str(resp.url) if hasattr(resp, "url") else url)
            return resp
        except (httpx.TransportError, httpx.HTTPStatusError) as exc:
            if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code < 500:
                raise
            if isinstance(exc, SourceBlocked):
                raise
            if isinstance(exc, httpx.TransportError) and not isinstance(exc, retry_on):
                raise
            last_exc = exc
            if attempt < max_retries:
                await asyncio.sleep(backoff_base * (2 ** attempt))
    raise last_exc  # type: ignore[misc]
