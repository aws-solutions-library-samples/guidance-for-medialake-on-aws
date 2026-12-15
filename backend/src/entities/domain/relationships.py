"""Relationship link-time enforcement — pure domain logic.

The Entity Service consumes the Schema-owned relationship-type contract (the
``RELTYPE#`` projection) and **enforces** it when materializing a typed link:

- **endpoint compatibility** — the source/target entity types must be allowed
  by the contract's ``source_types`` / ``target_types`` (empty = unconstrained);
  a violation is **SCHEMA-023** (422).
- **endpoint field constraints** — a contract may additionally narrow either
  endpoint by the VALUE of a governed field (``endpoint_constraints``), which is
  the only way to tell two endpoints of the SAME type apart, e.g.
  ``human_person → unknown_recurring_identity`` when identity kind is a field and
  both endpoints are ``person``. Also **SCHEMA-023**.
- **self-link policy** — a ``source == target`` link is rejected unless the
  contract sets ``allow_circular`` (also **SCHEMA-023**, 422).
- **cardinality** — depending on the contract's ``cardinality`` the source
  and/or target may hold at most one link of this type; a violation is
  **SCHEMA-024** (422).

The same constraint check runs in reverse at identity-kind transition time:
:func:`kind_transition_violations` reports the edges a proposed kind change would
invalidate, so the transition is refused (**ENT_KIND_CONSTRAINT_VIOLATION**)
rather than leaving edges behind that the contract no longer permits.

The Entity Service cannot import the Schema Service's exception classes (a
separate Lambda package), so these mirror the same base-exception + domain-code
pattern (``UnprocessableEntityError`` with ``error_code`` set) that the platform's
error taxonomy prescribes (see ``openwiki/concepts/api-runtime.md``) —
keeping the link-time wire codes byte-aligned with the Schema dry-run.

"""

from __future__ import annotations

from domain.relationship_types import RelationshipType

from shared_utilities.exceptions import UnprocessableEntityError

# Cardinality value → which endpoint(s) are limited to at most one link of the
# type. Source-to-target reading: ``one_to_many`` = one source fans out to many
# targets, so each *target* admits ≤1 source; ``many_to_one`` = many sources
# collapse onto one target, so each *source* admits ≤1 target; ``one_to_one``
# constrains both; ``many_to_many`` constrains neither. Values are snake_case,
# aligned with the Schema Service ``CARDINALITIES`` set.
_SOURCE_CONSTRAINED = frozenset({"one_to_one", "many_to_one"})
_TARGET_CONSTRAINED = frozenset({"one_to_one", "one_to_many"})


class InvalidEndpointError(UnprocessableEntityError):
    """Relationship endpoint type invalid / self-link not allowed (SCHEMA-023)."""

    def __init__(self, message: str = "Relationship endpoint type invalid") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-023"


class CardinalityViolationError(UnprocessableEntityError):
    """Relationship cardinality violation (SCHEMA-024)."""

    def __init__(self, message: str = "Relationship cardinality violation") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-024"


class KindConstraintViolationError(UnprocessableEntityError):
    """An identity-kind transition would invalidate existing edges (ENTITY-010).

    Distinct from :class:`InvalidEndpointError` on purpose. SCHEMA-023 answers
    "this link is not allowed"; this answers "this ENTITY may not change, because
    links that are currently valid would stop being so". Same status, different
    question, different remedy — the caller must unlink first — so it carries its
    own wire code (``ENT_KIND_CONSTRAINT_VIOLATION``) and the ids of the offending
    relationships.
    """

    def __init__(self, message: str, *, relationship_ids: list[str] | None = None) -> None:
        super().__init__(message)
        self.error_code = "ENT_KIND_CONSTRAINT_VIOLATION"
        self.relationship_ids = list(relationship_ids or [])


# Endpoint keys in a contract's ``endpoint_constraints`` block.
CONSTRAINT_SOURCE = "source"
CONSTRAINT_TARGET = "target"


# Reserved endpoint kind for asset-sourced links. Assets are a
# different plane from entity types: a contract admits asset sources only by
# EXPLICIT opt-in — an unconstrained ``source_types`` (empty) means "any entity
# type", never "any endpoint kind".
ASSET_ENDPOINT_KIND = "asset"


def validate_asset_source(rel_type: RelationshipType) -> None:
    """Require the contract's explicit asset opt-in for asset-sourced links.

    Raises:
        InvalidEndpointError: SCHEMA-023 — the relationship type does not allow
            asset endpoints (including unconstrained contracts, deliberately).
    """
    if ASSET_ENDPOINT_KIND not in rel_type.source_types:
        raise InvalidEndpointError(
            f"relationship '{rel_type.id}' does not allow asset sources "
            f"(source_types must explicitly include '{ASSET_ENDPOINT_KIND}')"
        )


