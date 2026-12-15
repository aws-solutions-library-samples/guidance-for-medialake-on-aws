"""Authoring-time validation of a relationship type's ``endpoint_pairs`` (pure domain).

Two independent endpoint lists admit their full cross product. ``depicts`` is the
contract that cannot live with that: a real ``location`` depicts a
``narrative-location`` and a ``person`` portrays a ``character``, and the cross product
would also admit ``location → character``. Pairs make the legal combinations explicit,
and stamp the edge values each combination determines (``depictionType``).

These cover the authoring half — the malformed pair blocks that must never reach a
projection. Link-time enforcement lives in the Entity Service.

"""

from __future__ import annotations

import pytest
from domain.errors import InvalidEndpointTypeError
from domain.records import EndpointPair, RelationshipSpec
from domain.relationship import validate_endpoint_pairs, validate_relationship_spec
from pydantic import ValidationError as PydanticValidationError

from models import RelationshipSpecRequest


def _spec(**overrides) -> RelationshipSpec:
    base = {
        "source_types": ["location", "person"],
        "target_types": ["narrative-location", "character"],
        "cardinality": "many_to_many",
        "reverse_label": "depictedBy",
        "endpoint_pairs": [
            EndpointPair(
                source="location",
                target="narrative-location",
                edge_values={"depictionType": "depiction"},
            ),
            EndpointPair(
                source="person",
                target="character",
                edge_values={"depictionType": "portrayal"},
            ),
        ],
    }
    base.update(overrides)
    return RelationshipSpec(**base)


class TestAPairedContract:
    def test_validates_when_every_listed_type_is_paired(self):
        validate_relationship_spec(_spec(), require_complete=True)

    def test_no_pairs_keeps_the_cross_product_and_validates(self):
        validate_relationship_spec(_spec(endpoint_pairs=[]), require_complete=True)

    def test_round_trips_through_the_event_shape(self):
        """``model_dump(mode="json")`` is what rides both publish events."""
        dumped = _spec().model_dump(mode="json")
        assert dumped["endpoint_pairs"][0] == {
            "source": "location",
            "target": "narrative-location",
            "edge_values": {"depictionType": "depiction"},
        }


class TestPairsOnlyNarrowTheLists:
    def test_a_pair_source_outside_source_types_is_refused(self):
        spec = _spec(
            endpoint_pairs=[EndpointPair(source="asset", target="character")],
        )
        with pytest.raises(InvalidEndpointTypeError, match="not in sourceTypes"):
            validate_endpoint_pairs(spec, require_complete=False)

    def test_a_pair_target_outside_target_types_is_refused(self):
        spec = _spec(
            endpoint_pairs=[EndpointPair(source="location", target="topic")],
        )
        with pytest.raises(InvalidEndpointTypeError, match="not in targetTypes"):
            validate_endpoint_pairs(spec, require_complete=False)

    def test_the_same_pair_twice_is_refused(self):
        """Two declarations of one pairing would make the link-time stamp ambiguous."""
        pair = EndpointPair(source="location", target="narrative-location")
        spec = _spec(source_types=["location"], target_types=["narrative-location"])
        spec = spec.model_copy(update={"endpoint_pairs": [pair, pair]})
        with pytest.raises(InvalidEndpointTypeError, match="more than once"):
            validate_endpoint_pairs(spec, require_complete=False)

    def test_an_empty_edge_value_is_refused(self):
        spec = _spec(
            endpoint_pairs=[
                EndpointPair(
                    source="location",
                    target="narrative-location",
                    edge_values={"depictionType": ""},
                ),
            ],
            source_types=["location"],
            target_types=["narrative-location"],
        )
        with pytest.raises(InvalidEndpointTypeError, match="non-empty"):
            validate_endpoint_pairs(spec, require_complete=False)


class TestPublishRequiresEveryTypeToBePairable:
    def test_a_source_type_in_no_pair_is_refused_at_publish(self):
        """A type no pair names can never be linked, yet every picker would offer it."""
        spec = _spec(
            endpoint_pairs=[
                EndpointPair(source="location", target="narrative-location"),
                EndpointPair(source="location", target="character"),
            ],
        )
        with pytest.raises(InvalidEndpointTypeError, match=r"sourceTypes \['person'\]"):
            validate_relationship_spec(spec, require_complete=True)

    def test_a_target_type_in_no_pair_is_refused_at_publish(self):
        spec = _spec(
            endpoint_pairs=[
                EndpointPair(source="location", target="narrative-location"),
                EndpointPair(source="person", target="narrative-location"),
            ],
        )
        with pytest.raises(InvalidEndpointTypeError, match=r"targetTypes \['character'\]"):
            validate_relationship_spec(spec, require_complete=True)

    def test_a_draft_may_be_incomplete(self):
        """The builder fills a contract in incrementally; orphans wait for publish."""
        spec = _spec(endpoint_pairs=[EndpointPair(source="location", target="narrative-location")])
        validate_relationship_spec(spec, require_complete=False)


class TestTheWireShape:
    def test_camel_case_pairs_parse_into_the_domain_spec(self):
        request = RelationshipSpecRequest.model_validate(
            {
                "sourceTypes": ["location"],
                "targetTypes": ["narrative-location"],
                "reverseLabel": "depictedBy",
                "endpointPairs": [
                    {
                        "source": "location",
                        "target": "narrative-location",
                        "edgeValues": {"depictionType": "depiction"},
                    }
                ],
            }
        )
        spec = RelationshipSpec(**request.model_dump())
        assert spec.endpoint_pairs == [
            EndpointPair(
                source="location",
                target="narrative-location",
                edge_values={"depictionType": "depiction"},
            )
        ]

    def test_an_unknown_pair_key_is_a_400_not_a_silent_default(self):
        with pytest.raises(PydanticValidationError):
            RelationshipSpecRequest.model_validate(
                {"endpointPairs": [{"source": "a", "target": "b", "edgeValue": {}}]}
            )
