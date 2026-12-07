"""Live stories — the catalog fields the story, monologue and interview types reference.

The story entity type (2.0.0), the monologue entity type (1.0.0), interview 2.1.0 and the
story lane (2.1.0) reference these fields by their frozen ids. A field missing here makes the
shipped body name nothing (the creatable-bodies test catches that); a field with the wrong type
or vocabulary makes the live pipeline's writes unwritable, which only shows up at runtime. So
the shape of each field is pinned here.

``closedReason`` is shared with the live interview: the story close reasons are additive, and
every interview value must stay writable.

Traceability:; tasks T1.
"""

from __future__ import annotations

import re

import pytest
from domain.catalog import CANONICAL_FIELDS, field_by_name

_NEW_FIELDS = {
    "startAt": "datetime",
    "endAt": "datetime",
    "hourAssetIds": "array",
    "sourceAssetIds": "array",
    "sourceAssetId": "string",
    "keyEntityIds": "array",
    "partCount": "number",
    "guestStartTime": "timecode",
    "partKind": "enum",
    "summaryStatus": "enum",
}

_ID = re.compile(r"^fld-[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")


@pytest.mark.parametrize(("name", "field_type"), sorted(_NEW_FIELDS.items()))
class TestEachStoryFieldIsDeclared:
    def test_it_is_in_the_registry_with_its_type(self, name: str, field_type: str) -> None:
        field = field_by_name(name)
        assert field.field_type == field_type

    def test_its_id_is_a_frozen_uuid4(self, name: str, field_type: str) -> None:
        field_id = field_by_name(name).field_id
        assert _ID.match(field_id), field_id

    def test_it_is_declared_once(self, name: str, field_type: str) -> None:
        assert [f.name for f in CANONICAL_FIELDS].count(name) == 1


class TestTheirSearchBehaviour:
    @pytest.mark.parametrize("name", ["startAt", "endAt", "partCount"])
    def test_ranges_and_counts_sort(self, name: str) -> None:
        assert field_by_name(name).sortable

    @pytest.mark.parametrize(
        "name", ["hourAssetIds", "sourceAssetIds", "keyEntityIds", "sourceAssetId"]
    )
    def test_ids_filter_exactly(self, name: str) -> None:
        field = field_by_name(name)
        assert field.filterable
        assert field.match == ("exact",)

    @pytest.mark.parametrize("name", ["hourAssetIds", "sourceAssetIds", "keyEntityIds"])
    def test_id_lists_are_string_arrays(self, name: str) -> None:
        assert field_by_name(name).item_type == "string"

    def test_summary_status_filters(self) -> None:
        assert field_by_name("summaryStatus").filterable


class TestTheirVocabularies:
    def test_part_kind(self) -> None:
        assert field_by_name("partKind").allowed_values == ("interview", "monologue")

    def test_summary_status(self) -> None:
        assert field_by_name("summaryStatus").allowed_values == (
            "pending",
            "summarized",
            "skipped",
            "not_run",
        )

    def test_closed_reason_gains_the_story_reasons(self) -> None:
        allowed = field_by_name("closedReason").allowed_values or ()
        assert {"idle", "part_limit", "entity_unavailable"} <= set(allowed)

    def test_closed_reason_keeps_every_interview_reason(self) -> None:
        """Additive: an interview closed `complete`/`stalled`/`finalize_failed` stays writable."""
        allowed = field_by_name("closedReason").allowed_values or ()
        assert {"complete", "stalled", "finalize_failed"} <= set(allowed)

    def test_analysis_status_is_unchanged(self) -> None:
        """A story is `live` then `final`, exactly as a live interview."""
        assert field_by_name("analysisStatus").allowed_values == ("live", "final")
