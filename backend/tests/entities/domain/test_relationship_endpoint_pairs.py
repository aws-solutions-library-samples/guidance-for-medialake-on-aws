"""Link-time enforcement of a relationship type's endpoint PAIRS (pure domain).

``depicts`` joins a production thing to the narrative thing it stands in for, one
pairing at a time: a ``location`` depicts a ``narrative-location``, a ``person``
portrays a ``character``. Two independent endpoint lists would also admit
``location → character``; the pairs are what refuse it, and the edge value each pair
determines (``depictionType``) is stamped by the platform rather than trusted from the
writer.

"""

from __future__ import annotations

import pytest
from domain.relationship_types import RelationshipType, relationship_type_from_row
from domain.relationships import (
    InvalidEndpointError,
    apply_pair_edge_values,
    validate_endpoints,
)

_DEPICTS = RelationshipType(
    id="depicts",
    display_name="Depicts",
    reverse_label="depictedBy",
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
)


class TestPairsAreTheWholeTruth:
    def test_a_declared_pair_links(self):
        validate_endpoints(_DEPICTS, "location", "narrative-location")
        validate_endpoints(_DEPICTS, "person", "character")

    def test_two_individually_legal_types_in_an_undeclared_pairing_are_refused(self):
        with pytest.raises(InvalidEndpointError) as caught:
            validate_endpoints(_DEPICTS, "location", "character")
        assert caught.value.error_code == "SCHEMA-023"
        assert "location → character" in str(caught.value)

    def test_the_type_lists_still_refuse_first(self):
        with pytest.raises(InvalidEndpointError, match="source type 'asset'"):
            validate_endpoints(_DEPICTS, "asset", "character")

    def test_a_contract_with_no_pairs_keeps_the_cross_product(self):
        mentions = RelationshipType(
            id="mentions",
            display_name="Mentions",
            source_types=["asset", "story"],
            target_types=["person", "location"],
        )
        validate_endpoints(mentions, "story", "location")
        validate_endpoints(mentions, "asset", "person")


class TestThePairStampsItsEdgeValues:
    def test_an_absent_value_is_stamped(self):
        stamped = apply_pair_edge_values(
            _DEPICTS, "location", "narrative-location", {"depictionScope": "interior"}
        )
        assert stamped == {"depictionScope": "interior", "depictionType": "depiction"}

    def test_the_same_value_from_the_writer_is_accepted(self):
        """Replays and well-behaved pipelines send it; neither is an error."""
        stamped = apply_pair_edge_values(
            _DEPICTS, "person", "character", {"depictionType": "portrayal"}
        )
        assert stamped["depictionType"] == "portrayal"

    def test_a_contradicting_value_is_refused_not_overwritten(self):
        with pytest.raises(InvalidEndpointError, match="must be 'depiction'"):
            apply_pair_edge_values(
                _DEPICTS, "location", "narrative-location", {"depictionType": "portrayal"}
            )

    def test_the_input_is_never_mutated(self):
        metadata = {"note": "kitchen set"}
        apply_pair_edge_values(_DEPICTS, "location", "narrative-location", metadata)
        assert metadata == {"note": "kitchen set"}

    def test_a_contract_without_pairs_passes_metadata_through(self):
        plain = RelationshipType(id="basedIn", display_name="Based In")
        assert apply_pair_edge_values(plain, "person", "location", None) == {}


class TestTheProjectionRowIsReadDefensively:
    def test_pairs_and_ontology_refs_round_trip_from_the_row(self):
        rel = relationship_type_from_row(
            {
                "relationship_type_id": "depicts",
                "source_types": ["location"],
                "target_types": ["narrative-location"],
                "endpoint_pairs": [
                    {
                        "source": "location",
                        "target": "narrative-location",
                        "edge_values": {"depictionType": "depiction"},
                    }
                ],
                "ontology_refs": ["omc:Depiction"],
            }
        )
        assert rel.pair_for("location", "narrative-location") == {
            "source": "location",
            "target": "narrative-location",
            "edge_values": {"depictionType": "depiction"},
        }
        assert rel.ontology_refs == ("omc:Depiction",)

    def test_a_malformed_pair_is_dropped_which_can_only_tighten(self):
        """The enforcement copy: a pair that is not here is a pairing that is refused."""
        rel = relationship_type_from_row(
            {
                "relationship_type_id": "depicts",
                "source_types": ["location"],
                "target_types": ["narrative-location"],
                "endpoint_pairs": [
                    {"source": "location"},
                    "nonsense",
                    {"source": "location", "target": "narrative-location", "edge_values": 7},
                ],
            }
        )
        assert rel.endpoint_pairs == [
            {"source": "location", "target": "narrative-location", "edge_values": {}}
        ]
