"""Transport evidence: what one call's HTTP exchanges actually answered.

The SDKs and provider packages the library calls do not check response status or shape themselves,
and they cache what they parse. To classify an outcome (failed request / valid empty / malformed)
the library therefore watches the transport each of them uses and, on its own call paths, rejects
bad responses *before* they are parsed or cached.

Global installation points (one per transport, installed once per process, never uninstalled):

- ``requests.Session.request`` — wraps the method so every exchange (OECD provider, akshare SDK)
  is recorded with its status, body and JSON payload after the response arrived.
- ``aiohttp.ClientResponse._body`` (a descriptor on the class) — the single place ``read()``,
  ``text()`` and ``json()`` deliver a body; and the ``text``/``json``/``read`` methods of
  ``aiohttp_client_cache.CachedResponse``, the object a ``CachedSession`` hit returns. This covers
  network responses *and* provider cache hits alike.

Per-call scope: evidence is recorded into a :class:`contextvars.ContextVar` that each
``observe_requests()`` / ``observe_aiohttp()`` block sets for itself and resets on exit.
``asyncio.to_thread`` copies the context into the worker thread, so SDK calls made there attribute
to the right call, and concurrent ``api.fetch`` calls never see each other's responses. The
evidence list is a local object owned by the call scope; it is never attached to a public
exception (callers pass only the *classification* onward, see
``openbb_finance.executor.run_provider_fetcher``).

Validation: a block may pass ``validate(exchange)``; it runs as soon as a body is recorded and may
raise, which rejects the exchange inside the HTTP layer — before the SDK/provider parses it and
therefore before anything malformed can be cached. Without a validator nothing here changes what
the transport returns.
"""

from __future__ import annotations

import contextlib
import contextvars
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any


#: One observed HTTP exchange (requests or aiohttp).
@dataclass
class HttpExchange:
    status: int
    #: Decoded JSON when the body was JSON, else ``None``.
    payload: Any = None
    #: Raw body text (always captured when decodable).
    text: str = ""
    url: str = ""


@dataclass
class TransportEvidence:
    """Everything one call observed, in request order.

    ``validate`` (optional) is a per-call guard the observers run as soon as a response body is
    available, *before* the SDK / provider that made the request gets to see it. Raising from it
    rejects the exchange at the HTTP layer, so nothing malformed is ever parsed — and therefore never
    cached (OECD persists the parsed frame, AKShare memoizes the parsed mark table, ``CachedSession``
    stores a body only after a successful ``read()``). This closes the window in which a concurrent
    call could read a poisoned cache entry before the library rejected it.
    """

    requests: list[HttpExchange] = field(default_factory=list)
    aiohttp: list[HttpExchange] = field(default_factory=list)
    validate: Callable[[HttpExchange], None] | None = None
    _seen_aiohttp: list[tuple[int, str]] = field(default_factory=list)

    def _record(self, bucket: list[HttpExchange], exchange: HttpExchange, *, response_id: int | None = None) -> None:
        """Record one exchange. ``response_id`` (aiohttp only) identifies the response object whose
        body is being read: the same response read through ``text()`` and then ``read()`` is one
        exchange, recorded once. ``requests`` exchanges are never de-duplicated — every
        ``Session.request`` call is a distinct round trip (pagination re-uses a URL with a different
        body, so a later page's failure must never be mistaken for an earlier page's success)."""
        if response_id is not None:
            key = (response_id, exchange.text)
            if key in self._seen_aiohttp:
                return
            self._seen_aiohttp.append(key)
        bucket.append(exchange)
        if self.validate is not None:
            self.validate(exchange)

    def all(self) -> list[HttpExchange]:
        return [*self.requests, *self.aiohttp]

    def any_http_error(self) -> int | None:
        """First HTTP error status observed (≥400), else ``None``."""
        return next((exchange.status for exchange in self.all() if exchange.status >= 400), None)


