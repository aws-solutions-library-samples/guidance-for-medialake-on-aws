"""Unit tests for relationship link-time enforcement (pure domain, no AWS).

Covers endpoint compatibility (SCHEMA-023), self-link policy (SCHEMA-023), and
cardinality (SCHEMA-024) in :mod:`domain.relationships`.

"""

import pytest
from domain.relationship_types import RelationshipType
from domain.relationships import (
    CardinalityViolationError,
    InvalidEndpointError,
    source_is_constrained,
    target_is_constrained,
    validate_cardinality,
    validate_circular,
    validate_endpoints,
)


def _rt(
    *,
    source_types=None,
    target_types=None,
    cardinality="many_to_many",
    allow_circular=False,
) -> RelationshipType:
    return RelationshipType(
        id="memberOf",
        display_name="Member Of",
        reverse_label="hasMember",
        source_types=source_types or [],
        target_types=target_types or [],
        cardinality=cardinality,
        allow_circular=allow_circular,
    )


class TestEndpoints:
    def test_valid_endpoints_pass(self):
        validate_endpoints(
            _rt(source_types=["person"], target_types=["organization"]), "person", "organization"
        )

    def test_empty_endpoints_are_unconstrained(self):
        # No source/target constraints → any types allowed.
        validate_endpoints(_rt(), "anything", "whatever")

    def test_bad_source_type_raises_schema_023(self):
        with pytest.raises(InvalidEndpointError) as exc:
            validate_endpoints(
                _rt(source_types=["person"], target_types=["organization"]),
                "organization",
                "organization",
            )
        assert exc.value.error_code == "SCHEMA-023"
        assert exc.value.status_code == 422

    def test_bad_target_type_raises_schema_023(self):
        with pytest.raises(InvalidEndpointError) as exc:
            validate_endpoints(
                _rt(source_types=["person"], target_types=["organization"]),
                "person",
                "person",
            )
        assert exc.value.error_code == "SCHEMA-023"


class TestCircular:
    def test_self_link_rejected_by_default(self):
        with pytest.raises(InvalidEndpointError) as exc:
            validate_circular(_rt(), "e-1", "e-1")
        assert exc.value.error_code == "SCHEMA-023"

    def test_self_link_allowed_when_contract_permits(self):
        validate_circular(_rt(allow_circular=True), "e-1", "e-1")

    def test_distinct_endpoints_always_ok(self):
        validate_circular(_rt(), "e-1", "e-2")


class TestConstraintFlags:
    @pytest.mark.parametrize(
        "cardinality,src,tgt",
        [
            ("one_to_one", True, True),
            ("many_to_one", True, False),
            ("one_to_many", False, True),
            ("many_to_many", False, False),
        ],
    )
    def test_constraint_flags(self, cardinality, src, tgt):
        assert source_is_constrained(cardinality) is src
        assert target_is_constrained(cardinality) is tgt


class TestCardinality:
    def test_many_to_many_never_violates(self):
        validate_cardinality(_rt(cardinality="many_to_many"), source_existing=5, target_existing=5)

    def test_many_to_one_blocks_second_from_source(self):
        with pytest.raises(CardinalityViolationError) as exc:
            validate_cardinality(
                _rt(cardinality="many_to_one"), source_existing=1, target_existing=0
            )
        assert exc.value.error_code == "SCHEMA-024"
        assert exc.value.status_code == 422

    def test_many_to_one_allows_first_from_source(self):
        validate_cardinality(_rt(cardinality="many_to_one"), source_existing=0, target_existing=99)

    def test_one_to_many_blocks_second_into_target(self):
        with pytest.raises(CardinalityViolationError) as exc:
            validate_cardinality(
                _rt(cardinality="one_to_many"), source_existing=99, target_existing=1
            )
        assert exc.value.error_code == "SCHEMA-024"

    def test_one_to_one_blocks_either_side(self):
        with pytest.raises(CardinalityViolationError):
            validate_cardinality(
                _rt(cardinality="one_to_one"), source_existing=1, target_existing=0
            )
        with pytest.raises(CardinalityViolationError):
            validate_cardinality(
                _rt(cardinality="one_to_one"), source_existing=0, target_existing=1
            )


# ---------------------------------------------------------------------------
# Asset-source opt-in
# ---------------------------------------------------------------------------


def test_asset_source_allowed_with_explicit_optin():
    from domain.relationships import validate_asset_source

    validate_asset_source(_rt(source_types=["asset", "person"]))  # no raise


def test_asset_source_rejected_without_optin():
    from domain.relationships import validate_asset_source

    with pytest.raises(InvalidEndpointError, match="asset sources"):
        validate_asset_source(_rt(source_types=["person"]))


def test_asset_source_rejected_on_unconstrained_contract():
    """Empty source_types = 'any entity type', never the asset plane (deliberate)."""
    from domain.relationships import validate_asset_source

    with pytest.raises(InvalidEndpointError, match="asset sources"):
        validate_asset_source(_rt(source_types=[]))
