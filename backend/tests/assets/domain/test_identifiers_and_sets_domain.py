"""Pure: identifier normalisation and request rules, and the producer-set diff."""

from __future__ import annotations

from decimal import Decimal

import pytest
from domain.asset_identifiers import (
    LookupIdentifiersRequest,
    PutIdentifiersRequest,
    clip_name_of,
    normalise,
    registration_identifiers,
    validate_scope,
)
from domain.relationship_sets import (
    EVENT_METADATA_BUDGET,
    PutRelationshipSetRequest,
    SetEdgeIn,
    event_metadata,
    plan_set,
    set_relationship_id,
)
from pydantic import ValidationError

T = "tenant-1"


class TestIdentifierValues:
    def test_values_compare_trimmed_case_folded_and_single_spaced(self):
        assert normalise("  A001  C003 ") == "a001 c003"
        assert normalise("Straße") == normalise("STRASSE")

    @pytest.mark.parametrize("value", ["", "   ", "x" * 513])
    def test_an_empty_or_over_long_value_is_refused(self, value):
        with pytest.raises(ValueError):
            normalise(value)

    @pytest.mark.parametrize("scope", ["reel", "clip-name", "labkoat", "omc.v2_x"])
    def test_a_scope_is_a_lowercase_token(self, scope):
        assert validate_scope(scope) == scope

    @pytest.mark.parametrize("scope", ["Reel", "re#el", "", "-reel", "r" * 64])
    def test_a_scope_that_could_run_into_its_value_is_refused(self, scope):
        with pytest.raises(ValueError):
            validate_scope(scope)

    def test_registration_names_the_original_by_file_and_clip(self):
        assert registration_identifiers("s3://bucket/dailies/A001C003_0042.mov") == {
            "filename": "A001C003_0042.mov",
            "clip-name": "A001C003_0042",
        }
        assert clip_name_of("archive.tar.gz") == "archive.tar"


class TestIdentifierRequests:
    def test_a_replace_keeps_one_spelling_per_normalised_value(self):
        body = PutIdentifiersRequest.model_validate(
            {"identifiers": {"reel": ["A001", "a001", " A002 "], "tape": []}}
        )
        assert body.identifiers == {"reel": ["A001", "A002"], "tape": []}

    def test_a_bad_scope_is_refused(self):
        with pytest.raises(ValidationError):
            PutIdentifiersRequest.model_validate({"identifiers": {"Reel!": ["A001"]}})

    def test_a_lookup_answers_at_most_five_hundred_values(self):
        LookupIdentifiersRequest.model_validate({"scope": "reel", "values": ["v"] * 500})
        with pytest.raises(ValidationError):
            LookupIdentifiersRequest.model_validate({"scope": "reel", "values": ["v"] * 501})


def _request(**overrides):
    return {
        "type": "DERIVED_FROM",
        "producer": "edl:edl-1",
        "edges": [{"targetAssetId": "c1", "metadata": {}}],
        **overrides,
    }


_EVENT = {
    "event": "001",
    "track": "V",
    "editType": "C",
    "recordRange": {"startMs": 0, "endMs": 5000},
    "sourceRange": {"startMs": 1000, "endMs": 6000},
}


class TestSetRequests:
    def test_a_single_instance_type_is_not_a_producer_set(self):
        with pytest.raises(ValidationError, match="single_instance"):
            PutRelationshipSetRequest.model_validate(_request(type="DUPLICATE_OF"))

    def test_a_set_has_one_edge_per_target(self):
        edges = [{"targetAssetId": "c1"}, {"targetAssetId": "c1"}]
        with pytest.raises(ValidationError, match="one edge per target"):
            PutRelationshipSetRequest.model_validate(_request(edges=edges))

    def test_derived_from_events_are_shape_checked(self):
        good = _request(edges=[{"targetAssetId": "c1", "metadata": {"events": [_EVENT]}}])
        PutRelationshipSetRequest.model_validate(good)
        backwards = {**_EVENT, "recordRange": {"startMs": 5000, "endMs": 0}}
        with pytest.raises(ValidationError, match="end after it starts"):
            PutRelationshipSetRequest.model_validate(
                _request(edges=[{"targetAssetId": "c1", "metadata": {"events": [backwards]}}])
            )

    def test_an_empty_set_is_legal_it_retires_everything_the_producer_wrote(self):
        assert PutRelationshipSetRequest.model_validate(_request(edges=[])).edges == []


