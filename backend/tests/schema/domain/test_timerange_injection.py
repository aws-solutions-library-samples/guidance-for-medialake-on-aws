"""R2 — OTIO ``timerange`` injection on segment-grain schemas.

Pins the invariant that replaced the seeder's ``_SEGMENT_CORE`` convention:
every ``grain == "segment"`` field set carries the platform-owned OTIO
``timerange`` — injected, never authored — with a schema-stable field id so
breaking-change detection never sees a remove+add across versions.
"""

from __future__ import annotations

import pytest
from domain.errors import SystemDefinedImmutableError
from domain.field_types import (
    SEGMENT_TIMERANGE_FIELD_NAME,
    inject_segment_timerange,
    segment_timerange_descriptor,
)


def test_segment_grain_injects_timerange_first():
    fields = [{"name": "speaker", "display_name": "Speaker", "type": "string"}]

    out = inject_segment_timerange(fields, grain="segment", schema_id="sch-abc")

    assert [f["name"] for f in out] == ["timerange", "speaker"]
    injected = out[0]
    assert injected["type"] == "timerange"
    assert injected["system_defined"] is True
    assert injected["required"] is True
    assert injected["field_id"] == "fld-abc-timerange"


def test_injection_with_zero_author_fields_still_compiles_to_one_field():
    out = inject_segment_timerange([], grain="segment", schema_id="sch-abc")

    assert len(out) == 1
    assert out[0]["name"] == SEGMENT_TIMERANGE_FIELD_NAME


@pytest.mark.parametrize("grain", ["whole", "representation", "observation"])
def test_non_segment_grains_pass_through_unchanged(grain):
    fields = [{"name": "codec", "type": "string"}]

    out = inject_segment_timerange(fields, grain=grain, schema_id="sch-abc")

    assert out == fields
    assert out is not fields  # defensive copy, caller's list untouched


def test_author_supplied_timerange_is_rejected():
    fields = [{"name": "timerange", "display_name": "My Range", "type": "timerange"}]

    with pytest.raises(SystemDefinedImmutableError):
        inject_segment_timerange(fields, grain="segment", schema_id="sch-abc")


def test_author_timerange_marked_editable_is_rejected():
    fields = [{"name": "timerange", "type": "timerange", "editable": True, "systemDefined": False}]

    with pytest.raises(SystemDefinedImmutableError):
        inject_segment_timerange(fields, grain="segment", schema_id="sch-abc")


def test_author_timerange_rejected_case_insensitively():
    with pytest.raises(SystemDefinedImmutableError):
        inject_segment_timerange(
            [{"name": "TimeRange", "type": "string"}], grain="segment", schema_id="sch-abc"
        )


def test_descriptor_describes_a_locked_field():
    """The injected descriptor is system_defined + required and declares no
    ``editable`` — the capabilities block marks it non-editable."""
    descriptor = segment_timerange_descriptor("sch-abc")

    assert descriptor["name"] == "timerange"
    assert descriptor["type"] == "timerange"
    assert descriptor.get("system_defined", descriptor.get("systemDefined")) is True
    assert descriptor["required"] is True
    assert descriptor.get("editable", False) is False


def test_descriptor_field_id_stable_across_calls():
    a = segment_timerange_descriptor("sch-abc")["field_id"]
    b = segment_timerange_descriptor("sch-abc")["field_id"]

    assert a == b == "fld-abc-timerange"


def test_descriptor_without_schema_id_carries_no_field_id():
    assert "field_id" not in segment_timerange_descriptor(None)
