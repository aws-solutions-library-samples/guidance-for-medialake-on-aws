"""The structural gate every ``/entity-views`` write passes (shared helper).

One place for the write-path checks so POST and PUT can never drift:

1. **Structural validation** against the ``contracts/entity-view-definition/``
   JSON Schema — field-level ``ENTITYVIEW-001`` errors.
2. **Path/body agreement** — a definition for type X saved under path Y is
   incoherent (``ENTITYVIEW-001`` with a field error, not a silent re-key).
3. **Platform-scope fence** — ``scope=platform`` maps to the
   service-write-only ``TENANT#SYSTEM`` partition. At first all
   platform-scope writes were rejected with ``ENTITYVIEW-005``; this opens the one
   sanctioned door, and only that one: the **deploy-time system installer**
   (:func:`~shared_utilities.system_identity.is_system_installer` — a SigV4
   service principal *whose acting user is the installer*), every other caller
   still gets ``ENTITYVIEW-005`` — including a JWT holding
   ``entity-views:publish``, **and including a SigV4 service principal acting on
   a human's behalf**. That second exclusion is the whole correction: the
   authorizer sets ``principalType=SERVICE`` unconditionally for any SigV4
   caller, and the templates import engine signs every destination call on the
   initiating user's behalf — so ``is_service`` alone admitted every tenant
   editor who clicked Import on a ``scope: platform`` resource. ``scope=tenant``
   resolving into the SYSTEM partition (a caller whose tenant id IS the reserved
   partition id) is the same surface reached sideways and is gated identically,
   so the two checks stay symmetric.
4. **Unknown-type check** against the entities domain's local type-catalog
   projection (maintained by the ``project_schema_types`` worker — SYSTEM +
   tenant partitions). A projection miss is **not** the answer: the authoritative
   Schema catalog is asked before anything is refused, because the
   requests that miss are the ones where the type was just created. Denied by the
   owner is ``ENTITYVIEW-002``; an owner that could not be reached is
   ``ENTITYVIEW-038`` (503), which is a different sentence and a different remedy.
5. **Semantic validation** — the ONE validator in
   ``domain/view_semantics.py``, resolved against the relationship catalog and
   the type's compiled field set by ``routes/semantic_gate.py``. Blocking
   findings raise ``ENTITYVIEW-010`` carrying every finding with its own
   ``011``..``028`` rule code. It runs LAST because it is the only stage that
   costs a schema resolve.
"""

from __future__ import annotations

import logging
from typing import Any

from domain.entity_types import STATUS_DEPRECATED
from domain.errors import (
    PlatformScopeWriteForbiddenError,
    TypeCatalogUnavailableError,
    UnknownEntityTypeError,
    ViewDefinitionValidationError,
)
from domain.view_definitions import (
    SCOPE_PLATFORM,
    SCOPE_TENANT,
    partition_tenant_for_scope,
    validate_definition,
)
from handler import app
from infra.entity_type_authority import TypeVerdict, confirm_entity_type
from infra.repositories import SYSTEM_TENANT_ID, EntityRepository
from routes.semantic_gate import enforce_semantics

from shared_utilities import get_current_context
from shared_utilities.system_identity import is_system_installer

logger = logging.getLogger(__name__)

_entity_repository = EntityRepository()

#: The bodyless-lifecycle scope selector's query-parameter name.
SCOPE_QUERY_PARAM = "scope"


def require_known_entity_type(tenant_id: str, entity_type_id: str) -> None:
    """Public alias of :func:`_require_known_entity_type`, for callers that must ask EARLY.

    The generation route pays for a model invocation before it reaches
    ``validate_and_gate``, so it has to run this check first: a type this service will refuse
    would otherwise be discovered AFTER the spend, and the author would receive an
    ENTITYVIEW-002 (or a 503) instead of the draft the route promises. Exported rather than
    reached through the private name so the dependency is declared, and rather than
    re-implemented so the two paths cannot answer the type question differently.
    """
    _require_known_entity_type(tenant_id, entity_type_id)