class TestThePlan:
    def _stored(self, target, metadata, producer="edl:edl-1"):
        return {
            "PK": "x",
            "SK": "y",
            "relationship_id": set_relationship_id(T, "DERIVED_FROM", "cut", target, producer),
            "source_asset_id": "cut",
            "target_asset_id": target,
            "edge_type": "DERIVED_FROM",
            "metadata": metadata,
            "producer": producer,
            "created_by": "earlier",
        }

    def _plan(self, edges, existing):
        return plan_set(
            tenant_id=T,
            source_asset_id="cut",
            edge_type="DERIVED_FROM",
            producer="edl:edl-1",
            edges=[SetEdgeIn.model_validate(e) for e in edges],
            existing=existing,
            user_id="u1",
        )

    def test_the_id_is_the_edge_s_identity_and_the_producer_is_part_of_it(self):
        one = set_relationship_id(T, "DERIVED_FROM", "cut", "c1", "edl:a")
        assert one == set_relationship_id(T, "DERIVED_FROM", "cut", "c1", "edl:a")
        assert one != set_relationship_id(T, "DERIVED_FROM", "cut", "c1", "edl:b")
        assert one.startswith("rel_")

    def test_new_changed_unchanged_and_dropped_edges(self):
        existing = [
            self._stored("keep", {"events": [{"speed": Decimal("1.1")}]}),
            self._stored("change", {"events": []}),
            self._stored("drop", {}),
        ]
        plan = self._plan(
            [
                {"targetAssetId": "keep", "metadata": {"events": [{"speed": 1.1}]}},
                {"targetAssetId": "change", "metadata": {"events": [{"speed": 2}]}},
                {"targetAssetId": "new", "metadata": {}},
            ],
            existing,
        )
        assert [r["target_asset_id"] for r in plan.creates] == ["new"]
        assert plan.creates[0]["producer"] == "edl:edl-1"
        # A stored Decimal is the number it is: 1.1 read back is not a change.
        assert [r["target_asset_id"] for r in plan.unchanged] == ["keep"]
        [changed] = plan.updates
        assert changed["metadata"] == {"events": [{"speed": 2}]}
        assert changed["created_by"] == "earlier" and "PK" not in changed
        assert [r["target_asset_id"] for r in plan.removes] == ["drop"]

    def test_a_redrive_changes_nothing(self):
        existing = [self._stored("c1", {"events": [{"speed": Decimal("2")}]})]
        plan = self._plan(
            [{"targetAssetId": "c1", "metadata": {"events": [{"speed": 2.0}]}}], existing
        )
        assert (plan.creates, plan.updates, plan.removes) == ([], [], [])


class TestTheAnnouncement:
    def test_an_edge_s_metadata_rides_its_event_when_it_fits(self):
        metadata = {"reel": "A001", "events": [_EVENT] * 3}
        assert event_metadata(metadata) is metadata

    def test_a_much_used_source_s_events_give_way_to_their_count(self):
        # A thousand uses is ~140 KB of events: far past the budget, and most of the way
        # to EventBridge's 256 KB entry limit.
        metadata = {"reel": "MUSIC", "clipName": "SCORE_01.WAV", "events": [_EVENT] * 1000}
        assert event_metadata(metadata) == {
            "reel": "MUSIC",
            "clipName": "SCORE_01.WAV",
            "eventCount": 1000,
            "metadataTruncated": True,
        }

    def test_metadata_too_big_without_its_events_is_only_flagged(self):
        metadata = {"note": "x" * (EVENT_METADATA_BUDGET + 1)}
        assert event_metadata(metadata) == {"metadataTruncated": True}
