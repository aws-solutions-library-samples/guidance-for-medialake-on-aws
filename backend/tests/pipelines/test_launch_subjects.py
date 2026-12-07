"""Launch subjects: what the bin/agent/run group hands a pipeline.

Pure-domain tests — no resolver, no table. The route tests cover the wiring.
"""

from __future__ import annotations

import pytest
from domain.launch_subjects import (
    DEFAULT_SUBJECT_KINDS,
    LaunchSubjectInput,
    compatible_subject_keys,
    dedupe_subjects,
    is_manually_runnable_trigger,
    normalize_launch_subjects,
    resource_view,
    trigger_accepts,
    trigger_subject_declarations,
    trigger_subject_kinds,
)
from pydantic import ValidationError

_RANGE = {
    "kind": "time_range",
    "timeRange": {"start_time": {"value": 2, "rate": 1}, "duration": {"value": 3, "rate": 1}},
}


def _asset(asset_id: str, asset_type: str | None = "video") -> LaunchSubjectInput:
    return LaunchSubjectInput(kind="asset", assetId=asset_id, assetType=asset_type)


def _segment(asset_id: str, asset_type: str | None = "video") -> LaunchSubjectInput:
    return LaunchSubjectInput(
        kind="asset_segment", assetId=asset_id, extent=_RANGE, assetType=asset_type
    )


def _entity(entity_id: str) -> LaunchSubjectInput:
    return LaunchSubjectInput(kind="entity", entityId=entity_id)


class TestModel:
    def test_the_key_is_the_canonical_ref_key_and_ignores_display_fields(self):
        assert _asset("a-1").key() == "ASSET#a-1"
        assert _asset("a-1", None).key() == "ASSET#a-1"
        assert _segment("a-1").key() == "ASEG#a-1#T#0000000002000000#0000000005000000"
        assert _entity("e-1").key() == "ENTITY#e-1"

    def test_the_envelope_form_is_flat_and_carries_no_asset_type(self):
        subject = LaunchSubjectInput(
            kind="asset_segment",
            assetId="a-1",
            extent=_RANGE,
            provenance=[{"namespace": "transcript", "version": 4, "rowId": "r-1"}],
            metadata={"versions": {"transcript": 4}},
            assetType="video",
        )
        assert subject.ref_dict() == {
            "kind": "asset_segment",
            "assetId": "a-1",
            "extent": _RANGE,
            "provenance": [{"namespace": "transcript", "version": 4, "rowId": "r-1"}],
            "metadata": {"include": "all", "versions": {"transcript": 4}},
        }

    def test_a_location_shaped_subject_is_refused(self):
        with pytest.raises(ValidationError):
            LaunchSubjectInput.model_validate({"kind": "asset", "assetId": "a", "uri": "s3://b/k"})

    def test_a_segment_without_an_extent_is_refused(self):
        with pytest.raises(ValidationError):
            LaunchSubjectInput(kind="asset_segment", assetId="a-1")

    def test_a_namespace_smuggled_as_identity_is_refused(self):
        with pytest.raises(ValidationError, match="namespace"):
            LaunchSubjectInput.model_validate(
                {"kind": "asset_segment", "assetId": "a", "extent": _RANGE, "namespace": "x"}
            )

    def test_dedupe_keeps_first_occurrence_and_order(self):
        subjects = [_asset("a-1"), _segment("a-1"), _asset("a-1", None), _asset("a-2")]
        assert [s.key() for s in dedupe_subjects(subjects)] == [
            "ASSET#a-1",
            "ASEG#a-1#T#0000000002000000#0000000005000000",
            "ASSET#a-2",
        ]


class _Trigger:
    def __init__(self, configuration: dict | None = None, node_type: str = "manual-trigger"):
        self.configuration = configuration or {}
        self.node_type = node_type


def _keys(configuration: dict, subjects: list[LaunchSubjectInput]) -> list[str]:
    return compatible_subject_keys(trigger_subject_declarations(_Trigger(configuration)), subjects)


