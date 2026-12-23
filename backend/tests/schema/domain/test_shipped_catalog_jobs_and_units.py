"""Every shipped catalog block holds legal jobs, and every shipped field unit is in the set.

The loader already refuses a bad job or unit when the catalog is imported; these tests say what
the shipped content carries, so a later edit cannot quietly lose it.
"""

from __future__ import annotations

from domain.catalog import CANONICAL_FIELDS, SYSTEM_BLOCKS, field_by_name
from domain.field_types import UNIT_FIELD_TYPES, FieldUnit
from domain.presentation import (
    JOB_RULES,
    FieldJob,
    assert_field_jobs_allowed,
    assert_field_jobs_resolve,
)

#: The payload field names the segment row labelled from static translation keys. Each now
#: carries its French display name on the catalog field.
_TRANSLATED_NAMES = (
    "label",
    "notes",
    "summary",
    "headline",
    "keywords",
    "people",
    "locations",
    "storyType",
    "sentiment",
    "locationsReportedFrom",
    "locationsMentioned",
    "organizations",
    "topicCategory",
    "keyQuote",
    "onScreenText",
    "interviewer",
    "interviewees",
    "intervieweeTitles",
    "interviewFormat",
    "speaker",
    "role",
    "speakerRole",
    "affiliation",
    "presence",
    "nameEvidence",
    "othersOnScreen",
)


def test_every_job_in_the_catalog_is_legal_on_its_block() -> None:
    held = 0
    for block in SYSTEM_BLOCKS:
        names = {f.name for f in block.fields}
        types = {f.name: f.field_type for f in block.fields}
        assert_field_jobs_allowed(block.presentation, block.scope, block.plane)
        assert_field_jobs_resolve(block.presentation, block.scope, names, types)
        held += sum(1 for e in block.presentation.field_display if e.job)
    # 17 titles, 12 confidence, 5 subtitles, 5 thumbnails and 2 geo points: the pointers the
    # catalog held before they became jobs.
    assert held == 41


def test_the_catalog_holds_each_old_pointer_as_a_job() -> None:
    by_job: dict[str, int] = {}
    for block in SYSTEM_BLOCKS:
        for entry in block.presentation.field_display:
            if entry.job:
                by_job[entry.job.value] = by_job.get(entry.job.value, 0) + 1
    assert by_job == {"title": 17, "confidence": 12, "subtitle": 5, "thumbnail": 5, "geo": 2}


def test_an_entity_blocks_derived_keys_are_its_jobs() -> None:
    person = next(b for b in SYSTEM_BLOCKS if b.namespace == "entity.person")
    location = next(b for b in SYSTEM_BLOCKS if b.namespace == "entity.location")
    assert person.presentation.event_dict()["title_field"] == "name"
    assert person.presentation.event_dict()["geo_field"] is None
    assert location.presentation.event_dict()["geo_field"] == "coordinates"
    assert location.presentation.derived_pointers() == {
        "title_field": "name",
        "subtitle_field": "locationType",
        "thumbnail_field": "keyArt",
        "geo_field": "coordinates",
    }


def test_no_catalog_block_stores_a_job_that_the_rules_do_not_know() -> None:
    for block in SYSTEM_BLOCKS:
        for entry in block.presentation.field_display:
            assert entry.job is None or entry.job in JOB_RULES


def test_every_catalog_unit_is_in_the_set_and_on_a_number_field() -> None:
    units = {u.value for u in FieldUnit}
    with_unit = [f for f in CANONICAL_FIELDS if f.unit is not None]
    assert with_unit
    for field in with_unit:
        assert field.unit in units, field.name
        assert field.field_type in UNIT_FIELD_TYPES, field.name


def test_the_two_fields_that_had_no_unit_now_have_one() -> None:
    assert field_by_name("transcriptDurationSeconds").unit == "seconds"
    assert field_by_name("releaseYear").unit == "plain"


def test_the_payload_names_the_segment_row_labelled_have_a_french_name() -> None:
    for name in _TRANSLATED_NAMES:
        field = field_by_name(name)
        assert field.display_names.get("fr"), name
    assert field_by_name("summary").display_names == {"fr": "Résumé"}


def test_the_live_lane_fields_exist_with_the_types_the_writer_produces() -> None:
    assert field_by_name("status").field_type == "string"
    assert field_by_name("kind").field_type == "string"
    assert field_by_name("part").field_type == "integer"
    parts = field_by_name("parts")
    assert parts.field_type == "array"
    # An open object: the writer's {start_time, end_time} rows validate against it.
    assert parts.item_type == "object"
    assert parts.constraints["items"] == "object"


def test_the_live_lane_job_types_accept_those_fields() -> None:
    assert "string" in JOB_RULES[FieldJob.PROGRESS].types
    assert "string" in JOB_RULES[FieldJob.ROW_KIND].types
    assert "integer" in JOB_RULES[FieldJob.PART_NUMBER].types
    assert "array" in JOB_RULES[FieldJob.PART_RANGES].types
