"""Person-identity vocabularies and lifecycle rules.

Pure domain: no AWS imports, no repository access. The transition rules here are
the contract the ``promote`` / ``verify`` / ``merge`` routes enforce, and they are
the reason those routes exist at all — ``identityKind``, ``lifecycleState`` and
``verificationState`` are ``systemDefined`` on the seeded ``person`` schema, so
SCHEMA-007 forces ``editable=False`` and no generic write path can touch them.

Why dedicated routes rather than a looser ``PATCH``: a user hand-setting
``verificationState`` to ``human_confirmed`` is precisely the audit hole the field
exists to close. Every transition therefore records an actor **and** the evidence
that authorized it — a ``reviewId`` for a human decision, a ``policyRef`` plus run
id for an unattended one. Exactly one, never neither.

The vocabularies are duplicated from the schema seeder rather than imported: the
seeder is a Schema Service worker and this is the Entity Service domain layer, so
an import would cross a domain boundary and would not be deployable (the two ship
in different Lambda bundles). ``test_identity_vocabularies_match_seeded_schema``
pins the two copies together.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from shared_utilities.exceptions import UnprocessableEntityError

# ---------------------------------------------------------------------------
# Vocabularies — closed, and validated on write
# ---------------------------------------------------------------------------

#: What KIND of identity this is. A field rather than an entity type per kind,
#: because the lifecycle promotes an ``unknown_recurring_identity`` to a
#: ``human_person`` on review and ``entity_type_id`` is baked into every
#: projection — as a type, promotion would mean delete-and-recreate and the
#: canonical id would move, defeating the whole point of having one.
#:
#: Both values are REAL identities. A character is the ``character`` entity type
#:: nothing promotes a role into a person, so the
#: reason kind is a field never applied to it.
IDENTITY_KINDS: Final[frozenset[str]] = frozenset(
    {
        "unknown_recurring_identity",
        "human_person",
    }
)

#: Entity types that live in a STORY — the narrative plane of the MovieLabs OMC
#: model. A character or a story place has no face, no voice and no identity
#: history; the person who plays a role carries all of that, linked to it by a
#: ``depicts`` edge. So every route that writes identity evidence or an identity
#: transition refuses these types (:func:`require_identity_bearing`).
#:
#: Named by type id rather than discovered: the seeder owns both types and their
#: ids are stable, and a rule that inferred "narrative" from a type's fields would
#: misclassify the first tenant type that happened to look alike.
NARRATIVE_ENTITY_TYPES: Final[frozenset[str]] = frozenset({"character", "narrative-location"})

#: A ``merged`` identity keeps its row and carries ``mergedInto``, so any id ever
#: handed out still resolves. That is why merge does not delete.
LIFECYCLE_STATES: Final[frozenset[str]] = frozenset({"draft", "active", "merged", "archived"})

VERIFICATION_STATES: Final[frozenset[str]] = frozenset(
    {"unverified", "machine_named", "human_confirmed", "disputed"}
)

#: Reachable only from a human decision. A ``policyRef`` may set
#: ``machine_named`` and no more, in every mode, whatever the caller's
#: capabilities say.
HUMAN_ONLY_VERIFICATION_STATES: Final[frozenset[str]] = frozenset({"human_confirmed"})

#: The kind a machine mints for a face that keeps appearing under no name. Always
#: a ``draft``: the label it carries is a placeholder, not an identification.
UNKNOWN_RECURRING: Final[str] = "unknown_recurring_identity"

#: Set on an entity created without a name — a machine-minted recurring identity
#: nobody has identified yet. Drafts are excluded from default browse and search
#: so an unattended deployment's entity space stays legible.
DRAFT: Final[str] = "draft"
ACTIVE: Final[str] = "active"
MERGED: Final[str] = "merged"
ARCHIVED: Final[str] = "archived"

UNVERIFIED: Final[str] = "unverified"
MACHINE_NAMED: Final[str] = "machine_named"
HUMAN_CONFIRMED: Final[str] = "human_confirmed"

#: Excluded from default browse and search.
#: ``merged`` because its content moved elsewhere and ``draft`` because it is an
#: unnamed machine mint. Both stay queryable under an explicit lifecycle filter —
#: present and linkable, just not shown.
HIDDEN_BY_DEFAULT_LIFECYCLE_STATES: Final[frozenset[str]] = frozenset({DRAFT, MERGED})

#: The complement, and what the browse/search default filter actually applies.
VISIBLE_LIFECYCLE_STATES: Final[frozenset[str]] = (
    LIFECYCLE_STATES - HIDDEN_BY_DEFAULT_LIFECYCLE_STATES
)

# ---------------------------------------------------------------------------
# Transitions
# ---------------------------------------------------------------------------

#: ``draft`` → ``active`` → ``merged`` | ``archived``. Nothing leaves ``merged``
#: except erasure: the row exists to keep a handed-out id resolvable, so
#: "unmerging" it would strand every reference that followed the pointer.
_LIFECYCLE_TRANSITIONS: Final[dict[str, frozenset[str]]] = {
    DRAFT: frozenset({ACTIVE, MERGED, ARCHIVED}),
    ACTIVE: frozenset({MERGED, ARCHIVED}),
    MERGED: frozenset(),
    ARCHIVED: frozenset({ACTIVE}),
}

#: ``unverified`` → ``machine_named`` → ``human_confirmed`` | ``disputed``.
#: A dispute is reversible (a second reviewer may confirm) and a confirmation is
#: disputable, because both are human judgements about the same evidence.
_VERIFICATION_TRANSITIONS: Final[dict[str, frozenset[str]]] = {
    UNVERIFIED: frozenset({MACHINE_NAMED, HUMAN_CONFIRMED, "disputed"}),
    MACHINE_NAMED: frozenset({HUMAN_CONFIRMED, "disputed"}),
    HUMAN_CONFIRMED: frozenset({"disputed"}),
    "disputed": frozenset({HUMAN_CONFIRMED, MACHINE_NAMED}),
}


class IdentityTransitionError(ValueError):
    """An illegal identity transition. Surfaced as 422 by the route."""

    def __init__(self, message: str, *, code: str = "ENT_INVALID_TRANSITION") -> None:
        super().__init__(message)
        self.code = code


class NotAnIdentityError(UnprocessableEntityError):
    """A narrative entity was addressed by an identity route (ENT_NOT_AN_IDENTITY).

    Its own code rather than a generic 422 because the remedy is specific and
    different from every other refusal on these routes: not "fix the value" or
    "transition the survivor instead", but "this is the wrong entity — act on the
    person who plays it".
    """

    def __init__(self, entity_id: str, entity_type_id: str) -> None:
        # A create is refused before anything exists, so it names the TYPE rather than an
        # id the caller could never look up.
        subject = (
            f"Entity '{entity_id}' is a {entity_type_id}, a narrative entity"
            if entity_id
            else f"A {entity_type_id} is a narrative entity"
        )
        super().__init__(
            f"{subject} — not an identity. Faces, voices and identity transitions belong "
            "to the person who plays or stands in for it; link that person to the "
            f"{entity_type_id} with `depicts` and act on the person instead."
        )
        self.error_code = "ENT_NOT_AN_IDENTITY"


def require_identity_bearing(item: Mapping[str, Any]) -> None:
    """Refuse an entity whose type is narrative (:data:`NARRATIVE_ENTITY_TYPES`).

    Only the narrative types are refused. Which OTHER types may carry identity
    evidence is a separate question this guard does not answer, and widening it
    would change what existing deployments accept.

    Raises:
        NotAnIdentityError: 422 when *item* is a character or a story place.
    """
    entity_type_id = item.get("entity_type_id")
    if entity_type_id in NARRATIVE_ENTITY_TYPES:
        raise NotAnIdentityError(str(item.get("entity_id") or ""), str(entity_type_id))


def validate_identity_kind(kind: str) -> str:
    """Return *kind* if it is in the closed vocabulary, else raise."""
    if kind not in IDENTITY_KINDS:
        raise IdentityTransitionError(
            f"identityKind {kind!r} is not one of {sorted(IDENTITY_KINDS)}",
            code="ENT_INVALID_IDENTITY_KIND",
        )
    return kind


def validate_lifecycle_transition(current: str | None, target: str) -> str:
    """Validate a ``lifecycleState`` move. Re-entering the current state is a no-op success.

    Idempotence is deliberate, not lenient: ``face-resolve`` retries a chunk it
    failed part-way through, and a retry that re-promotes an already-promoted
    identity must converge rather than fail the run.
    """
    if target not in LIFECYCLE_STATES:
        raise IdentityTransitionError(
            f"lifecycleState {target!r} is not one of {sorted(LIFECYCLE_STATES)}",
            code="ENT_INVALID_LIFECYCLE_STATE",
        )
    effective = current or DRAFT
    if effective == target:
        return target
    if target not in _LIFECYCLE_TRANSITIONS.get(effective, frozenset()):
        raise IdentityTransitionError(
            f"lifecycleState cannot move from {effective!r} to {target!r}"
        )
    return target


def validate_verification_transition(current: str | None, target: str, *, by_human: bool) -> str:
    """Validate a ``verificationState`` move.

    ``by_human`` is derived from the authorizing evidence, not from the caller's
    identity or capabilities: a ``reviewId`` means a person decided, a
    ``policyRef`` means a machine did. This is the single enforcement point for
    the invariant that holds in every review mode — ``human_confirmed`` is
    unreachable without a human.
    """
    if target not in VERIFICATION_STATES:
        raise IdentityTransitionError(
            f"verificationState {target!r} is not one of {sorted(VERIFICATION_STATES)}",
            code="ENT_INVALID_VERIFICATION_STATE",
        )
    if target in HUMAN_ONLY_VERIFICATION_STATES and not by_human:
        raise IdentityTransitionError(
            f"verificationState {target!r} requires a human decision "
            "(a reviewId); a policyRef can set machine_named at most",
            code="ENT_HUMAN_DECISION_REQUIRED",
        )
    effective = current or UNVERIFIED
    if effective == target:
        return target
    if target not in _VERIFICATION_TRANSITIONS.get(effective, frozenset()):
        raise IdentityTransitionError(
            f"verificationState cannot move from {effective!r} to {target!r}"
        )
    return target


def initial_lifecycle_state(*, identity_kind: str | None, named: bool) -> str:
    """``draft`` for an identity nobody has identified yet, else ``active``.

    Service-derived, never accepted from a request body: it is an assertion about
    process, and only the service can make it honestly.

    ``unknown_recurring_identity`` is ALWAYS a draft, whatever its label. That kind
    means "a face that keeps appearing and has no name", so a placeholder like
    ``Person 7`` is not an identification — and a mint has to send some label
    because ``name`` is a required field. Reading draftness off the string would
    make it depend on whether the placeholder happened to be blank; reading it off
    the kind makes it depend on what the caller actually asserted.
    """
    if identity_kind == UNKNOWN_RECURRING:
        return DRAFT
    return ACTIVE if named else DRAFT
