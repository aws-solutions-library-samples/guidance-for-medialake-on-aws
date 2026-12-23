"""The job on a display entry and the unit on a catalog field: the model and its closed sets.

A job is what a field is FOR on a screen. It lives on the block's display entry and nowhere
else, so the model proves three things: the sets are closed, each job is legal only where its
rule says, and a block cannot hold a pointer key that disagrees with its jobs.
"""

from __future__ import annotations

import json

import pytest
from api.models import BlockPresentationRequest
from domain.errors import SchemaScopeRuleError
from domain.field_types import FieldUnit
from domain.presentation import (
    JOB_RULES,
    MAX_PRESENTATION_BYTES,
    FieldDisplayEntry,
    FieldJob,
    FieldShow,
    Presentation,
    assert_field_jobs_allowed,
    assert_presentation_within_budget,
)
from pydantic import ValidationError

_OLD_POINTERS = (
    "title_field",
    "subtitle_field",
    "thumbnail_field",
    "geo_field",
    "color_by",
    "confidence_field",
)


def _with(job: FieldJob | None, name: str = "label") -> Presentation:
    return Presentation(field_display=[FieldDisplayEntry(name=name, job=job)])


def _scopes_and_planes() -> list[tuple[str, str]]:
    return [
        ("asset", "asset"),
        ("asset", "segment"),
        ("representation", "asset"),
        ("entity", "asset"),
        ("collection", "asset"),
        ("relationship", "asset"),
    ]


def test_there_are_eleven_jobs_and_ten_units() -> None:
    assert {j.value for j in FieldJob} == {
        "title",
        "subtitle",
        "thumbnail",
        "geo",
        "confidence",
        "color_key",
        "prose",
        "progress",
        "row_kind",
        "part_number",
        "part_ranges",
    }
    assert [u.value for u in FieldUnit] == [
        "bytes",
        "bps",
        "kbps",
        "Hz",
        "fps",
        "seconds",
        "ms",
        "px",
        "LUFS",
        "plain",
    ]


def test_every_job_has_exactly_one_rule() -> None:
    assert set(JOB_RULES) == set(FieldJob)
    for job, rule in JOB_RULES.items():
        assert rule.types, job
        assert rule.scopes or rule.segment_plane, job


@pytest.mark.parametrize("job", list(FieldJob))
@pytest.mark.parametrize(("scope", "plane"), _scopes_and_planes())
def test_a_job_is_legal_exactly_where_its_rule_says(job: FieldJob, scope: str, plane: str) -> None:
    rule = JOB_RULES[job]
    legal = scope in rule.scopes or (rule.segment_plane and plane == "segment")
    if legal:
        assert_field_jobs_allowed(_with(job), scope, plane)
    else:
        with pytest.raises(SchemaScopeRuleError) as raised:
            assert_field_jobs_allowed(_with(job), scope, plane)
        assert raised.value.error_code == "SCHEMA-026"


def test_a_null_job_reads_as_no_job() -> None:
    entry = FieldDisplayEntry.model_validate({"name": "label", "show": None, "job": None})
    assert entry.job is None
    assert entry.show is FieldShow.CARD
    assert_field_jobs_allowed(Presentation(field_display=[entry]), "asset", "asset")


def test_a_job_value_outside_the_set_is_refused() -> None:
    with pytest.raises(ValidationError):
        FieldDisplayEntry.model_validate({"name": "label", "job": "banner"})
    with pytest.raises(ValidationError):
        BlockPresentationRequest.model_validate({"fieldDisplay": [{"name": "label", "job": "x"}]})


@pytest.mark.parametrize(
    "key",
    ["titleField", "subtitleField", "thumbnailField", "geoField", "colorBy", "confidenceField"],
)
def test_the_request_refuses_every_old_pointer_key(key: str) -> None:
    with pytest.raises(ValidationError):
        BlockPresentationRequest.model_validate({key: "label"})


@pytest.mark.parametrize("key", _OLD_POINTERS)
def test_a_stored_block_cannot_hold_a_pointer_key(key: str) -> None:
    """The model has no field for a pointer, so a stored one is dropped and never dumped."""
    presentation = Presentation.model_validate({key: "label"})
    assert key not in presentation.model_dump()
    assert not hasattr(presentation, key)
    assert key not in Presentation.model_fields


def test_the_derived_pointer_keys_always_equal_the_jobs() -> None:
    presentation = Presentation(
        field_display=[
            FieldDisplayEntry(name="name", job=FieldJob.TITLE),
            FieldDisplayEntry(name="kind", job=FieldJob.SUBTITLE),
            FieldDisplayEntry(name="art", job=FieldJob.THUMBNAIL),
            FieldDisplayEntry(name="where", job=FieldJob.GEO),
            FieldDisplayEntry(name="score", job=FieldJob.CONFIDENCE),
        ]
    )
    assert presentation.derived_pointers() == {
        "title_field": "name",
        "subtitle_field": "kind",
        "thumbnail_field": "art",
        "geo_field": "where",
    }
    detail = presentation.event_dict()
    assert {
        k: detail[k] for k in presentation.derived_pointers()
    } == presentation.derived_pointers()
    # Moving a job moves the derived key with it; nothing stores the old one.
    moved = presentation.model_copy(
        update={
            "field_display": [
                FieldDisplayEntry(name="name"),
                FieldDisplayEntry(name="label", job=FieldJob.TITLE),
            ]
        }
    )
    assert moved.event_dict()["title_field"] == "label"
    assert moved.event_dict()["subtitle_field"] is None


def test_the_stored_dump_has_no_pointer_key_and_the_event_dict_has_all_four() -> None:
    presentation = _with(FieldJob.TITLE, "name")
    stored = presentation.model_dump(mode="json")
    assert not set(_OLD_POINTERS) & set(stored)
    event = presentation.event_dict()
    assert {"title_field", "subtitle_field", "thumbnail_field", "geo_field"} <= set(event)
    assert event["field_display"] == [{"name": "name", "show": "card", "job": "title"}]


def test_a_full_list_with_a_job_on_each_row_stays_inside_the_budget() -> None:
    entries = [
        FieldDisplayEntry(name=f"fld{chr(97 + i // 26)}{chr(97 + i % 26)}", job=None)
        for i in range(256)
    ]
    for entry, job in zip(entries, FieldJob, strict=False):
        entry.job = job
    presentation = Presentation(field_display=entries)
    assert_presentation_within_budget(presentation)
    assert len(json.dumps(presentation.model_dump(mode="json"))) < MAX_PRESENTATION_BYTES


def test_the_request_bound_still_holds_with_jobs() -> None:
    rows = [{"name": f"fld{chr(97 + i // 26)}{chr(97 + i % 26)}", "job": None} for i in range(257)]
    with pytest.raises(ValidationError):
        BlockPresentationRequest.model_validate({"fieldDisplay": rows})