def _require_known_entity_type(tenant_id: str, entity_type_id: str) -> None:
    """Reject a definition bound to a type that does not exist — asking the owner first.

    "Known" = a non-deprecated ``ENTITYTYPE#`` row in the reserved SYSTEM partition or
    the caller's tenant partition (the same rows ``GET /entities/types`` serves).

    That projection is event-maintained, so a miss is **not** the answer: the cases that
    miss are overwhelmingly the ones where the type was just created — the Schema
    Builder hand-off offering a page the instant a publish returns, and the
    Templates import engine creating a type and its view in one run. On a
    miss the authoritative catalog is asked (:mod:`infra.entity_type_authority`), and
    all three of its answers are reported as themselves:

    * confirmed → admit; the projection will catch up
    * denied → ``ENTITYVIEW-002``, now with the owner behind it
    * asked and silent → ``ENTITYVIEW-038`` (503), which is neither
    * no seam configured → ``ENTITYVIEW-002``; the projection is the only answer there
      is, which is what this check has always been

    The SYSTEM partition is exempt from the fallback: the Schema service's tenant-scoped
    routes refuse ``SYSTEM`` as a tenant id, so there is nothing to ask. An installer
    write into that partition already runs after the system-type seeder by a CDK stack
    dependency, which is the ordering fix for the one lag this cannot cover.
    """
    rows = _entity_repository.list_entity_types(SYSTEM_TENANT_ID)
    if tenant_id != SYSTEM_TENANT_ID:
        rows = rows + _entity_repository.list_entity_types(tenant_id)
    known = {
        row.get("entity_type_id")
        for row in rows
        if row.get("entity_type_id") and row.get("status") != STATUS_DEPRECATED
    }
    if entity_type_id in known:
        return

    if tenant_id == SYSTEM_TENANT_ID:
        raise UnknownEntityTypeError(f"Unknown entity type '{entity_type_id}'")

    verdict = confirm_entity_type(entity_type_id, tenant_id)
    if verdict is TypeVerdict.EXISTS:
        logger.info(
            "Entity type confirmed by the authoritative catalog after a projection miss",
            extra={"entity_type_id": entity_type_id, "tenant_id": tenant_id},
        )
        return
    if verdict is TypeVerdict.UNKNOWN:
        raise TypeCatalogUnavailableError(entity_type_id=entity_type_id)
    raise UnknownEntityTypeError(f"Unknown entity type '{entity_type_id}'")


def require_partition_writable(partition_tenant_id: str) -> None:
    """Reject non-service writes into the reserved SYSTEM partition.

    The lifecycle verbs (publish/archive/rollback) act on STORED
    rows, so they never pass ``validate_and_gate``; this is the same
    installer-only fence (check 3 above) for routes without a request
    definition. A SYSTEM-partition lifecycle write is a platform-scope write:
    only the deploy-time installer may perform it — every other caller
    gets the typed ENTITYVIEW-005, a JWT and an on-behalf-of service principal
    alike. ``is_service`` alone is NOT the predicate: see
    :func:`~shared_utilities.system_identity.is_system_installer` for why a
    tenant-initiated template import is also a SigV4 service principal.
    """
    if partition_tenant_id == SYSTEM_TENANT_ID and not is_system_installer(get_current_context()):
        raise PlatformScopeWriteForbiddenError(
            "Lifecycle writes to the reserved SYSTEM partition are installer-only"
        )


# ---------------------------------------------------------------------------
# The bodyless-lifecycle scope selector
# ---------------------------------------------------------------------------


def partition_for_request(ctx_tenant_id: str, scope_param: str | None) -> str:
    """Resolve which partition a bodyless lifecycle call addresses.

    The two halves of the ``/entity-views`` write surface derive their partition
    differently, and the asymmetry made the platform partition unreachable end to
    end. Routes carrying a definition read the partition from the **body's**
    ``scope`` (``validate_and_gate`` → :func:`partition_tenant_for_scope`), so
    ``POST /entity-views`` can land in ``TENANT#SYSTEM``. Routes carrying no
    definition — publish, rollback, archive, delete-draft, get — read it from the
    **caller's tenant**, so publish looked for the draft in the installer's own
    partition and 404'd (``ENTITYVIEW-006``) on a draft sitting in SYSTEM. And the
    caller cannot close the gap by naming SYSTEM as its tenant: the authorizer
    refuses a service call whose tenant id is reserved, in any casing,
    which is the property that makes "service-write-only partition" enforceable.

    So the selector is an explicit query parameter, and this is the one place it
    resolves:

    * absent / ``""`` / ``tenant`` → the caller's own partition. Byte-for-byte
      today's behaviour, which is what keeps this a pure addition.
    * ``platform`` → the reserved SYSTEM partition. Callers of a WRITE verb must
      additionally pass :func:`require_partition_writable`; a READ deliberately
      does not (a tenant admin may legitimately read the platform default — that
      is what resolution does on their behalf on every page open, and applying the
      write fence here would break rung-2 introspection for every tenant).
    * anything else → ``ENTITYVIEW-007`` (``InvalidScopeError``, 400). Never a
      fall-through to tenant: a typo'd ``?scope=platfrom`` must not quietly
      publish the tenant's own copy.

    It resolves through the same domain mapper the body-carrying routes use, so
    the two halves of the surface cannot drift apart again — which is the whole
    reason this is one function and not five call sites.
    """
    return partition_tenant_for_scope((scope_param or "").strip() or SCOPE_TENANT, ctx_tenant_id)