_EVIDENCE: contextvars.ContextVar[TransportEvidence | None] = contextvars.ContextVar(
    "openbb_transport_evidence", default=None
)

_INSTALL_LOCK = threading.Lock()
_REQUESTS_WRAPPED = False
_AIOHTTP_WRAPPED = False


def _current() -> TransportEvidence | None:
    return _EVIDENCE.get()


# --------------------------------------------------------------------------- #
# requests
# --------------------------------------------------------------------------- #


def install_requests_observer() -> None:
    """Wrap ``requests.Session.request`` exactly once per process (thread-safe) to record exchanges
    for the current task. Re-entrant and idempotent: concurrent first installs wrap once."""
    global _REQUESTS_WRAPPED
    if _REQUESTS_WRAPPED:
        return
    with _INSTALL_LOCK:
        if _REQUESTS_WRAPPED:
            return
        import requests

        original = requests.Session.request

        def observe(self, method, url, **kwargs):
            response = original(self, method, url, **kwargs)
            evidence = _current()
            if evidence is not None:
                status = int(getattr(response, "status_code", 0) or 0)
                try:
                    text = response.text or ""
                except Exception:  # noqa: BLE001 — undecodable body
                    text = ""
                payload: Any = None
                if status < 400:
                    try:
                        payload = response.json()
                    except Exception:  # noqa: BLE001 — non-JSON body
                        payload = None
                evidence._record(
                    evidence.requests, HttpExchange(status=status, payload=payload, text=text, url=str(url))
                )
            return response

        observe.__openbb_observer__ = "requests"  # type: ignore[attr-defined]
        requests.Session.request = observe  # type: ignore[method-assign]
        _REQUESTS_WRAPPED = True


# --------------------------------------------------------------------------- #
# aiohttp
# --------------------------------------------------------------------------- #


def install_aiohttp_observer() -> None:
    """Record every ``aiohttp`` response body the provider obtains, exactly once per process (thread-safe).

    Hooked on ``ClientResponse._body`` — the one place ``read()``, ``text()`` and ``json()`` all go
    through — rather than on ``ClientSession._request``: a ``CachedSession`` hit returns the stored
    response without reaching the base ``_request``, but the caller still gets the body, so cache hits
    and network responses are observed alike and the empty/malformed verdict is identical on both paths.
    """
    global _AIOHTTP_WRAPPED
    if _AIOHTTP_WRAPPED:
        return
    with _INSTALL_LOCK:
        if _AIOHTTP_WRAPPED:
            return
        import aiohttp

        def record(self, body) -> None:
            evidence = _current()
            if evidence is not None and body is not None:
                try:
                    text = (
                        body.decode(self.get_encoding() or "utf-8", errors="replace")
                        if isinstance(body, bytes)
                        else str(body)
                    )
                except Exception:  # noqa: BLE001 — undecodable body: cannot be classified as empty
                    text = "\x00undecodable"
                evidence._record(
                    evidence.aiohttp,
                    HttpExchange(status=int(self.status), payload=None, text=text, url=str(self.url)),
                    response_id=id(self),
                )

        class _ObservedBody:
            """Descriptor replacing ``ClientResponse._body``: per-instance storage + one record per body."""

            def __get__(self, instance, owner):
                return None if instance is None else instance.__dict__.get("_openbb_body")

            def __set__(self, instance, value):
                instance.__dict__["_openbb_body"] = value
                if value is not None:
                    record(instance, value)

        descriptor = _ObservedBody()
        descriptor.__openbb_observer__ = "aiohttp"  # type: ignore[attr-defined]
        aiohttp.ClientResponse._body = descriptor  # type: ignore[attr-defined]

        # Cache hits: ``aiohttp_client_cache`` answers from its store with a ``CachedResponse`` (an attrs
        # slots class, so the descriptor above cannot cover it); record at its read methods instead.
        try:
            from aiohttp_client_cache import CachedResponse
        except Exception:  # noqa: BLE001 — caching layer absent: network path only
            CachedResponse = None  # type: ignore[assignment,misc]
        if CachedResponse is not None:

            def _wrap(method_name: str):
                original_method = getattr(CachedResponse, method_name)

                async def observed(self, *args, **kwargs):
                    result = await original_method(self, *args, **kwargs)
                    evidence = _current()
                    if evidence is not None:
                        body = getattr(self, "_body", None)
                        text = (
                            body.decode("utf-8", errors="replace")
                            if isinstance(body, bytes)
                            else (str(body) if body else "")
                        )
                        evidence._record(
                            evidence.aiohttp,
                            HttpExchange(
                                status=int(getattr(self, "status", 0) or 0),
                                payload=None,
                                text=text,
                                url=str(getattr(self, "url", "")),
                            ),
                            response_id=id(self),
                        )
                    return result

                observed.__openbb_observer__ = "aiohttp"  # type: ignore[attr-defined]
                setattr(CachedResponse, method_name, observed)

            for _name in ("text", "json", "read"):
                _wrap(_name)
        _AIOHTTP_WRAPPED = True


