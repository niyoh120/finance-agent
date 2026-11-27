"""Envelope shaping: records verbatim, schema from describe(), meta passthrough."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from openbb_agent_cli import output  # noqa: E402


def test_records_are_passed_through_verbatim() -> None:
    records = [
        {"symbol": "A", "note": None, "empty": "", "zero": 0, "flag": False, "nested": {"x": None, "y": [1, None]}}
    ]
    envelope = output.build_success_envelope(records, described_fields=None, meta={"returned": 1})
    assert envelope == {"results": records, "_meta": {"returned": 1}}
    # Inputs are not mutated.
    assert records == [
        {"symbol": "A", "note": None, "empty": "", "zero": 0, "flag": False, "nested": {"x": None, "y": [1, None]}}
    ]


def test_schema_from_described_fields_plus_extra_keys_and_record_meta() -> None:
    records = [{"symbol": "A", "extra": 1}]
    envelope = output.build_success_envelope(
        [{"symbol": "A", "note": None}], described_fields=[{"name": "symbol", "description": "S"}], meta=None
    )
    assert envelope == {
        "results": [{"symbol": "A", "note": None}],
        "_schema": {"symbol": "S", "note": "note"},
    }
    envelope = output.build_success_envelope(records, described_fields=[{"name": "symbol", "description": "S"}])
    assert envelope["_schema"] == {"symbol": "S", "extra": "extra"}
    assert output.build_schema([], [{"_meta": {}}]) == {output.RECORD_META_KEY: output.RECORD_META_DESCRIPTION}


def test_dynamic_schema_omits_schema_and_empty_meta_is_omitted() -> None:
    envelope = output.build_success_envelope([{"col": "", "n": None, "z": 0}], described_fields=None, meta={})
    assert envelope == {"results": [{"col": "", "n": None, "z": 0}]}
    with pytest.raises(KeyError):
        envelope["_schema"]  # noqa: B018


def test_sql_null_columns_survive() -> None:
    """A free-SQL NULL column must reach the CLI output exactly as the library returned it."""
    rows = [{"underlying_ticker": "SPY", "iv": None, "oi": 0}]
    envelope = output.build_success_envelope(rows, described_fields=None, meta={"row_count": 1, "truncated": False})
    assert envelope["results"] == rows
    assert envelope["_meta"] == {"row_count": 1, "truncated": False}
