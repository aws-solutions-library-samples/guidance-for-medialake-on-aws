"""Pure enforcement helpers for the Entity metadata write path.

Entity-scope mirror of ``assets.domain.metadata_enforcement``. The
enforcement order is **validate → editability → grants → gate**, run server-side
at the scope owner on every write form (user patch + system envelope). This
module owns the middle two steps as pure functions so both the domain write core
and the tests exercise identical logic:

* :func:`editability_errors` — field-level ``editable=false`` rejection.
  Editability floors are **unoverridable**: a field the compiled
  artifact marks ``editable=false`` can never be written, and dry-run/preview
  is no exception.
* :func:`assert_write_grant` / :func:`MetadataGrantDenied` — the ``write`` grant
  check via the ONE shared matcher (:func:`shared_utilities.metadata_grants.grants_allow`),
  raising a typed 403 the route maps to a Forbidden response. The
  default scope is ``entity`` (entity metadata); the relationship-metadata path,
  if it lands, passes ``scope="relationship"``.

Nothing here calls AWS or reads capabilities — the caller resolves the compiled
artifact's ``x-medialake-capabilities`` block (no extra Schema call)
and hands the per-namespace capability map in.
"""

from __future__ import annotations

from typing import Any

from shared_utilities.metadata_grants import grants_allow


class MetadataGrantDenied(Exception):
    """Raised when the principal lacks the required metadata grant (403).

    Carries the ``action``/``namespace``/``scope`` so the route renders a
    precise Forbidden message without leaking whether the namespace exists.
    """

    def __init__(self, action: str, namespace: str, scope: str) -> None:
        self.action = action
        self.namespace = namespace
        self.scope = scope
        super().__init__(
            f"Principal lacks the '{action}' metadata grant for namespace "
            f"'{namespace}' (scope={scope})"
        )


def editability_errors(
    capabilities_by_namespace: dict[str, dict[str, Any]],
    patch: dict[str, Any],
) -> list[dict[str, str]]:
    """Field-level errors for any patched field the artifact marks non-editable.

    ``capabilities_by_namespace`` maps namespace → the ``x-medialake-capabilities``
    block (field name → capability facts, incl. ``editable``). A namespace with
    no resolved capabilities contributes no editability constraint (an
    unvalidated / unpinned namespace has no editability floor to enforce).

    Returns a list of ``{field, rule, message}`` errors (empty when nothing is
    locked). The route treats a non-empty result exactly like a validation
    failure: 422 ``ENTITY_VALIDATION_FAILED``, nothing persists.
    """
    errors: list[dict[str, str]] = []
    for namespace, fields in patch.items():
        caps = capabilities_by_namespace.get(namespace) or {}
        if not isinstance(fields, dict):
            continue
        for field_name in fields:
            field_caps = caps.get(field_name)
            if isinstance(field_caps, dict) and field_caps.get("editable") is False:
                errors.append(
                    {
                        "field": f"{namespace}.{field_name}",
                        "rule": "editable",
                        "message": (
                            f"Field '{field_name}' in namespace '{namespace}' is "
                            f"not editable (editable=false)."
                        ),
                    }
                )
    return errors


def assert_write_grant(
    grants: list[Any],
    namespace: str,
    *,
    grant_tenant_id: str,
    resource_tenant_id: str,
    scope: str = "entity",
    action: str = "write",
) -> None:
    """Assert the principal holds *action* on (namespace, scope); else raise 403.

    Deny-by-default via the shared matcher (tenant-bound, collection hard-deny).
    Raises :class:`MetadataGrantDenied` — the route maps it to 403.
    """
    allowed = grants_allow(
        grants,
        action,
        namespace,
        scope,
        grant_tenant_id=grant_tenant_id,
        resource_tenant_id=resource_tenant_id,
    )
    if not allowed:
        raise MetadataGrantDenied(action, namespace, scope)
