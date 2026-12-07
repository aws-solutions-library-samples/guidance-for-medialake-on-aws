"""The semantic stage at the API edge: run the rules, raise the envelope.

Two halves, and this is the small one:

* **Resolution** — every fact the rules judge against — moved to
  ``infra/semantic_resolution.py``, because the revalidation worker
  needs the *same* answers and lives in a different Lambda. A view that publishes clean
  and is then flagged by the drift plane (or the reverse) is the system arguing with
  itself in front of an admin who can see neither half, so there is one resolver in the
  domain layer both Lambdas mount, and neither is allowed a copy.
* **Refusal** — turning blocking findings into ``ENTITYVIEW-010`` (422) — is what stays
  here, because raising an HTTP envelope is an API concern and the worker has no HTTP
  to raise into. The worker writes a FLAGS row from the same findings instead.

``build_resolution_inputs`` is re-exported so the gate remains the one import site for
route code; there is nothing else in this module's public surface.

"""

from __future__ import annotations

from typing import Any

from domain.errors import ViewSemanticValidationError
from domain.view_definitions import SCOPE_TENANT, scope_for_partition
from domain.view_semantics import (
    SEVERITY_BLOCKING,
    ResolutionInputs,
    SemanticFinding,
    blocking_findings,
    publish_gate_findings,
    unresolved_field_set,
    validate_semantics,
)
from infra.semantic_resolution import build_resolution_inputs

__all__ = [
    "build_resolution_inputs",
    "enforce_publish_gate",
    "enforce_semantics",
]


def _raise_if_blocking(
    findings: list[SemanticFinding],
    definition: Any,
    inputs: ResolutionInputs,
    message: str,
) -> None:
    blocking = blocking_findings(findings)
    if not blocking:
        return
    warnings = [f for f in findings if f.severity != SEVERITY_BLOCKING]
    raise ViewSemanticValidationError(
        message,
        errors=[f.to_dict() for f in blocking],
        warnings=[f.to_dict() for f in warnings],
        field_set_resolved=not unresolved_field_set(definition, inputs),
    )


def enforce_semantics(
    definition: Any, tenant_id: str, entity_type_id: str, *, scope: str = SCOPE_TENANT
) -> None:
    """Save-time gate: run the validator, refuse on any blocking finding."""
    inputs = build_resolution_inputs(definition, tenant_id, entity_type_id, scope=scope)
    _raise_if_blocking(
        validate_semantics(definition, inputs),
        definition,
        inputs,
        "View definition failed semantic validation",
    )


def enforce_publish_gate(definition: Any, partition_tenant_id: str, entity_type_id: str) -> None:
    """Publish-time gate: every save-time rule PLUS the publish-only ones.

    Separate from :func:`enforce_semantics` because a DRAFT is allowed to violate
    the publish-only rules while it is being built — an author mid-composition
    legitimately has no content section yet, and refusing that save would make
    the editor unusable.

    Takes the PARTITION rather than a scope string because that is what the
    bodyless lifecycle verbs resolve (``writable_partition_for_request``); the
    reserved SYSTEM partition IS the platform scope, so the catalog-completeness
    question answers the same way through :func:`scope_for_partition`.
    """
    inputs = build_resolution_inputs(
        definition,
        partition_tenant_id,
        entity_type_id,
        scope=scope_for_partition(partition_tenant_id),
    )
    _raise_if_blocking(
        publish_gate_findings(definition, inputs),
        definition,
        inputs,
        "Draft failed the publish gate; publish refused",
    )