class TestEligibility:
    def test_an_undeclared_trigger_runs_on_whole_assets_only(self):
        """No declaration: whole assets — never entities by accident, never segments."""
        assert DEFAULT_SUBJECT_KINDS == ("asset",)
        assert trigger_subject_kinds(_Trigger()) == ["asset"]
        subjects = [_asset("v"), _segment("v"), _entity("e")]
        assert _keys({}, subjects) == ["ASSET#v"]

    def test_unknown_declared_kinds_are_dropped_not_widened(self):
        assert trigger_subject_kinds(
            _Trigger({"subjectKinds": ["everything", "asset_segment"]})
        ) == ["asset_segment"]
        assert trigger_subject_kinds(_Trigger({"subjectKinds": ["everything"]})) == ["asset"]
        malformed = {"accepts_subjects": [{"kind": "entities"}, "entity", {"kind": "entity"}]}
        assert trigger_subject_kinds(_Trigger(malformed)) == ["entity"]

    def test_a_segment_is_type_checked_against_its_owning_asset(self):
        subjects = [_segment("v", "video"), _segment("a", "audio"), _asset("v", "video")]
        legacy = {"accepts": ["video"], "subjectKinds": ["asset", "asset_segment"]}
        typed = {
            "accepts_subjects": [
                {"kind": "asset_segment", "types": ["video"]},
                {"kind": "asset", "types": ["video"]},
            ]
        }
        expected = ["ASEG#v#T#0000000002000000#0000000005000000", "ASSET#v"]
        assert _keys(legacy, subjects) == expected
        assert _keys(typed, subjects) == expected

    def test_kinds_gate_before_types(self):
        subjects = [_segment("v", "video"), _entity("e"), _asset("v", "video")]
        assert _keys({"subjectKinds": ["asset", "entity"]}, subjects) == ["ENTITY#e", "ASSET#v"]

    def test_an_untyped_asset_fails_a_typed_accepts_but_passes_any(self):
        subjects = [_asset("x", None)]
        assert _keys({"accepts": ["video"]}, subjects) == []
        assert _keys({"accepts": ["any"]}, subjects) == ["ASSET#x"]

    def test_entities_ignore_asset_type_rules(self):
        assert _keys({"accepts": ["video"], "subjectKinds": ["entity"]}, [_entity("e")]) == [
            "ENTITY#e"
        ]

    def test_an_entity_declaration_checks_the_entity_type(self):
        location = LaunchSubjectInput(kind="entity", entityId="l-1", entityType="location")
        person = LaunchSubjectInput(kind="entity", entityId="p-1", entityType="person")
        untyped = _entity("u-1")
        declared = {"accepts_subjects": [{"kind": "entity", "types": ["location"]}]}
        assert _keys(declared, [location, person, untyped]) == ["ENTITY#l-1"]

    def test_a_declared_event_trigger_is_bin_launchable_and_an_undeclared_one_is_not(self):
        declared = _Trigger({"accepts_subjects": [{"kind": "entity"}]}, "service-event-trigger")
        assert is_manually_runnable_trigger(declared)
        assert not is_manually_runnable_trigger(_Trigger({}, "service-event-trigger"))
        assert is_manually_runnable_trigger(_Trigger({}, "manual-trigger"))

    def test_an_entity_only_trigger_offers_no_asset_types(self):
        entity_only = _Trigger({"accepts_subjects": [{"kind": "entity"}]})
        assert trigger_accepts(entity_only) == []
        assert trigger_accepts(_Trigger()) == ["any"]
        assert trigger_accepts(_Trigger({"accepts": ["image"]})) == ["image"]


class TestRequestForms:
    def test_resources_and_legacy_assets_normalize_and_dedupe_with_subjects(self):
        subjects = normalize_launch_subjects(
            [_asset("a-1")],
            [
                {"resourceKind": "asset", "id": "a-1", "resourceType": "video"},
                {"resourceKind": "entity", "id": "a-1", "resourceType": "person"},
            ],
            [{"assetId": "a-2", "assetType": "image"}],
        )
        assert [s.key() for s in subjects] == ["ASSET#a-1", "ENTITY#a-1", "ASSET#a-2"]
        assert subjects[1].entity_type == "person"
        assert subjects[2].asset_type == "image"

    def test_an_unknown_resource_kind_is_refused(self):
        with pytest.raises(ValueError, match="unknown resource kind"):
            normalize_launch_subjects([], [{"resourceKind": "collection", "id": "c"}])

    def test_resource_view_omits_segments(self):
        assert resource_view(_asset("a")) == {"resource_kind": "asset", "id": "a"}
        assert resource_view(_entity("e")) == {"resource_kind": "entity", "id": "e"}
        assert resource_view(_segment("a")) is None
