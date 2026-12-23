"""Edge metadata against its contract — pure domain.

``depictionScope: "other"`` used to be stored as readily as ``interior``, and the map
legend and timeline that colour by the field then showed a category nobody declared. The
contract's field summary rides its ``RELTYPE#`` row, so the link path can refuse it at no
extra read cost.

"""

from __future__ import annotations

import pytest
from domain.edge_metadata import (
    PLATFORM_EDGE_KEYS,
    InvalidEdgeMetadataError,
    is_iso_date,
    validate_edge_metadata,
)
from domain.field_summary import FieldSummary, field_summaries_for_row, field_summaries_from_row
from domain.relationship_identity import (
    END_DATE_KEY,
    END_TIME_KEY,
    OPEN_IDENTITY_HOUR_KEY,
    OPEN_IDENTITY_SOURCE_KEY,
    POSITION_IDENTITY_KEY,
    START_DATE_KEY,
    START_TIME_KEY,
)
from domain.relationship_types import RelationshipType, relationship_type_from_row
from domain.relationships import apply_pair_edge_values

_SCOPES = ("exterior", "interior", "establishing", "aerial", "full")

_DEPICTS = RelationshipType(
    id="depicts",
    display_name="Depicts",
    source_types=["location", "person"],
    target_types=["narrative-location", "character"],
    endpoint_pairs=[
        {
            "source": "location",
            "target": "narrative-location",
            "edge_values": {"depictionType": "depiction"},
        },
        {"source": "person", "target": "character", "edge_values": {"depictionType": "portrayal"}},
    ],
    edge_fields=(
        FieldSummary(
            "depictionType",
            "enum",
            allowed_values=("depiction", "portrayal"),
            editable=False,
            system_defined=True,
        ),
        FieldSummary("depictionScope", "enum", allowed_values=_SCOPES),
        FieldSummary("startDate", "date"),
        FieldSummary("endDate", "date"),
        FieldSummary("description", "string"),
    ),
)


_PARTICIPANT = RelationshipType(
    id="has-participant",
    display_name="Participants",
    edge_fields=(
        FieldSummary("confidence", "number"),
        FieldSummary("note", "string"),
        FieldSummary("role", "string"),
    ),
)
_NOTE_ONLY = RelationshipType(
    id="part-of", display_name="Part of", edge_fields=(FieldSummary("note", "string"),)
)
#: Declares nothing: still KNOWN (an empty summary), unlike a row projected with none.
_NO_FIELDS = RelationshipType(id="bare", display_name="Bare", edge_fields=())


class TestClosedVocabularies:
    def test_a_declared_value_passes(self):
        validate_edge_metadata(_DEPICTS, {"depictionScope": "interior"})

    def test_an_undeclared_value_is_refused_naming_what_the_field_accepts(self):
        with pytest.raises(InvalidEdgeMetadataError) as caught:
            validate_edge_metadata(_DEPICTS, {"depictionScope": "other"})
        error = caught.value
        assert error.error_code == "ENT_EDGE_METADATA_INVALID"
        assert error.field_name == "depictionScope"
        assert "exterior, interior, establishing, aerial, full" in str(error)
        assert "'other'" in str(error)

    def test_a_non_string_is_not_a_vocabulary_value(self):
        with pytest.raises(InvalidEdgeMetadataError):
            validate_edge_metadata(_DEPICTS, {"depictionScope": 1})

    def test_the_pair_stamp_is_checked_like_any_value(self):
        """Run after the stamp, so a pair stamping a value outside its field's vocabulary — a
        contract defect — refuses the link instead of storing the defect."""
        broken = RelationshipType(
            id="depicts",
            display_name="Depicts",
            source_types=["location"],
            target_types=["narrative-location"],
            endpoint_pairs=[
                {
                    "source": "location",
                    "target": "narrative-location",
                    "edge_values": {"depictionType": "cameo"},
                }
            ],
            edge_fields=_DEPICTS.edge_fields,
        )
        stamped = apply_pair_edge_values(broken, "location", "narrative-location", {})
        with pytest.raises(InvalidEdgeMetadataError, match="depictionType"):
            validate_edge_metadata(broken, stamped)


