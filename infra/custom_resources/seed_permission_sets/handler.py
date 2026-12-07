"""CloudFormation Custom Resource handler for seeding system permission sets.

Seeds the immutable system permission sets (Viewer, Editor, Tenant
administrators, Platform operators) and the role assignments on deployment for
the ``default`` tenant. On
``Create`` the items are written unconditionally (fresh stack). On ``Update``
(triggered by a ``DefinitionsHash`` property change) the items are OVERWRITTEN
so definition changes propagate to already-seeded tenants.

The system-set definitions and item-writers are NOT defined here — they live in
the single source of truth ``shared_utilities.system_permission_sets`` (anti-drift), imported from the shared-utilities Lambda layer. This handler
is the deploy-time entry point: it seeds ONLY the ``default`` tenant
(``is_default=True``), the only tenant with the ``platform-operators`` set.
Runtime per-tenant provisioning seeds every other tenant without it.

Called by the CDK Provider framework — the Provider handles CloudFormation
response lifecycle. This handler returns a physical resource ID on success
or raises on failure.

"""

import logging
import os

import boto3
from shared_utilities.system_permission_sets import (
    SYSTEM_PERMISSION_SETS,
    build_system_permission_sets,
    seed_role_assignments,
    seed_role_resolved_permissions,
    seed_system_sets,
)

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

# Re-exported for backward compatibility with importers (the
# anti-drift guardrail and the deploy-seed unit tests load these names). The
# definitions themselves live in ``shared_utilities.system_permission_sets``.
__all__ = [
    "SYSTEM_PERMISSION_SETS",
    "handler",
    "reconcile_all_tenants",
]

#: The seeded system permission-set ids of the ``default`` tenant.
_SYSTEM_PS_IDS = tuple(sorted(SYSTEM_PERMISSION_SETS))
#: The system sets of a NON-default tenant (no platform-operators), which is
#: what ``reconcile_all_tenants`` re-applies and announces.
_TENANT_PS_IDS = tuple(sorted(build_system_permission_sets(is_default=False)))


# ---------------------------------------------------------------------------
# Cross-tenant reconciliation (definitions changed → re-apply everywhere)
# ---------------------------------------------------------------------------


def _discover_provisioned_tenants(table) -> set[str]:
    """Every tenant that carries seeded system permission sets.

    Enumerated from the permissions table itself (the system-set METADATA rows
    are written by exactly two paths — this seed and runtime provisioning — so
    their presence IS the definition of "provisioned"). A paginated scan is
    acceptable here: this runs once per deploy that changes the definitions.
    """
    tenants: set[str] = set()
    # The IN list is generated from _SYSTEM_PS_IDS — the same closed set the
    # sweep re-applies — so adding a fourth system set cannot leave discovery
    # filtering on a stale hardcoded trio.
    id_placeholders = {f":ps{i}": ps_id for i, ps_id in enumerate(_SYSTEM_PS_IDS)}
    scan_kwargs: dict = {
        "FilterExpression": (
            "#t = :ps AND SK = :meta AND permission_set_id IN (" + ", ".join(id_placeholders) + ")"
        ),
        "ExpressionAttributeNames": {"#t": "type"},
        "ExpressionAttributeValues": {
            ":ps": "PERMISSION_SET",
            ":meta": "METADATA",
            **id_placeholders,
        },
        "ProjectionExpression": "tenant_id",
    }
    while True:
        resp = table.scan(**scan_kwargs)
        for item in resp.get("Items", []):
            if item.get("tenant_id"):
                tenants.add(item["tenant_id"])
        last_key = resp.get("LastEvaluatedKey")
        if not last_key:
            return tenants
        scan_kwargs["ExclusiveStartKey"] = last_key


def _marker_key(tenant_id: str) -> dict:
    return {"PK": f"TENANT#{tenant_id}#SYSTEM_SEED", "SK": "MARKER"}


def _applied_hash(table, tenant_id: str) -> str:
    resp = table.get_item(Key=_marker_key(tenant_id))
    return resp.get("Item", {}).get("applied_hash", "")


def _record_applied_hash(table, tenant_id: str, definitions_hash: str) -> None:
    table.put_item(
        Item={
            **_marker_key(tenant_id),
            "type": "SYSTEM_SEED_MARKER",
            "tenant_id": tenant_id,
            "applied_hash": definitions_hash,
        }
    )


#: "Use the shared transport" — EventsV2 when EVENT_BUS_ARN is set, else classic.
_SHARED_TRANSPORT = object()


def _emit_permission_set_updated(events_client, bus_name: str, tenant_id: str) -> None:
    """Fan re-resolution out through the REAL resolution worker.

    ``PermissionSetUpdated`` makes resolve_team_permissions recompute every
    principal (USER + TEAM) assigned each system set, honouring any
    tenant-customized team assignments — which is why the sweep does NOT
    rewrite RESOLVED_PERMISSIONS rows itself from the default assignments.

    Raises on any rejected entry: ``put_events`` reports per-entry failures in
    the response body, not as an exception, so an unchecked call could drop the
    re-resolution fan-out while the caller still records the applied-hash
    marker — the tenant's RESOLVED_PERMISSIONS would then stay stale with no
    later deployment ever retrying.
    """
    import json

    entries = [
        {
            "Source": "media-lake.permissions",
            "DetailType": "PermissionSetUpdated",
            "Detail": json.dumps(
                {"tenant_id": tenant_id, "permission_set_id": ps_id, "performed_by": "system"}
            ),
            "EventBusName": bus_name,
        }
        for ps_id in _TENANT_PS_IDS
    ]
    # The shared transport sends to EventsV2 when EVENT_BUS_ARN is set (grouped by
    # permission set) and raises on any rejected entry, as this sweep requires. An
    # injected classic client (tests) keeps the classic path.
    from shared_utilities.events import PublishRejectedError, put_entries_or_raise

    try:
        put_entries_or_raise(
            entries, client=None if events_client is _SHARED_TRANSPORT else events_client
        )
    except PublishRejectedError as exc:
        raise RuntimeError(f"PermissionSetUpdated fan-out for tenant {tenant_id}: {exc}") from exc


