"""A segment's block checks the author's fields; the platform's time range is not one of them.

Every segment item carries ``timerange``, which the platform sets from the item's ``timeRange``
and checks on its own (``validate_segment_range``). A closed block refuses a key it does not
name, so a block that does not name ``timerange`` refused every segment written to it: the
subtitle and speaker-turn lanes failed on a deployed stack. The block is asked about the
payload without the platform's key, unless the block itself names that key.
"""

from __future__ import annotations

from domain.schema_validator import CompiledArtifact
from domain.segment_service import block_checked_payload
from infra.schema_validator_adapter import CompiledSchemaValidator
from routes.manage_segments import check_segment_payload

_RANGE = {"start_time": {"value": 0, "rate": 1}, "duration": {"value": 2, "rate": 1}}


def _artifact(properties: dict, *, closed: bool = True) -> CompiledArtifact:
    schema: dict = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "properties": properties,
    }
    if closed:
        schema["unevaluatedProperties"] = False
    return CompiledArtifact(
        schema_id="blk-1",
        major=1,
        resolved_version="1.0.0",
        content_hash="h",
        compiled_schema=schema,
    )


def test_the_platform_time_range_is_left_out_of_the_block_check() -> None:
    payload = {"label": "hello", "timerange": _RANGE}
    assert block_checked_payload(payload, {"label"}) == {"label": "hello"}
    # The stored payload is not changed: the row keeps its time range.
    assert payload["timerange"] == _RANGE


def test_a_block_that_names_the_time_range_checks_it() -> None:
    payload = {"label": "hello", "timerange": _RANGE}
    assert block_checked_payload(payload, {"label", "timerange"}) == payload


def test_a_closed_block_accepts_a_segment_whose_only_extra_key_is_the_time_range() -> None:
    artifact = _artifact({"label": {"type": "string"}})
    errors = check_segment_payload(
        CompiledSchemaValidator(), artifact, "text.subtitles", {"label": "hi", "timerange": _RANGE}
    )
    assert errors == []


def test_a_closed_block_still_refuses_an_unnamed_author_key() -> None:
    artifact = _artifact({"label": {"type": "string"}})
    errors = check_segment_payload(
        CompiledSchemaValidator(),
        artifact,
        "text.subtitles",
        {"label": "hi", "notNamed": 1, "timerange": _RANGE},
    )
    assert [e["field"] for e in errors] == ["notNamed"]


def test_a_block_that_names_the_time_range_has_it_checked() -> None:
    artifact = _artifact({"label": {"type": "string"}, "timerange": {"type": "object"}})
    errors = check_segment_payload(
        CompiledSchemaValidator(),
        artifact,
        "structure.scenes",
        {"label": "hi", "timerange": "not an object"},
    )
    assert [e["field"] for e in errors] == ["timerange"]
