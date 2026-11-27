"""Error redaction: turn any exception into a safe ``ErrorDetail``.

Public exceptions, ``metadata.source_errors`` entries and CLI envelopes only
ever carry ``{source, category, message}`` produced here. The message is a
sanitized summary:

- URL query strings and userinfo are stripped (``https://h:p@x/y?token=1`` ->
  ``https://x/y``);
- credential values loaded from the source config are replaced with ``***``;
- upstream response fragments are truncated to a fixed length.

The original exception stays attached as ``__cause__`` so library callers can
still inspect it locally.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from openbb_finance.errors import ErrorDetail

#: Maximum characters kept from an upstream message before truncation.
MAX_MESSAGE_LENGTH = 300

_URL_RE = re.compile(r"\bhttps?://[^\s\"'<>]+")
_USERINFO_RE = re.compile(r"^(https?://)([^/@\s]+)@")
_REDACTED = "***"


#: Environment variables adapters read directly (before the config file) for credentials.
_CREDENTIAL_ENV_VARS: tuple[tuple[str, str], ...] = (
    ("convexvalue", "CV_API_KEY"),
    ("tickflow", "TICKFLOW_API_KEY"),
    ("finnhub", "FINNHUB_API_KEY"),
    ("schwab", "SCHWAB_API_KEY"),
    ("tdx", "TDX_API_KEY"),
)


def _secret_values() -> list[str]:
    """Credential values exactly as the adapters send them.

    Adapters resolve a key as ``os.environ[<VAR>]`` first and fall back to the
    loaded config (which already expanded ``${VAR}``), then ``.strip()`` it.
    Redaction walks both sources so a literal key in the TOML and a different
    key in the environment are both covered. Every non-empty value is
    redacted — including short keys; longer values are replaced first so an
    overlapping shorter value never splits a longer replacement.
    """
    values: set[str] = set()

    def _add(value: Any) -> None:
        if isinstance(value, str) and value.strip():
            values.add(value.strip())

    import os

    for _source, var in _CREDENTIAL_ENV_VARS:
        _add(os.environ.get(var))
    try:
        from openbb_finance.config import load_config

        config = load_config()
    except Exception:  # noqa: BLE001 — redaction must never fail
        config = {}
    for source in (config.get("sources") or {}).values():
        if not isinstance(source, dict):
            continue
        for key in ("api_key", "token", "secret", "password"):
            value = source.get(key)
            if isinstance(value, str) and value.strip().startswith("${"):
                continue  # unexpanded placeholder
            _add(value)
    return sorted(values, key=len, reverse=True)


def _strip_urls(text: str) -> str:
    def _replace(match: re.Match[str]) -> str:
        url = match.group(0)
        url = _USERINFO_RE.sub(r"\1", url)
        return url.split("?", 1)[0].split("#", 1)[0]

    return _URL_RE.sub(_replace, text)


_PYDANTIC_URL_RE = re.compile(r"\s*For further information visit \S+")
_PYDANTIC_TYPE_RE = re.compile(r"\s*\[type=[^\]]*\]")
_PYDANTIC_HEADER_RE = re.compile(r"^\d+ validation errors? for \S+\s*")


def _compact_pydantic(text: str) -> str:
    """Condense a pydantic ``ValidationError`` to ``field: message`` lines (no input echoes, no URLs)."""
    if "validation error" not in text:
        return text
    cleaned = _PYDANTIC_URL_RE.sub("", _PYDANTIC_TYPE_RE.sub("", text))
    cleaned = _PYDANTIC_HEADER_RE.sub("", cleaned.strip())
    # Lines look like "field\n  Value error, ..."; join them as "field: ...".
    lines = [line.rstrip() for line in cleaned.splitlines() if line.strip()]
    merged: list[str] = []
    for line in lines:
        if line.startswith(" ") and merged:
            merged[-1] = f"{merged[-1]}: {line.strip()}"
        else:
            merged.append(line.strip())
    return "; ".join(merged)


def _truncate(text: str) -> str:
    if len(text) <= MAX_MESSAGE_LENGTH:
        return text
    return text[: MAX_MESSAGE_LENGTH - 3].rstrip() + "..."


def redact_text(text: str, *, secrets: Iterable[str] | None = None) -> str:
    """Redact a free-text message (whitespace, URLs, configured secrets, length)."""
    cleaned = _strip_urls(_compact_pydantic(" ".join(text.split())))
    for secret in secrets if secrets is not None else _secret_values():
        if secret:
            cleaned = cleaned.replace(secret, _REDACTED)
    return _truncate(cleaned)


def categorize(exc: BaseException) -> str:
    """Short, stable category label for an exception."""
    name = type(exc).__name__
    if name in {"SourceError", "ConvexValueError"}:
        return "upstream"
    if name in {"HTTPError", "ReadTimeout", "ConnectTimeout", "ConnectError", "RequestError", "HTTPStatusError"}:
        return "network"
    if isinstance(exc, TimeoutError):
        return "timeout"
    if isinstance(exc, (ValueError, TypeError, KeyError)):
        return "data"
    if name == "OpenBBError":
        return "upstream"
    return "error"


def describe_exception(exc: BaseException, *, source: str) -> ErrorDetail:
    """Build the redacted ``ErrorDetail`` for *exc* as raised by *source*."""
    message = redact_text(str(exc) or type(exc).__name__)
    return ErrorDetail(source=source, category=categorize(exc), message=message)


def redact_any(value: Any) -> Any:
    """Recursively redact strings inside a JSON-like value (used for metadata)."""
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {key: redact_any(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_any(item) for item in value]
    return value