# --------------------------------------------------------------------------- #
# Call-scoped blocks
# --------------------------------------------------------------------------- #


@contextlib.contextmanager
def observe_requests(validate: Callable[[HttpExchange], None] | None = None) -> Iterator[TransportEvidence]:
    """Record every ``requests`` exchange made *by this task* inside the block.

    ``validate(exchange)`` may raise to reject a response at the HTTP layer before the caller sees it.
    """
    install_requests_observer()
    evidence = TransportEvidence(validate=validate)
    token = _EVIDENCE.set(evidence)
    try:
        yield evidence
    finally:
        _EVIDENCE.reset(token)


@contextlib.contextmanager
def observe_aiohttp(validate: Callable[[HttpExchange], None] | None = None) -> Iterator[TransportEvidence]:
    """Record every ``aiohttp`` exchange made *by this task* inside the block.

    ``validate(exchange)`` may raise to reject a response at the HTTP layer before the caller sees it.
    """
    install_aiohttp_observer()
    evidence = TransportEvidence(validate=validate)
    token = _EVIDENCE.set(evidence)
    try:
        yield evidence
    finally:
        _EVIDENCE.reset(token)


# --------------------------------------------------------------------------- #
# Classification helpers
# --------------------------------------------------------------------------- #


#: Which "no data" JSON documents an endpoint legitimately answers with.
EASTMONEY_JSON_SHAPES = (
    "eastmoney"  # clist / stock/get: ``{"data": {"diff": []}}``, ``{"data": {"list": []}}``, ``{"data": {}}``
)
SINA_JSON_SHAPES = "sina"  # getHQFuturesData: a bare ``[]``


def is_json_empty_shape(payload: Any, *, endpoint: str = EASTMONEY_JSON_SHAPES) -> bool:
    """The documented "no data" JSON shapes of one endpoint family.

    ``EASTMONEY_JSON_SHAPES``: ``{"data": {"diff": []}}`` / ``{"data": {"list": []}}`` (list pages) or
    ``{"data": {}}`` (per-symbol quote: no quote for the symbol). ``SINA_JSON_SHAPES``: a bare ``[]``
    (the realtime contracts document is a list; an object here is not something the SDK reads).
    Anything else — ``{"error": ...}`` with or without a ``data`` key, ``{"data": null}``, an object
    of the other family's shape, a scalar — is *not* a documented empty response: malformed.
    """
    if endpoint == SINA_JSON_SHAPES:
        return isinstance(payload, list) and len(payload) == 0
    if isinstance(payload, list):
        return len(payload) == 0
    if isinstance(payload, dict):
        if "error" in payload:
            return False
        data = payload.get("data")
        if isinstance(data, dict):
            return data == {} or data.get("diff") == [] or data.get("list") == []
        return False
    return False
