"""C3: the AG-UI constrained profile and the ml.part envelope."""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import pytest
from c3_profile import (
    FALLBACK_TEXT,
    PART_FIELDS,
    RESERVED,
    ProfileViolation,
    check_event,
    ml_part_event,
    part,
    renderable,
)

_PARTS = Path(__file__).resolve().parents[5] / "contracts" / "agent-message-parts"
_ENVELOPE = json.loads((_PARTS / "envelope.schema.json").read_text())


def test_constrained_profile():
    for allowed in (
        "RUN_STARTED",
        "RUN_FINISHED",
        "RUN_ERROR",
        "TEXT_MESSAGE_CONTENT",
        "TOOL_CALL_START",
        "TOOL_CALL_RESULT",
    ):
        check_event({"type": allowed})
    check_event(
        {"type": "CUSTOM", "name": "ml.part", "value": part("text", {"text": "hi"}, part_id="p1")}
    )
    for refused in ("STATE_SNAPSHOT", "STATE_DELTA", "MESSAGES_SNAPSHOT", "RAW", "SOMETHING_NEW"):
        with pytest.raises(ProfileViolation):
            check_event({"type": refused})
    with pytest.raises(ProfileViolation):
        check_event({"type": "CUSTOM", "name": "other.name", "value": {}})


def test_ml_part_envelope():
    envelope = part(
        "media.asset", {"assetId": "a1", "title": "Clip", "mediaType": "video"}, part_id="p2"
    )
    jsonschema.Draft202012Validator(_ENVELOPE).validate(envelope)
    assert (envelope["type"], envelope["version"]) == ("media.asset", "1.0.0")
    event = ml_part_event(envelope)
    assert event == {"type": "CUSTOM", "name": "ml.part", "value": envelope}
    # A known type missing a required payload field is refused at the source.
    with pytest.raises(ProfileViolation):
        part("media.asset", {"title": "no id"}, part_id="p3")


def test_unknown_part_renders_fallback_FR2_3():
    for envelope in (
        {"id": "p4", "type": "media.hologram", "version": "1.0.0", "payload": {}},
        {"id": "p5", "type": "text", "version": "2.0.0", "payload": {"text": "future"}},
        {"id": "p6", "type": "a2ui.surface", "version": "1.0.0", "payload": {}},
    ):
        shown = renderable(envelope)
        assert shown["type"] == "text"
        assert shown["payload"]["text"] == FALLBACK_TEXT
        assert shown["id"] == envelope["id"]
    known = part("text", {"text": "hello"}, part_id="p7")
    assert renderable(known) == known


def test_every_part_schema_matches_the_runtime_required_fields():
    """C3 part_types: the schema file and the runtime's check name the same fields."""
    defs = json.loads((_PARTS / "parts.schema.json").read_text())["$defs"]
    for name, schema in defs.items():
        if name in RESERVED:
            continue
        assert name in PART_FIELDS, name
        assert set(PART_FIELDS[name]) == set(schema.get("required", [])), name