class TestPeriods:
    @pytest.mark.parametrize(
        "value", ["2009", "2009-04", "2009-04-17", "2009-04-17T09:30:00Z", "2009-04-17 09:30"]
    )
    def test_an_iso_date_at_any_precision_passes(self, value):
        validate_edge_metadata(_DEPICTS, {"startDate": value})
        assert is_iso_date(value)

    @pytest.mark.parametrize(
        "value", ["Day 1", "17/04/2009", "2009-13", "2009-02-30", 2009, "20T1"]
    )
    def test_anything_else_is_refused(self, value):
        with pytest.raises(InvalidEdgeMetadataError, match="startDate"):
            validate_edge_metadata(_DEPICTS, {"startDate": value})

    def test_a_time_needs_a_full_date(self):
        assert not is_iso_date("2009T09:30")


class TestScalars:
    def _contract(self, *fields: FieldSummary) -> RelationshipType:
        return RelationshipType(id="captured-for", display_name="Captured for", edge_fields=fields)

    def test_booleans(self):
        contract = self._contract(FieldSummary("circled", "boolean"))
        validate_edge_metadata(contract, {"circled": True})
        with pytest.raises(InvalidEdgeMetadataError, match="true or false"):
            validate_edge_metadata(contract, {"circled": "yes"})

    def test_numbers_are_never_booleans(self):
        contract = self._contract(FieldSummary("confidence", "number"))
        validate_edge_metadata(contract, {"confidence": 0.75})
        with pytest.raises(InvalidEdgeMetadataError, match="a number"):
            validate_edge_metadata(contract, {"confidence": True})
        with pytest.raises(InvalidEdgeMetadataError):
            validate_edge_metadata(contract, {"confidence": "high"})

    def test_integers(self):
        contract = self._contract(FieldSummary("take", "integer"))
        validate_edge_metadata(contract, {"take": 3})
        validate_edge_metadata(contract, {"take": 3.0})
        with pytest.raises(InvalidEdgeMetadataError, match="whole number"):
            validate_edge_metadata(contract, {"take": 3.5})


class TestKeys:
    """A key the type does not declare, and the platform does not own, is refused.

    A writer that sent ``rol`` for ``role`` used to get a 201 and an empty Role cell.
    """

    def test_a_typo_is_refused_naming_the_key_and_what_the_type_accepts(self):
        with pytest.raises(InvalidEdgeMetadataError) as caught:
            validate_edge_metadata(_PARTICIPANT, {"rol": "Host"})
        error = caught.value
        assert error.error_code == "ENT_EDGE_METADATA_INVALID"
        assert error.field_name == "rol"
        assert "'rol'" in str(error)
        assert "has-participant" in str(error)
        for accepted in ("confidence", "note", "role", "startTime", "evidenceModality"):
            assert accepted in str(error)
        assert "role" in error.accepted

    def test_every_unknown_key_is_named(self):
        with pytest.raises(InvalidEdgeMetadataError) as caught:
            validate_edge_metadata(_PARTICIPANT, {"zeta": 1, "alpha": 2, "role": "Host"})
        assert "'alpha', 'zeta'" in str(caught.value)
        assert caught.value.field_name == "alpha"

    def test_a_blank_value_under_an_unknown_key_is_still_refused(self):
        with pytest.raises(InvalidEdgeMetadataError):
            validate_edge_metadata(_PARTICIPANT, {"rol": ""})

    def test_a_declared_key_passes(self):
        validate_edge_metadata(_PARTICIPANT, {"role": "Host", "note": "x", "confidence": 0.9})

    @pytest.mark.parametrize("key", sorted(PLATFORM_EDGE_KEYS))
    def test_every_platform_key_is_legal_on_every_type(self, key):
        # A value that also suits the type that declares the key itself (confidence is a
        # number on a participant, the dates are dates on a depiction).
        value = {"confidence": 0.9, "startDate": "2009", "endDate": "2010"}.get(key, "00:01:02.000")
        for contract in (_PARTICIPANT, _DEPICTS, _NOTE_ONLY, _NO_FIELDS):
            validate_edge_metadata(contract, {key: value})

    def test_the_platform_keys_are_the_ones_the_platform_reads(self):
        """The anchors the id is derived from, the read plane's cue keys and ``live``."""
        assert {
            "startDate",
            "endDate",
            "startTime",
            "endTime",
            "parts",
            "guestStartTime",
            "positionIdentity",
            "sourceAssetId",
            "hourAssetId",
            "live",
            "confidence",
            "evidenceModality",
        } == PLATFORM_EDGE_KEYS

    def test_the_identity_keys_are_the_ones_identity_reads(self):
        for key in (
            START_DATE_KEY,
            END_DATE_KEY,
            START_TIME_KEY,
            END_TIME_KEY,
            POSITION_IDENTITY_KEY,
            OPEN_IDENTITY_SOURCE_KEY,
            OPEN_IDENTITY_HOUR_KEY,
        ):
            assert key in PLATFORM_EDGE_KEYS

    @pytest.mark.parametrize("twin", ["start_time", "end_time", "start_date", "end_date"])
    def test_a_snake_case_twin_is_a_typo_not_an_alias(self, twin):
        with pytest.raises(InvalidEdgeMetadataError):
            validate_edge_metadata(_NO_FIELDS, {twin: "2009"})

    def test_a_type_that_declares_no_fields_accepts_only_the_platform_keys(self):
        validate_edge_metadata(_NO_FIELDS, {"startTime": "00:01"})
        with pytest.raises(InvalidEdgeMetadataError) as caught:
            validate_edge_metadata(_NO_FIELDS, {"note": "x"})
        assert "'note'" in str(caught.value)

    def test_the_stamped_pair_value_is_a_declared_key(self):
        stamped = apply_pair_edge_values(_DEPICTS, "location", "narrative-location", {})
        validate_edge_metadata(_DEPICTS, stamped)


