"""Relationship-type contract validation (pure domain, no AWS imports).

A ``scope=relationship`` schema version carries a :class:`RelationshipSpec`
describing the typed-edge endpoints, cardinality, reverse label, and self-link
policy. These helpers validate that contract at authoring time (shape only, so
a draft can be filled in incrementally) and at publish time (completeness).
Link-time endpoint/cardinality *enforcement* happens in the Entity Service,
which consumes the published contract.

"""

from __future__ import annotations

from domain.errors import InvalidEndpointTypeError
from domain.records import EndpointConstraint, EndpointPair, RelationshipSpec

# Allowed cardinality values for a relationship type (snake_case, 4-value).
CARDINALITIES = frozenset({"one_to_one", "one_to_many", "many_to_one", "many_to_many"})

# The only two keys an ``endpoint_constraints`` block may carry. A typo like
# ``"sources"`` would otherwise be stored, projected, and silently enforce
# nothing — the failure mode a closed key set exists to prevent.
CONSTRAINT_ENDPOINTS = frozenset({"source", "target"})


def _validate_endpoint_constraint(
    endpoint: str, constraint: EndpointConstraint, allowed_types: list[str]
) -> None:
    """Validate one endpoint's discriminator constraint.

    Args:
        endpoint: ``source`` or ``target`` (for the error message).
        constraint: the declared constraint.
        allowed_types: the corresponding ``source_types`` / ``target_types``.

    Raises:
        InvalidEndpointTypeError: SCHEMA-023 when the constraint declares an
            ``entity_type_id`` the type-level endpoints exclude, names no fields,
            or maps a field to an empty / non-string value list.
    """
    if (
        constraint.entity_type_id
        and allowed_types
        and constraint.entity_type_id not in allowed_types
    ):
        raise InvalidEndpointTypeError(
            f"{endpoint} constraint entityTypeId '{constraint.entity_type_id}' is not "
            f"in {endpoint}Types {sorted(allowed_types)} — the two halves of the "
            "endpoint contract must agree"
        )
    if not constraint.fields:
        # A constraint that constrains nothing is not a harmless no-op: it reads,
        # in the catalog and in the UI, as though the endpoint were narrowed.
        raise InvalidEndpointTypeError(
            f"{endpoint} constraint declares no fields; omit the constraint instead"
        )
    for field_name, values in constraint.fields.items():
        if not field_name:
            raise InvalidEndpointTypeError(f"{endpoint} constraint has an empty field name")
        if not values:
            raise InvalidEndpointTypeError(
                f"{endpoint} constraint field '{field_name}' allows no values, so no "
                "endpoint could ever satisfy it"
            )
        for value in values:
            if not isinstance(value, str) or not value:
                raise InvalidEndpointTypeError(
                    f"{endpoint} constraint field '{field_name}' must list non-empty "
                    "string values (the check performed at link time is set membership)"
                )


def validate_endpoint_constraints(spec: RelationshipSpec) -> None:
    """Validate the whole ``endpoint_constraints`` block (shape + agreement).

    Safe to call on a draft: an absent block is valid, and a present one is
    checked in full, because a malformed constraint is worth rejecting as early
    as it can be seen rather than at publish.

    Raises:
        InvalidEndpointTypeError: SCHEMA-023 on an unknown endpoint key or a
            malformed constraint.
    """
    unknown = set(spec.endpoint_constraints) - CONSTRAINT_ENDPOINTS
    if unknown:
        raise InvalidEndpointTypeError(
            f"Unknown endpointConstraints key(s) {sorted(unknown)}; "
            f"expected {sorted(CONSTRAINT_ENDPOINTS)}"
        )
    for endpoint, constraint in spec.endpoint_constraints.items():
        allowed = spec.source_types if endpoint == "source" else spec.target_types
        _validate_endpoint_constraint(endpoint, constraint, allowed)