def reconcile_all_tenants(
    table,
    definitions_hash: str,
    default_tenant_id: str,
    events_client=None,
    bus_name: str = "",
) -> int:
    """Re-apply the SYSTEM permission sets to every provisioned tenant.

    Runtime provisioning is deliberately create-only (idempotent TenantCreated
    re-delivery must not clobber tenant customisations of NON-system rows), so
    a tenant provisioned before a system-set change kept its old copy forever.
    This sweep closes that gap. Guarantees:

    * touches ONLY the system sets (never tenant-authored ones, never team or
      role assignments — provisioning writes those);
    * idempotent — a per-tenant marker records the applied definitions hash,
      so an unchanged tenant is a single GetItem no-op;
    * emits ``PermissionSetUpdated`` so the resolution worker recomputes
      RESOLVED_PERMISSIONS for every assigned principal (and therefore the
      claims minted into future tokens).

    Returns the number of tenants actually re-seeded.
    """
    reconciled = 0
    for tenant_id in sorted(_discover_provisioned_tenants(table)):
        if tenant_id == default_tenant_id:
            continue  # force-seeded by the main path above, marker written there
        if _applied_hash(table, tenant_id) == definitions_hash:
            continue
        logger.info("Reconciling system sets for tenant %s", tenant_id)
        seed_system_sets(table, tenant_id, is_default=False, force=True)
        if events_client is not None and bus_name:
            _emit_permission_set_updated(events_client, bus_name, tenant_id)
        _record_applied_hash(table, tenant_id, definitions_hash)
        reconciled += 1
    return reconciled


# ---------------------------------------------------------------------------
# Provider framework handler
# ---------------------------------------------------------------------------


def handler(event, context):  # noqa: ARG001
    """Lambda entry point — called by CDK Provider framework.

    The Provider framework handles CloudFormation response lifecycle.
    This handler processes Create/Update/Delete request types. Seeding runs
    only for the ``default`` tenant (``is_default=True``).

    On ``Update``, ``force=True`` is used so that changed definitions overwrite
    existing rows — fixing the silent-no-update gap where conditional writes
    would skip already-seeded items.
    """
    request_type = event.get("RequestType", "")
    props = event.get("ResourceProperties", {})
    table_name = props.get("TableName", "")
    tenant_id = props.get("DefaultTenantId", "default")
    definitions_hash = props.get("DefinitionsHash", "unknown")

    physical_resource_id = f"seed-permissions-{tenant_id}"

    logger.info(
        "Handling %s for tenant %s on table %s (definitions_hash=%s)",
        request_type,
        tenant_id,
        table_name,
        definitions_hash,
    )

    if request_type in ("Create", "Update"):
        dynamodb = boto3.resource("dynamodb")
        table = dynamodb.Table(table_name)

        # On Update the definitions have changed (DefinitionsHash property
        # changed) — force-overwrite existing items so the new shape lands.
        # On Create the items don't exist yet, so force has no practical
        # difference but keeps the code path unified.
        force = request_type == "Update"

        if force:
            logger.info(
                "Update detected — overwriting existing seed items for tenant %s",
                tenant_id,
            )
        else:
            logger.info(
                "Create detected — writing seed items for tenant %s (skip if exists)",
                tenant_id,
            )

        # The deploy-time seed provisions the ``default`` tenant, the only one
        # with the platform-operators set (is_default=True).
        seed_system_sets(table, tenant_id, is_default=True, force=force)
        seed_role_assignments(table, tenant_id, force=force)
        seed_role_resolved_permissions(table, tenant_id, is_default=True, force=force)
        _record_applied_hash(table, tenant_id, definitions_hash)

        # Definitions changed → re-apply the SYSTEM sets to every OTHER
        # provisioned tenant too. Runtime provisioning is create-only by
        # design, so without this sweep a tenant created before the change
        # keeps its old copy forever.
        if force:
            bus_name = props.get("EventBusName", "") or os.environ.get("EVENT_BUS_NAME", "")
            # The fan-out runs only with a client (tests pass a fake). In production
            # the sentinel tells _emit_permission_set_updated to let the shared
            # transport choose EventsV2 or classic.
            events_client = _SHARED_TRANSPORT if bus_name else None
            count = reconcile_all_tenants(
                table,
                definitions_hash,
                tenant_id,
                events_client=events_client,
                bus_name=bus_name,
            )
            logger.info("Cross-tenant reconciliation complete: %d tenant(s) re-seeded", count)

        logger.info("Seeding complete for tenant %s (force=%s)", tenant_id, force)

    elif request_type == "Delete":
        logger.info("Delete request — system sets are retained")

    return {"PhysicalResourceId": physical_resource_id}