class TestWhatIsNotChecked:
    def test_free_text_is_not_type_checked(self):
        validate_edge_metadata(_DEPICTS, {"description": 42})

    def test_requiredness_is_not_enforced(self):
        """No contract declares a required edge field, and depictionScope is optional by
        design: OMC's Depiction carries no scope."""
        required = RelationshipType(
            id="x", display_name="X", edge_fields=(FieldSummary("a", "string", required=True),)
        )
        validate_edge_metadata(required, {})

    def test_blank_values_are_absent(self):
        validate_edge_metadata(_DEPICTS, {"depictionScope": "", "startDate": None})

    def test_an_unknown_contract_is_not_checked(self):
        """A row projected before the summary existed must not refuse a link: neither its
        values nor its keys are judged, because nothing says what it declares."""
        unknown = RelationshipType(id="depicts", display_name="Depicts")
        assert unknown.edge_fields is None
        validate_edge_metadata(unknown, {"depictionScope": "other", "rol": "Host"})


class TestTheProjectedSummary:
    def test_a_row_reads_back_into_edge_fields(self):
        rows = field_summaries_for_row(
            [
                {
                    "name": "depictionScope",
                    "display_name": "Depiction Scope",
                    "type": "enum",
                    "allowed_values": list(_SCOPES),
                    "required": False,
                    "editable": True,
                    "system_defined": False,
                },
                {"name": "note", "type": "string", "allowed_values": None},
            ]
        )
        assert rows is not None
        # A key with no value is left out of the stored row rather than kept as a null.
        assert "allowed_values" not in rows[1]
        contract = relationship_type_from_row(
            {"relationship_type_id": "depicts", "display_name": "Depicts", "fields": rows}
        )
        assert contract.edge_field("depictionScope").allowed_values == _SCOPES
        assert contract.edge_field("note").allowed_values is None
        assert contract.edge_field("missing") is None

    def test_no_summary_is_unknown_and_an_empty_one_is_no_fields(self):
        assert field_summaries_from_row(None) is None
        assert field_summaries_for_row(None) is None
        assert field_summaries_from_row([]) == ()
        assert relationship_type_from_row({"relationship_type_id": "x"}).edge_fields is None

    def test_malformed_entries_are_dropped(self):
        summaries = field_summaries_from_row(
            [
                {"name": "", "type": "string"},
                {"type": "date"},
                "nope",
                {"name": "ok", "type": "date"},
            ]
        )
        assert [s.name for s in summaries] == ["ok"]
