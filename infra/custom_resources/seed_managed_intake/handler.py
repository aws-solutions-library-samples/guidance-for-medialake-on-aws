"""CloudFormation Custom Resource handler: the uploads domain's managed intake alias.

The Uploads intake bucket ingests through a **managed connector** the connectors domain
seeds (``ConnectorServiceStack``, ``backend/src/connectors/api/managed_intake.py``). It
is the connector Worker that emits ``ObjectIngested``, which the shipped pipeline
templates trigger on.

This resource seeds what the uploads domain owns: a **protected upload alias** pointing
at that connector. An alias resolves server-side to a connector and prefix, so an end
user granted the alias can upload without holding any ``connectors:*`` and without
ever seeing the connector.

It never reads or writes the connectors table and never invokes connector code: the
connector's id is deterministic (a UUIDv5 of tenant and bucket), computed here exactly
as the connectors domain computes it (a test pins the two).

The alias is written **seed-owned and conditionally**, so a deploy refreshes it but an
operator who takes it over through the API keeps it, and it is retained on stack delete.

"""

import logging
import uuid
from datetime import UTC, datetime

import boto3

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

dynamodb = boto3.resource("dynamodb")

#: Marks a row as owned by this seeder.
#:
#: Load-bearing. Rows are refreshed on every deploy so a fix to their shape lands,
#: but the refresh is conditional on this marker so a record an operator edited
#: through the API is never reverted — reverting it every deploy would make an
#: operator change look like it never applied.
SEEDED_BY = "cdk-seed"

#: The seeded intake alias carries no upload access row, so it is OPEN: anyone
#: whose role, teams or grants hold ``uploads:create`` (editors and admins by
#: default) may upload. An operator can restrict or close it through
#: ``PUT /uploads/targets/alias/{id}/access``; the seeder never writes or
#: rewrites that row, so the operator's choice survives every redeploy.

#: Namespace for deriving stable ids from the intake bucket name.
#:
#: The ids MUST be deterministic. ``repository.create_connector`` and
#: ``aliases.create_alias`` both mint ``uuid4``, which is right for an operator
#: action and wrong here: a random id would make every deploy seed a second
#: connector and a second alias, each provisioning its own Worker, queue and rule
#: on the same bucket, and every object would then be registered more than once.
#:
#: UUIDv5 rather than a readable slug because per-connector resources are named
#: from ``connector_id[:8]``. A slug would put a human-readable stub with a
#: trailing hyphen into Lambda, queue and alarm names, and would make the managed
#: connector look special-cased everywhere those names surface.
_ID_NAMESPACE = uuid.UUID("6ba7b810-9dad-11d1-80b4-00c04fd430c8")


def _stable_id(kind: str, bucket_name: str, tenant_id: str) -> str:
    """Derive a stable uuid for a seeded record from what identifies it."""
    return str(uuid.uuid5(_ID_NAMESPACE, f"medialake:{kind}:{tenant_id}:{bucket_name}"))


def _put_seed_owned(table, item: dict, description: str) -> bool:
    """Write a seed-owned row, refreshing it but never overwriting operator edits.

    Returns True when the row was written, False when it exists and is no longer
    seed-owned.
    """
    try:
        table.put_item(
            Item=item,
            ConditionExpression="attribute_not_exists(PK) OR seededBy = :seeded_by",
            ExpressionAttributeValues={":seeded_by": SEEDED_BY},
        )
        logger.info("Seeded %s", description)
        return True
    except table.meta.client.exceptions.ConditionalCheckFailedException:
        logger.info("Left %s alone: it is no longer seed-owned", description)
        return False


def _seed_protected_alias(
    table,
    *,
    tenant_id: str,
    alias_id: str,
    connector_id: str,
    destination_prefix: str,
    revision: str,
) -> bool:
    """Write the protected upload alias against the connector.

    ``system: True`` is what ``delete_alias`` refuses on. It stays listable and
    usable deliberately — a system destination nobody can see is a destination
    nobody can debug — so protection is a delete guard rather than concealment.
    """
    item = {
        "PK": f"TENANT#{tenant_id}",
        "SK": f"UPLOAD_ALIAS#{alias_id}",
        "tenantId": tenant_id,
        "aliasId": alias_id,
        "connectorId": connector_id,
        "destinationPrefix": destination_prefix,
        "displayName": "Media Lake intake",
        # Empty means "the context's own allow-list applies". Narrowing it here
        # would silently cap what the platform's own intake destination accepts.
        "allowedTypes": [],
        "createdAt": datetime.now(UTC).isoformat(),
        "createdBy": SEEDED_BY,
        "seededBy": SEEDED_BY,
        "seedRevision": revision,
        "system": True,
    }
    return _put_seed_owned(table, item, f"protected intake alias {alias_id}")


def handler(event, context):  # noqa: ARG001
    """Lambda entry point — called by the CDK Provider framework."""
    request_type = event.get("RequestType", "")
    props = event.get("ResourceProperties", {})
    aliases_table_name = props.get("UploadAliasesTableName", "")
    bucket_name = props.get("UploadsBucketName", "")
    tenant_id = props.get("DefaultTenantId", "default")
    revision = str(props.get("SeedRevision", "1"))

    connector_id = _stable_id("connector", bucket_name, tenant_id)
    alias_id = _stable_id("alias", bucket_name, tenant_id)
    # Stable and independent of the ids, so an Update is never a replacement.
    physical_resource_id = f"seed-managed-intake-{tenant_id}"

    logger.info(
        "Handling %s for tenant %s on bucket %s (seed revision %s)",
        request_type,
        tenant_id,
        bucket_name,
        revision,
    )

    if request_type == "Delete":
        # Retained: deleting the alias would strip the destination whatever was
        # granted it still points at.
        logger.info("Delete request — the seeded intake alias is retained")
        return {"PhysicalResourceId": physical_resource_id}

    if not bucket_name:
        # Without the bucket the connector id cannot be derived.
        raise ValueError("UploadsBucketName is required to seed the managed intake alias")

    if aliases_table_name:
        aliases_table = dynamodb.Table(aliases_table_name)
        _seed_protected_alias(
            aliases_table,
            tenant_id=tenant_id,
            alias_id=alias_id,
            connector_id=connector_id,
            # Tenant-shared uploads, under a sub-prefix distinct from the
            # ``generated/`` one the save route writes, so an object's key still
            # says whether a person uploaded it or a model produced it.
            destination_prefix=f"shared/{tenant_id}/uploads/",
            revision=revision,
        )

    return {
        "PhysicalResourceId": physical_resource_id,
        "Data": {"ConnectorId": connector_id, "AliasId": alias_id},
    }