def _scope_param() -> str | None:
    """The raw ``?scope=`` selector off the current request, if present."""
    return (app.current_event.query_string_parameters or {}).get(SCOPE_QUERY_PARAM)


def writable_partition_for_request(ctx_tenant_id: str) -> str:
    """The partition a bodyless lifecycle **write** addresses, fenced.

    :func:`partition_for_request` then :func:`require_partition_writable`, in that
    order, so a JWT caller asking for ``?scope=platform`` gets ``ENTITYVIEW-005``
    before anything is read or written.
    """
    partition_tenant_id = partition_for_request(ctx_tenant_id, _scope_param())
    require_partition_writable(partition_tenant_id)
    return partition_tenant_id


def readable_partition_for_request(ctx_tenant_id: str) -> str:
    """The partition a bodyless lifecycle **read** addresses. NOT write-fenced.

    Deliberately separate from :func:`writable_partition_for_request` rather than a
    boolean on one function: the difference is a security decision, and it should
    be legible at the call site rather than hidden in an argument.
    """
    return partition_for_request(ctx_tenant_id, _scope_param())


def validate_and_gate(
    definition: Any,
    tenant_id: str,
    *,
    path_entity_type_id: str | None = None,
) -> tuple[str, str]:
    """Run the full write gate; return ``(entity_type_id, scope)`` on success.

    Raises the typed ``ENTITYVIEW-0xx`` errors documented in the module
    docstring, in that order (validation before scope so a caller never
    learns type-catalog facts from a payload that isn't even well-formed).
    """
    errors = validate_definition(definition)
    if errors:
        raise ViewDefinitionValidationError(errors=[e.to_dict() for e in errors])

    entity_type_id: str = definition["entityTypeId"]
    if path_entity_type_id is not None and entity_type_id != path_entity_type_id:
        raise ViewDefinitionValidationError(
            "Definition entityTypeId does not match the request path",
            errors=[
                {
                    "field": "entityTypeId",
                    "rule": "match",
                    "message": (
                        f"definition entityTypeId '{entity_type_id}' does not match "
                        f"path entity type '{path_entity_type_id}'"
                    ),
                }
            ],
        )

    scope: str = definition.get("scope", SCOPE_TENANT)
    # The one sanctioned platform-scope writer: the deploy-time
    # installer. TWO terms, and the second is the one that matters — SigV4
    # transport AND an acting user id of ``system-installer``. A JWT holding
    # ``entity-views:create`` is refused, which is the negative the AC names as a
    # deliverable; so is a SigV4 service principal acting on a tenant user's
    # behalf, which is what EVERY tenant-initiated template import presents
    # (``iam_strategy`` sets ``principalType=SERVICE`` unconditionally and the
    # import engine signs on the initiating user's behalf). Compared the same way
    # ``require_partition_writable`` compares it, so the document path and the
    # lifecycle path agree by construction.
    if scope == SCOPE_PLATFORM and not is_system_installer(get_current_context()):
        raise PlatformScopeWriteForbiddenError()

    # ``scope=tenant`` with the reserved SYSTEM partition id as the caller's
    # tenant would resolve into the service-write-only ``TENANT#SYSTEM``
    # partition through the tenant path — the same surface the platform-scope
    # rejection above fences, reached sideways. Reject identically
    # (ENTITYVIEW-005) for everyone but the installer, on the same two-term
    # predicate: one relaxed branch and one strict branch would be the drift the
    # symmetry exists to prevent.
    if tenant_id == SYSTEM_TENANT_ID and not is_system_installer(get_current_context()):
        raise PlatformScopeWriteForbiddenError(
            "Tenant-scope writes cannot target the reserved SYSTEM partition"
        )

    _require_known_entity_type(tenant_id, entity_type_id)

    # SEMANTIC stage. Deliberately LAST: it resolves the type's field
    # set and the relationship catalog, so running it before the cheap structural
    # and authz checks would spend a schema resolve on a payload that is not even
    # well-formed — and would let an unauthorized caller learn type-catalog facts.
    #
    # Resolved against the partition the definition will LIVE in, not the caller's
    # tenant. For a tenant write they are the same; for a platform write they are
    # not, and using the caller's tenant would judge a platform definition against
    # one arbitrary tenant's schemas while the publish gate (which only has the
    # partition) judged the same body against SYSTEM — save-clean/publish-refused,
    # and the reverse, both reachable from one document.
    #
    # ``scope`` also decides whether the relationship catalog that partition can
    # read is the one the definition resolves against (a platform view resolves
    # against N tenant catalogs its author cannot see).
    enforce_semantics(
        definition,
        partition_tenant_for_scope(scope, tenant_id),
        entity_type_id,
        scope=scope,
    )
    return entity_type_id, scope
