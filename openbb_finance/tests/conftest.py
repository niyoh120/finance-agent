"""Shared fixtures for the openbb_finance test-suite.

``registry`` installs a controllable fake registry into ``_routed`` so routed
Fetchers never touch the network; tests build sources with ``make_source``.
"""

from __future__ import annotations

import asyncio
from datetime import date, timedelta
from typing import Any

import openbb_finance.models._routed as routed
import pytest


def bars(symbol: str, n: int = 5, source: str = "tdx", start: date = date(2026, 1, 1)) -> list[dict[str, Any]]:
    return [
        {
            "symbol": symbol,
            "date": start + timedelta(days=i),
            "open": 1.0,
            "high": 2.0,
            "low": 0.5,
            "close": 1.5,
            "volume": 10,
            "source": source,
        }
        for i in range(n)
    ]


class FakeSource:
    """Configurable source: each ``fetch_*`` method returns ``data`` or raises ``error``."""

    def __init__(
        self,
        name: str,
        *,
        enabled: bool = True,
        data: Any = None,
        error: Exception | None = None,
        methods: tuple[str, ...] = ("fetch_price",),
    ) -> None:
        self.name = name
        self.enabled = enabled
        self.data = data if data is not None else []
        self.error = error
        self.calls: list[tuple[str, tuple, dict]] = []
        for method in methods:
            setattr(self, method, self._make(method))

    def _make(self, method: str):
        async def _call(*args: Any, **kwargs: Any):
            self.calls.append((method, args, kwargs))
            if self.error is not None:
                raise self.error
            return self.data

        return _call


class FakeRegistry:
    def __init__(self, sources: dict[str, Any] | None = None) -> None:
        self.sources = sources or {}

    def ordered_by_names(self, names: list[str]) -> list[Any]:
        return [self.sources[n] for n in names if n in self.sources and self.sources[n].enabled]

    def get(self, name: str) -> Any:
        return self.sources.get(name)


@pytest.fixture
def registry(monkeypatch: pytest.MonkeyPatch) -> FakeRegistry:
    fake = FakeRegistry()
    monkeypatch.setattr(routed, "build_default_registry", lambda: fake)
    return fake


@pytest.fixture(autouse=True)
def _reset_cv_client_cache():
    """The per-loop AsyncClient cache is bound to the resident background loop, which outlives tests;
    a client created with a stubbed transport in one test must not leak into the next."""
    from openbb_finance.sources import convexvalue as _cv

    def _clear() -> None:
        for loop, client in list(_cv._client_by_loop.items()):
            _cv._client_by_loop.pop(loop, None)
            aclose = getattr(client, "aclose", None)
            is_closed = getattr(client, "is_closed", True)
            if isinstance(is_closed, bool):
                pass
            else:
                is_closed = is_closed()
            if aclose is None or is_closed:
                continue
            if loop.is_running():
                # Schedule the close as a task on the owning loop so the coroutine is awaited.
                asyncio.run_coroutine_threadsafe(aclose(), loop).result(timeout=5)

    _clear()
    yield
    _clear()


def stub_requests_send(monkeypatch: pytest.MonkeyPatch, handler) -> None:
    """HTTP boundary for code that calls ``requests`` (akshare SDK, OECD provider).

    Stubs ``requests.Session.send`` — *under* the library's transport observer, which wraps
    ``requests.Session.request`` — so per-call evidence keeps flowing in tests exactly as in
    production. ``handler(url: str, params: dict) -> requests.Response``.
    """
    import requests

    def fake_send(self, prepared, **kwargs):
        from urllib.parse import parse_qs, urlsplit

        params = {k: v[0] for k, v in parse_qs(urlsplit(prepared.url).query).items()}
        return handler(prepared.url, params)

    monkeypatch.setattr(requests.Session, "send", fake_send)


def json_response(status: int, payload, text: str | None = None) -> Any:
    import json

    import requests

    response = requests.Response()
    response.status_code = status
    body = text if text is not None else json.dumps(payload)
    response._content = body.encode()
    response.encoding = "utf-8"
    response.headers["Content-Type"] = "application/json" if text is None else "text/plain"
    return response


def reset_transport_observers() -> None:
    """Let the next ``install_*_observer()`` re-wrap the (test-stubbed) transport methods.

    Tests stub ``aiohttp.ClientSession._request`` / ``requests.Session.request`` directly in places;
    the library's observers are installed once per process and would otherwise keep wrapping the
    pre-stub method. Re-wrapping once per stub placement is test-only behaviour (production never
    resets the flags).
    """
    import openbb_finance.transport as transport

    transport._REQUESTS_WRAPPED = False
    transport._AIOHTTP_WRAPPED = False


@pytest.fixture(autouse=True)
def _isolate_provider_caches(monkeypatch: pytest.MonkeyPatch, tmp_path):
    """Provider packages cache under the *user's* OpenBB data directory; tests redirect every lookup to a
    temp dir so a run never writes into (or reads stale entries from) the real ``~/OpenBBUserData``."""
    import openbb_core.app.utils as core_app

    cache = tmp_path / "openbb_user_data"
    cache.mkdir()
    monkeypatch.setattr(core_app, "get_user_cache_directory", lambda: str(cache))
    # The provider helpers import the lookup *by name* at import time: patch those aliases too, or
    # their caches keep going to the real user directory.
    import openbb_econdb.utils.helpers as econdb_helpers

    monkeypatch.setattr(econdb_helpers, "get_user_cache_directory", lambda: str(cache))
    yield cache
