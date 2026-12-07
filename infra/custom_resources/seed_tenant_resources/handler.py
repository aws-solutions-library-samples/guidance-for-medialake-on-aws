"""CloudFormation Custom Resource handler for seeding tenant resources.

Deploy-time entry point for the tenant seed registry
(``shared_utilities.system_seed_registry`` +
``shared_utilities.system_config_seeds``). It seeds the ``default`` tenant's
resources (tenant CONFIG row, system collection types, and any other registered
PER_TENANT resource) on ``Create``, and on ``Update`` — triggered by a
``DefinitionsHash`` property change — force-overwrites the ``default`` tenant's
system rows AND re-applies them to every other already-provisioned tenant. This
closes the silent-no-update gap for the config/collection-type seed the same way
``seed_permission_sets`` already does for permission sets.

Design mirrors ``infra/custom_resources/seed_permission_sets/handler.py``:

* the seed DEFINITIONS live in the shared-utilities layer (single source of truth,
  imported by both this deploy seed and the runtime provisioning worker), never
  inline here;
* a per-tenant marker records the applied definitions hash so an unchanged tenant
  is a cheap no-op;
* the sweep touches only the platform-owned SYSTEM rows (create-only providers use
  ``force=True`` here to overwrite the seeded shape) and never tenant-authored
  customizations.

The deploy seed owns only the CONFIG/collection table, so it seeds NO delegation
postures (``delegation_writer=None``): the ``default`` tenant governs itself and
needs none, and per-tenant postures for existing tenants are owned by the runtime
provisioning path (which holds the tenants-table write). Reconcile here re-applies
resource ROWS; posture backfill for legacy tenants is handled by the tenants
service, not by a table it cannot write.

"""

import logging

import boto3
from shared_utilities.system_config_seeds import register_all_providers  # noqa: F401
from shared_utilities.system_seed_registry import (
    SeedContext,
    iter_seed_providers,
    seed_tenant,
)

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

__all__ = ["handler", "reconcile_all_tenants"]


def _resolve_tables(dynamodb, props: dict) -> dict:
    """Map every provider's table env vars to a boto3 Table.

    The stack passes the concrete table names as CR properties keyed by env var
    (e.g. ``CONFIG_TABLE_NAME``). Only PER_TENANT providers need tables;
    SHARED_SYSTEM providers declare none.
    """
    needed: set[str] = set()
    for provider in iter_seed_providers():
        needed.update(provider.table_env_vars)
    tables: dict = {}
    for env_var in sorted(needed):
        table_name = props.get(env_var, "")
        if table_name:
            tables[env_var] = dynamodb.Table(table_name)
    return tables


def _marker_key(tenant_id: str) -> dict:
    return {"PK": f"TENANT#{tenant_id}#RESOURCE_SEED", "SK": "MARKER"}


def _applied_hash(config_table, tenant_id: str) -> str:
    resp = config_table.get_item(Key=_marker_key(tenant_id))
    return resp.get("Item", {}).get("applied_hash", "")


def _record_applied_hash(config_table, tenant_id: str, definitions_hash: str) -> None:
    config_table.put_item(
        Item={
            **_marker_key(tenant_id),
            "type": "RESOURCE_SEED_MARKER",
            "tenant_id": tenant_id,
            "applied_hash": definitions_hash,
        }
    )


def _discover_provisioned_tenants(config_table) -> set[str]:
    """Every tenant that has a CONFIG row (the always-a-tenant contract record).

    A paginated scan filtered to ``entity_type = TENANT`` — acceptable because
    this runs once per deploy that changes the seed definitions.
    """
    tenants: set[str] = set()
    scan_kwargs: dict = {
        "FilterExpression": "#et = :t AND SK = :cfg",
        "ExpressionAttributeNames": {"#et": "entity_type"},
        "ExpressionAttributeValues": {":t": "TENANT", ":cfg": "CONFIG"},
        "ProjectionExpression": "tenant_id",
    }
    while True:
        resp = config_table.scan(**scan_kwargs)
        for item in resp.get("Items", []):
            if item.get("tenant_id"):
                tenants.add(item["tenant_id"])
        last_key = resp.get("LastEvaluatedKey")
        if not last_key:
            return tenants
        scan_kwargs["ExclusiveStartKey"] = last_key


def reconcile_all_tenants(
    tables: dict,
    config_table,
    definitions_hash: str,
    default_tenant_id: str,
) -> int:
    """Re-apply the registry seed to every provisioned tenant (force overwrite).

    Runtime provisioning is create-only by design, so a tenant provisioned before
    a seed-definition change kept its old rows forever. This sweep closes that gap
    for every registered PER_TENANT resource at once. Idempotent via a per-tenant
    applied-hash marker. Returns the number of tenants re-seeded.
    """
    reconciled = 0
    for tenant_id in sorted(_discover_provisioned_tenants(config_table)):
        if tenant_id == default_tenant_id:
            continue  # force-seeded by the main path; marker written there
        if _applied_hash(config_table, tenant_id) == definitions_hash:
            continue
        logger.info("Reconciling tenant resources for tenant %s", tenant_id)
        seed_tenant(
            SeedContext(
                tenant_id=tenant_id,
                is_default=False,
                force=True,
                tables=tables,
                delegation_writer=None,  # deploy seed cannot write the tenants table
            )
        )
        _record_applied_hash(config_table, tenant_id, definitions_hash)
        reconciled += 1
    return reconciled


def handler(event, context):  # noqa: ARG001
    """Lambda entry point — called by the CDK Provider framework."""
    request_type = event.get("RequestType", "")
    props = event.get("ResourceProperties", {})
    default_tenant_id = props.get("DefaultTenantId", "default")
    definitions_hash = props.get("DefinitionsHash", "unknown")

    physical_resource_id = f"seed-tenant-resources-{default_tenant_id}"

    logger.info(
        "Handling %s for default tenant %s (definitions_hash=%s)",
        request_type,
        default_tenant_id,
        definitions_hash,
    )

    if request_type in ("Create", "Update"):
        dynamodb = boto3.resource("dynamodb")
        tables = _resolve_tables(dynamodb, props)
        config_table = tables.get("CONFIG_TABLE_NAME")
        if config_table is None:
            raise RuntimeError("CONFIG_TABLE_NAME property is required to seed tenant resources")

        force = request_type == "Update"

        # Seed the default tenant (is_default=True → is_default flag on the row,
        # no delegation postures). force overwrites on Update so definition
        # changes land.
        seed_tenant(
            SeedContext(
                tenant_id=default_tenant_id,
                is_default=True,
                force=force,
                tables=tables,
                delegation_writer=None,
            )
        )
        _record_applied_hash(config_table, default_tenant_id, definitions_hash)

        if force:
            count = reconcile_all_tenants(tables, config_table, definitions_hash, default_tenant_id)
            logger.info("Cross-tenant resource reconciliation: %d tenant(s) re-seeded", count)

        logger.info("Tenant resource seeding complete (force=%s)", force)

    elif request_type == "Delete":
        logger.info("Delete request — seeded tenant resources are retained")

    return {"PhysicalResourceId": physical_resource_id}