def source_is_constrained(cardinality: str) -> bool:
    """Whether a source entity may hold at most one link of the given cardinality."""
    return cardinality in _SOURCE_CONSTRAINED


def target_is_constrained(cardinality: str) -> bool:
    """Whether a target entity may hold at most one link of the given cardinality."""
    return cardinality in _TARGET_CONSTRAINED


def validate_endpoints(rel_type: RelationshipType, source_type: str, target_type: str) -> None:
    """Validate the source/target entity types against the contract endpoints.

    Empty ``source_types`` / ``target_types`` means unconstrained. When the contract
    declares ``endpoint_pairs``, the combination must also be one of them — each type
    being individually legal is not enough (``location → character`` is two legal types
    and no legal depiction). Raises :class:`InvalidEndpointError` (SCHEMA-023) on a
    mismatch.

    Every link path — entity↔entity, inline-on-create and asset→entity — calls this, so
    the pair rule cannot be bypassed by choosing a different route.
    """
    if rel_type.source_types and source_type not in rel_type.source_types:
        raise InvalidEndpointError(
            f"source type '{source_type}' is not allowed for relationship "
            f"'{rel_type.id}' (allowed: {sorted(rel_type.source_types)})"
        )
    if rel_type.target_types and target_type not in rel_type.target_types:
        raise InvalidEndpointError(
            f"target type '{target_type}' is not allowed for relationship "
            f"'{rel_type.id}' (allowed: {sorted(rel_type.target_types)})"
        )
    if rel_type.endpoint_pairs and rel_type.pair_for(source_type, target_type) is None:
        allowed = sorted(f"{p['source']} → {p['target']}" for p in rel_type.endpoint_pairs)
        raise InvalidEndpointError(
            f"'{source_type} → {target_type}' is not a pairing relationship "
            f"'{rel_type.id}' allows (allowed: {allowed})"
        )


def apply_pair_edge_values(
    rel_type: RelationshipType, source_type: str, target_type: str, metadata: dict | None
) -> dict:
    """The edge metadata with the pairing's determined values stamped in.

    A pair's ``edge_values`` are facts about the COMBINATION — a ``location`` depicting a
    ``narrative-location`` is a ``depictionType: depiction`` by definition — so they are
    written by the platform, not trusted from the writer. A writer that already sends
    the same value is fine (replays and well-behaved pipelines do); one that sends a
    DIFFERENT value is refused, because silently overwriting it would hide a writer
    that misunderstands the contract.

    Returns a new dict and never mutates ``metadata``. Called AFTER
    :func:`validate_endpoints`, which guarantees the pair exists when pairs are declared.

    Raises:
        InvalidEndpointError: SCHEMA-023 on a contradicting value.
    """
    stamped = dict(metadata or {})
    pair = rel_type.pair_for(source_type, target_type)
    if pair is None:
        return stamped
    for field_name, value in (pair.get("edge_values") or {}).items():
        supplied = stamped.get(field_name)
        if supplied not in (None, "", value):
            raise InvalidEndpointError(
                f"{field_name} is determined by the pairing '{source_type} → {target_type}' "
                f"of relationship '{rel_type.id}' and must be {value!r}, not {supplied!r}"
            )
        stamped[field_name] = value
    return stamped


def validate_circular(rel_type: RelationshipType, source_id: str, target_id: str) -> None:
    """Reject a self-link unless the contract permits it. Raises SCHEMA-023."""
    if source_id == target_id and not rel_type.allow_circular:
        raise InvalidEndpointError(f"self-link is not allowed for relationship '{rel_type.id}'")


# ---------------------------------------------------------------------------
# Kind-aware endpoint constraints
# ---------------------------------------------------------------------------


def _camel_to_snake(name: str) -> str:
    """``identityKind`` → ``identity_kind``.

    Constraints declare the SCHEMA field name (camelCase, as a schema author sees
    it); entity rows store business fields snake_case. Converting here rather than
    demanding one convention on the wire keeps the contract readable in the Schema
    Builder and the storage convention intact.
    """
    out: list[str] = []
    for char in name:
        if char.isupper():
            out.append("_")
            out.append(char.lower())
        else:
            out.append(char)
    return "".join(out)


def endpoint_field_value(entity: dict, field_name: str) -> object | None:
    """Read a constrained field's value off an entity item.

    Resolution order, first hit wins: top-level snake_case (where the identity
    fields and every other first-class column live), top-level as-declared, then
    the same two inside ``metadata`` (where a tenant's own schema fields land).
    A field that is absent everywhere returns ``None``, which no non-empty value
    list can contain — so an unset discriminator FAILS a constraint rather than
    passing it. That is the safe direction: a kind-constrained endpoint must not
    accept an identity whose kind was never established.
    """
    snake = _camel_to_snake(field_name)
    for key in (snake, field_name):
        if key in entity:
            return entity[key]
    metadata = entity.get("metadata")
    if isinstance(metadata, dict):
        for key in (field_name, snake):
            if key in metadata:
                return metadata[key]
    return None


