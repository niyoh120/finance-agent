"""Success-output shaping for the agent CLI.

Turns a library ``Result`` into the agent-facing envelope
``{"results": [...], "_schema": {...}, "_meta": {...}}``:

- ``results`` are the library's ``Result.to_dicts()`` records **verbatim**
  (``None`` serializes to ``null``, empty strings stay). The CLI is a thin
  wrapper: the same parameters must yield the same records through
  ``api.fetch`` and the CLI, and free-SQL ``NULL`` columns must survive.
- ``_schema`` maps field names to short descriptions taken from
  ``api.describe(name)["fields"]``; extra keys observed in the final records
  are described by their own name. Dynamic-schema commands omit it.
- ``_meta`` is the library ``Result.metadata`` (plus nothing else).

Everything here is non-mutating: inputs are never modified.
"""

from __future__ import annotations

from typing import Any

RECORD_META_KEY = "_meta"
RECORD_META_DESCRIPTION = "Record-level metadata (e.g. intraday partial-bar warning)."


def build_schema(described_fields: list[dict[str, Any]], records: list[dict[str, Any]]) -> dict[str, str]:
    """Static field descriptions plus the extra keys of the final records."""
    schema: dict[str, str] = {}
    for field in described_fields:
        description = (field.get("description") or "").strip()
        schema[field["name"]] = description or field["name"]
    if any(RECORD_META_KEY in record for record in records):
        schema[RECORD_META_KEY] = RECORD_META_DESCRIPTION
    for record in records:
        for key in record:
            if key not in schema:
                schema[key] = key
    return schema


def build_success_envelope(
    records: list[dict[str, Any]],
    *,
    described_fields: list[dict[str, Any]] | None,
    meta: dict[str, Any] | None = None,
    keep_empty_strings: bool = False,  # noqa: ARG001 — records are passed through verbatim; kept for signature stability
) -> dict[str, Any]:
    """Assemble ``{results, _schema?, _meta?}`` for a successful data query.

    ``described_fields=None`` (dynamic-schema commands) omits ``_schema``.
    Records are the library's serialized records unchanged.
    """
    envelope: dict[str, Any] = {"results": [dict(record) for record in records]}
    if described_fields is not None:
        envelope["_schema"] = build_schema(described_fields, records)
    if meta:
        envelope["_meta"] = dict(meta)
    return envelope
