"""Pure enforcement helpers for the Asset metadata write path.

The enforcement order is **validate → editability → grants → gate**, run
server-side at the scope owner on every write form (user patch + system
envelope). This module owns the middle two steps as pure functions so both the
domain write core and the tests exercise identical logic:

* :func:`editability_errors` — field-level ``editable=false`` rejection.
  Editability floors are **unoverridable**: a field the compiled
  artifact marks ``editable=false`` can never be written, and dry-run/preview
  is no exception.
* :func:`assert_write_grant` / :func:`MetadataGrantDenied` — the ``write`` grant
  check via the ONE shared matcher (:func:`shared_utilities.metadata_grants.grants_allow`),
  raising a typed 403 the route maps to a Forbidden response.

Nothing here calls AWS or reads capabilities — the caller resolves the compiled
artifact's ``x-medialake-capabilities`` block (no extra Schema call)
and hands the per-namespace capability map in.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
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
    failure: 422 ``ASSET_VALIDATION_FAILED``, nothing persists.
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


def has_pipeline_authority(
    *, principal_type: str | None, run_id: str | None, provenance_verified: bool | None
) -> bool:
    """True only for the pipeline's own signed call with a verified producing run.

    A metadata write may skip the caller's namespace grant only when a pipeline
    node writes for a run the Pipelines service verified. Two things are needed:

    * the run verified (``run_id`` present and ``provenance_verified``), and
    * the caller is a service principal. A user or API-key caller can replay any
      historical production run id, so for them the run is provenance only and
      their own grant still decides. Same rule as the entities route.

    ``declaredWriteTargets`` is deliberately NOT an authority signal: it comes
    from the request body, so a caller could name its own target. It still narrows
    a pipeline write (an undeclared target is refused), but it never replaces the
    grant check.
    """
    return bool(run_id and provenance_verified and principal_type == "service")


def assert_write_grant(
    grants: list[Any],
    namespace: str,
    *,
    grant_tenant_id: str,
    resource_tenant_id: str,
    scope: str = "asset",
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


#: Write modes ordered by how much they RESTRAIN a write. ``direct`` publishes,
#: ``gated`` publishes only a compliant/confident write, ``review`` always holds.
WRITE_MODE_RANK = {"direct": 0, "gated": 1, "review": 2}


class WriteModeOverrideDenied(Exception):
    """A ``writeModeOverride`` would loosen the namespace policy without authority (403).

    ``unresolvable`` is True when the caller's grants could not be read; the
    override is refused rather than trusted.
    """

    def __init__(self, message: str, *, unresolvable: bool = False) -> None:
        self.unresolvable = unresolvable
        super().__init__(message)


def authorize_write_mode_override(
    override: str | None,
    *,
    policy_mode: str | None,
    namespace: str,
    grants: Callable[[], list[Any]],
    tenant_id: str,
    scope: str = "asset",
) -> str | None:
    """Return the override to apply, or None to follow policy; raise if not allowed.

    An override may only ever make a write **more** conservative. Moving up
    :data:`WRITE_MODE_RANK` is free: being more careful than policy needs no
    authority. Moving DOWN is a claim to publish past the namespace's own policy
    (``require_compliant``, ``confidence_threshold``), and the platform's name for
    that authority is the ``promote`` metadata action. So a loosening override
    requires ``promote`` on the namespace, for every caller.

    * An unknown override value is ignored (None): it is not a request to loosen,
      and failing the write on a typo would be worse than following policy.
    * An unknown policy mode counts as the strictest, so any override loosens.
      The gate already fails closed to candidate on an unknown mode; this keeps
      the permission check consistent with it.
    * ``grants`` is called only when the override loosens. Any failure reading
      them refuses the override (:class:`WriteModeOverrideDenied` with
      ``unresolvable=True``): an unknown authority may not loosen a gate.
    """
    if override not in WRITE_MODE_RANK:
        return None
    policy_rank = WRITE_MODE_RANK.get(policy_mode, max(WRITE_MODE_RANK.values()))
    if WRITE_MODE_RANK[override] >= policy_rank:
        return override
    try:
        caller_grants = grants()
    except Exception as exc:  # noqa: BLE001 — grant resolution must fail CLOSED here.
        raise WriteModeOverrideDenied(
            f"writeModeOverride '{override}' could not be authorized; the write follows policy.",
            unresolvable=True,
        ) from exc
    try:
        assert_write_grant(
            caller_grants,
            namespace,
            grant_tenant_id=tenant_id,
            resource_tenant_id=tenant_id,
            scope=scope,
            action="promote",
        )
    except MetadataGrantDenied as exc:
        raise WriteModeOverrideDenied(
            f"writeModeOverride '{override}' would publish past the '{policy_mode}' policy on "
            f"namespace '{namespace}'; that requires the promote grant. Omit the override to "
            "follow policy, or use destination='candidate' to hold a draft."
        ) from exc
    return override


#: Largest serialized namespace value one write may store. The value is kept in
#: its own MetaVersion row and again in the META#CORE mirror, and DynamoDB caps an
#: item at 400 KB, so the version row needs room for its provenance stamp too.
MAX_NAMESPACE_VALUE_BYTES = 256 * 1024

#: Budget for the whole META#CORE item after the write lands, measured as JSON.
#: JSON is a slight overestimate of DynamoDB's item size (quotes and punctuation),
#: which keeps a margin under the 400 KB limit.
MAX_CORE_ITEM_BYTES = 350 * 1024


class MetadataTooLarge(Exception):
    """A metadata write would exceed the per-value or whole-item budget (413).

    Raised before anything is persisted. Not a ``ValueError``: routes map
    ``ValueError`` to 404, and this is not a missing asset.
    """

    def __init__(self, message: str, *, namespace: str | None = None) -> None:
        self.namespace = namespace
        super().__init__(message)


def serialized_size(obj: Any) -> int:
    """UTF-8 byte length of ``obj`` as compact JSON (Decimals and dates as strings)."""
    return len(
        json.dumps(obj, default=str, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    )


def assert_metadata_fits(core: Mapping[str, Any], updates: Mapping[str, Any]) -> None:
    """Refuse a write whose values or resulting META#CORE would not fit.

    ``updates`` maps each namespace to the value it would store. Every value must
    be within :data:`MAX_NAMESPACE_VALUE_BYTES`, and the core item with those
    values merged into its ``metadata`` mirror must be within
    :data:`MAX_CORE_ITEM_BYTES`. The mirror check assumes every value lands in
    production: a candidate that could never be promoted is not worth storing.
    Callers run this before writing anything, so an oversized write leaves no
    orphan version or alias behind.
    """
    for namespace, value in updates.items():
        size = serialized_size(value)
        if size > MAX_NAMESPACE_VALUE_BYTES:
            raise MetadataTooLarge(
                f"Metadata for namespace '{namespace}' is {size} bytes; the limit is "
                f"{MAX_NAMESPACE_VALUE_BYTES} bytes per namespace.",
                namespace=namespace,
            )
    merged = {**dict(core.get("metadata") or {}), **dict(updates)}
    size = serialized_size({**dict(core), "metadata": merged})
    if size > MAX_CORE_ITEM_BYTES:
        raise MetadataTooLarge(
            f"The asset's metadata would be {size} bytes after this write; the limit is "
            f"{MAX_CORE_ITEM_BYTES} bytes for all namespaces together."
        )