def _validate_pair(index: int, pair: EndpointPair, spec: RelationshipSpec) -> None:
    """One pair's shape and its agreement with the type-level endpoint lists."""
    if not pair.source or not pair.target:
        raise InvalidEndpointTypeError(
            f"endpointPairs[{index}] needs both a source and a target type"
        )
    if spec.source_types and pair.source not in spec.source_types:
        raise InvalidEndpointTypeError(
            f"endpointPairs[{index}].source '{pair.source}' is not in sourceTypes "
            f"{sorted(spec.source_types)} — a pair can only narrow the endpoint lists"
        )
    if spec.target_types and pair.target not in spec.target_types:
        raise InvalidEndpointTypeError(
            f"endpointPairs[{index}].target '{pair.target}' is not in targetTypes "
            f"{sorted(spec.target_types)} — a pair can only narrow the endpoint lists"
        )
    for field_name, value in pair.edge_values.items():
        if not field_name:
            raise InvalidEndpointTypeError(f"endpointPairs[{index}].edgeValues has an empty key")
        if not isinstance(value, str) or not value:
            raise InvalidEndpointTypeError(
                f"endpointPairs[{index}].edgeValues['{field_name}'] must be a non-empty "
                "string (pair-determined values target closed-vocabulary edge fields)"
            )


def validate_endpoint_pairs(spec: RelationshipSpec, *, require_complete: bool) -> None:
    """Validate the ``endpoint_pairs`` block.

    Shape and agreement are checked on every call, because a pair naming a type the
    endpoint lists exclude is wrong however incomplete the draft is. Two rules wait for
    publish, when the lists are final:

    * every listed source type and every listed target type must appear in at least one
      pair. A type that appears in none can never be linked, and it would still be
      offered by every picker that reads the lists — a dead affordance in the catalog.
    * the same ``(source, target)`` may not be declared twice. Two declarations of one
      pairing with different ``edgeValues`` would leave the link-time stamp ambiguous.

    Raises:
        InvalidEndpointTypeError: SCHEMA-023.
    """
    if not spec.endpoint_pairs:
        return
    seen: set[tuple[str, str]] = set()
    for index, pair in enumerate(spec.endpoint_pairs):
        _validate_pair(index, pair, spec)
        key = (pair.source, pair.target)
        if key in seen:
            raise InvalidEndpointTypeError(
                f"endpointPairs declares ({pair.source} → {pair.target}) more than once"
            )
        seen.add(key)
    if not require_complete:
        return
    paired_sources = {pair.source for pair in spec.endpoint_pairs}
    paired_targets = {pair.target for pair in spec.endpoint_pairs}
    orphans = sorted(set(spec.source_types) - paired_sources)
    if orphans:
        raise InvalidEndpointTypeError(
            f"sourceTypes {orphans} appear in no endpointPairs entry, so they could never "
            "be linked; add a pair for each or remove them from sourceTypes"
        )
    orphans = sorted(set(spec.target_types) - paired_targets)
    if orphans:
        raise InvalidEndpointTypeError(
            f"targetTypes {orphans} appear in no endpointPairs entry, so they could never "
            "be linked; add a pair for each or remove them from targetTypes"
        )


def validate_relationship_spec(spec: RelationshipSpec, *, require_complete: bool) -> None:
    """Validate a relationship-type contract.

    Args:
        spec: the relationship contract from a ``scope=relationship`` version.
        require_complete: when ``True`` (publish), require source/target
            endpoints and a reverse label; when ``False`` (draft authoring),
            only the cardinality value and the constraint block are checked so a
            contract can be filled in incrementally in the builder.

    Raises:
        InvalidEndpointTypeError: SCHEMA-023 for a malformed/incomplete contract.
    """
    if spec.cardinality not in CARDINALITIES:
        raise InvalidEndpointTypeError(
            f"Invalid cardinality '{spec.cardinality}'; must be one of {sorted(CARDINALITIES)}"
        )
    validate_endpoint_constraints(spec)
    validate_endpoint_pairs(spec, require_complete=require_complete)
    if not require_complete:
        return
    if not spec.source_types:
        raise InvalidEndpointTypeError("Relationship type requires at least one sourceType")
    if not spec.target_types:
        raise InvalidEndpointTypeError("Relationship type requires at least one targetType")
    if not spec.reverse_label:
        raise InvalidEndpointTypeError("Relationship type requires a reverseLabel")
