"""Runtime plumbing for the CLI: JSON printing, logging redaction, stdout capture.

- ``emit``: the single JSON writer for stdout.
- ``install_logging``: route ``warnings`` into logging and attach a redaction
  filter so provider/third-party logs and warnings reach stderr only after
  URL/secret redaction; the CLI never prints tracebacks or raw exception text.
- ``capture_stdout``: data sources sometimes print to stdout (BaoStock login
  banners); the context manager redirects ``sys.stdout`` so stdout carries
  exactly one JSON envelope, forwarding captured text to stderr via logging.
"""

from __future__ import annotations

import contextlib
import io
import json
import logging
import sys
import warnings
from typing import Any

logger = logging.getLogger("openbb_agent_cli")


def _redact(text: str) -> str:
    # Imported lazily: this module must be importable *before* ``openbb_finance`` so the
    # output boundary can be installed ahead of the library's import-time warnings.
    from openbb_finance.redact import redact_text

    return redact_text(text)


def _json_default(value: Any) -> str:
    return str(value)


def emit(payload: Any) -> None:
    """Write one compact JSON document to stdout (never inside a data-source capture)."""
    print(json.dumps(payload, ensure_ascii=False, default=_json_default, separators=(",", ":")), file=sys.stdout)


class RedactingFilter(logging.Filter):
    """Redact every log record before it is formatted.

    Covers ``msg``/``args`` **and** the exception chain (``exc_info``/
    ``exc_text``/``stack_info``): a provider's ``logger.exception(...)`` would
    otherwise print the raw traceback — including URLs with credentials —
    through the standard formatter's ``formatException``. The traceback is
    replaced by a one-line, redacted ``type: message`` summary; the formatted
    message itself is redacted once more as a belt-and-braces measure.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001
            message = str(record.msg)
        record.msg = _redact(message)
        record.args = ()
        record.stack_info = None
        if record.exc_info and record.exc_info[1] is not None:
            exc_type, exc, _tb = record.exc_info
            record.exc_text = f"{exc_type.__name__}: {_redact(str(exc) or exc_type.__name__)}"
        else:
            record.exc_text = None
        record.exc_info = None  # keep the formatter from emitting the raw traceback
        return True


class _NoTracebackFormatter(logging.Formatter):
    """Formatter whose ``formatException`` never emits stack frames."""

    def formatException(self, ei) -> str:  # noqa: ARG002 — always suppressed
        return ""

    def format(self, record: logging.LogRecord) -> str:
        # Defensive: strip any exception text that reached the record without passing
        # through ``RedactingFilter`` (e.g. a handler added by a third-party library).
        record.exc_info = None
        record.stack_info = None
        if record.exc_text:
            record.exc_text = _redact(record.exc_text.splitlines()[-1])
        return _redact(super().format(record))


def _showwarning(
    message: str, category: type[Warning], filename: str, lineno: int, file: Any = None, line: str | None = None
) -> None:  # noqa: ARG001
    logger.warning("%s: %s", category.__name__, str(message))


class _StderrHandler(logging.StreamHandler):
    """Stream handler that resolves ``sys.stderr`` at emit time (capsys/test friendly)."""

    @property
    def stream(self):  # type: ignore[override]
        return sys.stderr

    @stream.setter
    def stream(self, value) -> None:  # noqa: ARG002 — kept for StreamHandler's __init__
        return


def _target_stream(handler: logging.Handler) -> Any:
    """Stream a hardened handler writes to: ``sys.stderr``, never stdout (stdout carries the JSON envelope)."""
    stream = getattr(handler, "stream", None)
    if stream is None or stream is sys.stdout or getattr(stream, "name", None) in ("<stdout>", "<1>"):
        return sys.stderr
    return stream


def _make_safe_emit(handler: logging.Handler) -> Any:
    """Wrap a ``StreamHandler``-like ``emit`` so the bytes that reach the stream are always safe.

    Formatting happens here (with the handler's *own* formatter and style — re-set after
    attach or not), after the record's exception chain has been reduced to a redacted
    one-line summary; the fully formatted line is then redacted once more so custom
    ``%(extra)s`` fields cannot leak either. Handlers bound to stdout are redirected to
    stderr so a third-party logger can never break the single-JSON-envelope contract.
    """

    def emit(record: logging.LogRecord) -> None:
        try:
            if record.exc_info and record.exc_info[1] is not None:
                exc_type, exc, _tb = record.exc_info
                record.exc_text = f"{exc_type.__name__}: {_redact(str(exc) or exc_type.__name__)}"
            else:
                record.exc_text = None
            record.exc_info = None
            record.stack_info = None
            formatter = handler.formatter or logging.Formatter("%(levelname)s %(name)s: %(message)s")
            text = _redact(formatter.format(record))
        except Exception:  # noqa: BLE001 — a broken third-party formatter must never take the command down
            # ``Handler.handleError`` prints "--- Logging error ---" plus a traceback of the formatting
            # exception (which embeds the record's message); emit a fixed safe line instead — nothing
            # from the record (not even the logger name, which is attacker/provider controlled) is echoed.
            text = "[log line could not be formatted]"
        try:
            stream = _target_stream(handler)
            stream.write(text + handler.terminator)
            handler.flush()
        except Exception:  # noqa: BLE001 — logging must never take the command down
            return

    return emit


def _harden_handler(handler: logging.Handler) -> None:
    """Make *handler* safe at the output boundary (idempotent): record filter + emit-level redaction."""
    redacting = next((f for f in handler.filters if isinstance(f, RedactingFilter)), None)
    if redacting is None:
        handler.addFilter(RedactingFilter())
    if getattr(handler, "_openbb_safe_emit", False):
        return
    if isinstance(handler, logging.StreamHandler):
        handler.emit = _make_safe_emit(handler)  # type: ignore[method-assign]
        handler._openbb_safe_emit = True  # type: ignore[attr-defined]


_ADD_HANDLER_HOOKED = False


def _hook_add_handler() -> None:
    """Harden every handler from the moment it is attached (handlers added *during* execution included).

    Third-party code may create its own ``StreamHandler`` with ``propagate=False``
    deep inside a provider call — after any one-shot scan. Wrapping
    ``Logger.addHandler`` (installed once per process by :func:`install_logging`)
    guarantees the redacting filter and traceback-suppressing formatter on every
    handler, whenever it appears.
    """
    global _ADD_HANDLER_HOOKED
    if _ADD_HANDLER_HOOKED:
        return
    original = logging.Logger.addHandler

    def add_handler(self: logging.Logger, handler: logging.Handler) -> None:
        _harden_handler(handler)
        return original(self, handler)

    logging.Logger.addHandler = add_handler  # type: ignore[method-assign]
    _ADD_HANDLER_HOOKED = True


def harden_all_handlers() -> int:
    """Apply :func:`_harden_handler` to every handler on every existing logger.

    Third-party libraries may attach their own ``StreamHandler`` with
    ``propagate=False`` (so the root handler never sees their records) and may
    do so *after* the CLI configured logging. Re-running this before every
    command/batch execution closes both gaps. Returns the number of handlers seen.
    """
    seen = 0
    for logger_obj in [logging.getLogger(), *logging.Logger.manager.loggerDict.values()]:  # noqa: E501
        if not isinstance(logger_obj, logging.Logger):
            continue
        for handler in logger_obj.handlers:
            _harden_handler(handler)
            seen += 1
    return seen


def install_logging(level: int = logging.WARNING) -> None:
    """Configure stderr logging with redaction; route warnings into it (call before importing providers)."""
    root = logging.getLogger()
    if not any(isinstance(h, _StderrHandler) for h in root.handlers):
        handler = _StderrHandler()
        handler.setFormatter(_NoTracebackFormatter("%(levelname)s %(name)s: %(message)s"))
        root.addHandler(handler)
    root.setLevel(level)
    _hook_add_handler()
    # The stdlib's ``logging.lastResort`` (used for records that reach no handler, e.g. a logger
    # with ``propagate=False`` and no handlers) writes the raw message to stderr; swap it for a
    # hardened handler so that path goes through the same redaction.
    logging.lastResort = _StderrHandler()  # type: ignore[misc]
    logging.lastResort.setFormatter(_NoTracebackFormatter("%(levelname)s %(name)s: %(message)s"))
    _harden_handler(logging.lastResort)
    harden_all_handlers()
    warnings.showwarning = _showwarning
    warnings.simplefilter("default")
    sys.unraisablehook = _unraisablehook


def _unraisablehook(unraisable: "sys.UnraisableHookArgs") -> None:
    """Report an unraisable exception (e.g. ``Exception ignored in: …__del__``) as one redacted
    WARNING instead of the interpreter's default traceback dump on stderr. Third-party cache
    objects whose constructor failed mid-way (an unusable provider cache directory) hit this."""
    exc = unraisable.exc_value
    message = (
        f"{type(exc).__name__}: {_redact(str(exc) or type(exc).__name__)}"
        if exc is not None
        else "unraisable exception"
    )
    logging.getLogger("openbb_agent_cli.unraisable").warning(
        "ignored exception in %s: %s", getattr(unraisable.object, "__qualname__", unraisable.object), message
    )


@contextlib.contextmanager
def capture_stdout(*, forward_to_log: bool = True):
    """Redirect ``sys.stdout`` during a data-source call; forward prints to the log."""
    harden_all_handlers()  # late third-party handlers (propagate=False) must not bypass redaction
    buffer = io.StringIO()
    previous = sys.stdout
    sys.stdout = buffer
    try:
        yield buffer
    finally:
        sys.stdout = previous
        text = buffer.getvalue()
        if text and forward_to_log:
            for line in text.splitlines():
                logger.info("source stdout: %s", line)
