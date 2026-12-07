"""What a release body says about whether re-adopt can actually land. Pure.

:func:`~domain.view_update_availability.readopt_decision` answers the question Templates can
answer: *is there a newer readable release, and is anything on our side in the
way?* It cannot answer the one the write path asks, because the write path reads
the release BODY:

* ``scope: platform`` bodies are refused for every caller but the deploy
  installer (``ENTITYVIEW-005``). The shipped person and location views are
  platform seeds, and a tenant re-adopting one gets a 403 after the job has
  been submitted.
* an archetype body carries ``${entity_type_id}``, declared required with no
  default, so an import that supplies no values fails substitution
  (``TEMPLATE-013``) — again after submission.

A decision that ships coordinates for either is the never-false-flag rule broken
in the AFFIRMATIVE direction: this surface's whole vocabulary exists so an
unreachable Templates service is never drawn as ``current ✓``, and an offer that
cannot succeed is the same defect pointed the other way.

So the release body is read BEFORE re-adopt is offered — the same read the diff
already needs — and the decision is refined against it here.

## The one substitution this module performs, and why it is not a second copy

Templates owns ``substitute()``. This module does not re-implement it: it resolves,
through the shared :mod:`domain.placeholders` helpers, exactly the placeholders whose
values the ENTITIES domain is authoritative for — today only ``entity_type_id``,
which is the type being re-adopted — and refuses when any other placeholder remains.
(The wizard resolves the same placeholder for the same reason, which is why
the helpers are shared rather than duplicated.) Two things fall out of that:

1. **the diff compares like with like.** The tenant's stored definition was
   written from a SUBSTITUTED import body, and the release body is authored with
   ``${…}`` intact, so diffing them raw reports a phantom
   ``~ OPTION entityTypeId  theirs='${entity_type_id}'  mine='artwork'`` on every
   archetype-derived view — a change that does not exist, in a value that is a raw
   internal, on a surface built to avoid both.
2. **the client submits the same values the diff was computed from.** The
   decision carries them, so the import writes what the admin was shown rather
   than what a client guessed.

"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from domain.placeholders import (
    ENTITY_TYPE_PLACEHOLDER,
    placeholder_names,
    substitute_placeholders,
)
from domain.view_update_availability import ReAdoptDecision

__all__ = [
    "READOPT_REASON_PLATFORM_SCOPE_SOURCE",
    "READOPT_REASON_RELEASE_UNREADABLE",
    "READOPT_REASON_VARIABLES_REQUIRED",
    "ReleaseResolution",
    "TENANT_SCOPE",
    "resolve_release",
]

#: The release could not be read, so nothing about it is known — including
#: whether an import of it would be refused. Refusing is the fail-closed
#: direction, and it is the same principle ``unsupportedSourcePlane`` states:
#: offering a blind re-adopt is worse than naming the limit.
READOPT_REASON_RELEASE_UNREADABLE = "releaseUnreadable"
#: The release is a PLATFORM seed. Its updates arrive by deployment (the
#: installer re-imports it), and a tenant-initiated create of a platform-scope
#: view is refused by the write path's service-write-only fence.
READOPT_REASON_PLATFORM_SCOPE_SOURCE = "platformScopeSource"
#: The release declares placeholders this domain cannot fill. The values are a
#: person's answers (the wizard collects them), not something a management
#: surface may invent.
READOPT_REASON_VARIABLES_REQUIRED = "variablesRequired"

#: The one scope a tenant may create for itself.
TENANT_SCOPE = "tenant"


@dataclass(frozen=True)
class ReleaseResolution:
    """A release body, resolved as far as this domain can resolve it.

    Attributes:
        body: The body with the placeholders in :attr:`variables` substituted.
            This is what the diff must compare against, because it is what an
            import would write.
        variables: The values the client must submit with the import, so the
            written document and the diffed document are the same document.
        unresolved: Placeholder names still present. Non-empty means an import
            with :attr:`variables` alone would fail substitution.
        scope: The body's declared scope, verbatim (``None`` when it declares
            none — treated as not-tenant, because a body that does not say is
            not a body this surface may assume about).
    """

    body: dict[str, Any]
    variables: dict[str, str]
    unresolved: frozenset[str]
    scope: str | None

    @property
    def is_tenant_scoped(self) -> bool:
        return self.scope == TENANT_SCOPE


def resolve_release(body: Any, *, entity_type_id: str) -> ReleaseResolution | None:
    """Resolve a release body for one entity type, or ``None`` if unreadable.

    ``None`` is returned for a non-dict body — an unreadable release, which the
    caller turns into :data:`READOPT_REASON_RELEASE_UNREADABLE` rather than into
    an empty diff.
    """
    if not isinstance(body, dict):
        return None
    names = placeholder_names(body)
    variables = (
        {ENTITY_TYPE_PLACEHOLDER: entity_type_id}
        if ENTITY_TYPE_PLACEHOLDER in names and entity_type_id
        else {}
    )
    substituted = substitute_placeholders(body, variables)
    return ReleaseResolution(
        body=substituted,
        variables=variables,
        unresolved=frozenset(placeholder_names(substituted)),
        scope=body.get("scope") if isinstance(body.get("scope"), str) else None,
    )


def refine_decision(
    decision: ReAdoptDecision, resolution: ReleaseResolution | None
) -> ReAdoptDecision:
    """Narrow an available decision against what the release body says.

    A decision that is already refused is returned untouched: its reason was
    chosen by an ordering that names permanent obstacles before removable ones,
    and overwriting it here would re-order that specification from the outside.

    The refusals added here strip the coordinates, exactly as the refusals in
    ``readopt_decision`` do — a disabled control must not ship a usable target.
    """
    if not decision.available:
        return decision
    if resolution is None:
        return ReAdoptDecision(available=False, reason_key=READOPT_REASON_RELEASE_UNREADABLE)
    if not resolution.is_tenant_scoped:
        return ReAdoptDecision(available=False, reason_key=READOPT_REASON_PLATFORM_SCOPE_SOURCE)
    if resolution.unresolved:
        return ReAdoptDecision(available=False, reason_key=READOPT_REASON_VARIABLES_REQUIRED)
    return replace(decision, variables=dict(resolution.variables))