def constraint_violations(
    rel_type: RelationshipType, endpoint: str, entity: dict
) -> list[tuple[str, object | None, list[str]]]:
    """Return ``(field, actual, allowed)`` for each constraint the entity fails.

    Empty list = the endpoint satisfies the contract (including the case where the
    contract constrains nothing). Returns violations instead of raising so the
    same check serves link-time enforcement AND the promote-time re-validation
    that has to report EVERY offending edge rather than the first.
    """
    constraint = rel_type.endpoint_constraints.get(endpoint) or {}
    fields = constraint.get("fields") or {}
    violations: list[tuple[str, object | None, list[str]]] = []
    for field_name, allowed in fields.items():
        allowed_values = list(allowed or [])
        actual = endpoint_field_value(entity, field_name)
        if actual not in allowed_values:
            violations.append((field_name, actual, allowed_values))
    return violations


def validate_endpoint_constraints(
    rel_type: RelationshipType, *, source: dict, target: dict
) -> None:
    """Validate both endpoints' field values against the contract's constraints.

    This is the check a same-type contract needs to mean anything: type-level
    endpoints can only say ``person → person``, and only a constraint can say
    ``human_person → unknown_recurring_identity``. No seeded contract uses it since
    ``portrays`` was retired (a character is its own type now, so ``depicts``
    pairs say it); a tenant contract still may.

    Raises:
        InvalidEndpointError: SCHEMA-023 on the first failing endpoint, naming the
            field, the value found, and the values admitted.
    """
    for endpoint, entity in ((CONSTRAINT_SOURCE, source), (CONSTRAINT_TARGET, target)):
        violations = constraint_violations(rel_type, endpoint, entity)
        if not violations:
            continue
        field_name, actual, allowed = violations[0]
        raise InvalidEndpointError(
            f"{endpoint} entity does not satisfy relationship '{rel_type.id}': "
            f"{field_name} is {actual!r}, must be one of {sorted(allowed)}"
        )


def kind_transition_violations(
    entity_id: str,
    proposed: dict,
    relationships: list[dict],
    contracts: dict[str, RelationshipType],
) -> list[dict]:
    """Find existing edges the PROPOSED entity state would invalidate.

    Called before an identity-kind transition lands. ``proposed`` is the entity
    item with the transition's updates already applied — the check has to run
    against the state being requested, not the state on disk, or it would always
    pass.

    ``relationships`` is the entity's full link set (outgoing REL# + incoming
    incoming REL# copies); the entity's role in each is derived from ``source_id`` so an
    incoming edge is checked against the TARGET constraint. Rows whose
    relationship type is not in ``contracts`` are skipped rather than treated as
    violations: an unresolvable type means the catalog projection is incomplete,
    and refusing a promotion because a contract failed to project would make an
    unrelated infrastructure lag look like a data problem.

    Returns one dict per violating edge:
    ``{relationship_id, relationship_type, role, field, actual, allowed}``.
    """
    out: list[dict] = []
    seen: set[str] = set()
    for row in relationships:
        relationship_id = str(row.get("relationship_id") or "")
        rel_type_id = str(row.get("relationship_type") or "")
        # Each endpoint holds a copy of an edge; dedupe so an edge read from more than
        # one partition is reported once.
        dedupe_key = f"{relationship_id}#{rel_type_id}"
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)

        contract = contracts.get(rel_type_id)
        if contract is None or not contract.endpoint_constraints:
            continue
        role = (
            CONSTRAINT_SOURCE if str(row.get("source_id") or "") == entity_id else CONSTRAINT_TARGET
        )
        for field_name, actual, allowed in constraint_violations(contract, role, proposed):
            out.append(
                {
                    "relationship_id": relationship_id,
                    "relationship_type": rel_type_id,
                    "role": role,
                    "field": field_name,
                    "actual": actual,
                    "allowed": sorted(allowed),
                }
            )
    return out


def validate_cardinality(
    rel_type: RelationshipType, *, source_existing: int, target_existing: int
) -> None:
    """Validate cardinality given the existing link counts of this type.

    ``source_existing`` is how many links of this type the source already has as
    a source; ``target_existing`` is how many the target already has as a target.
    Raises :class:`CardinalityViolationError` (SCHEMA-024) on a violation.
    """
    if source_is_constrained(rel_type.cardinality) and source_existing >= 1:
        raise CardinalityViolationError(
            f"cardinality '{rel_type.cardinality}' permits at most one "
            f"'{rel_type.id}' link from this source"
        )
    if target_is_constrained(rel_type.cardinality) and target_existing >= 1:
        raise CardinalityViolationError(
            f"cardinality '{rel_type.cardinality}' permits at most one "
            f"'{rel_type.id}' link into this target"
        )
