"""The managed intake connector: the connector that watches the platform's uploads bucket.

The uploads bucket is deployed by the platform, and a bucket alone ingests nothing: it
is the connector Worker that registers each object and emits ``ObjectIngested``, which
the shipped pipeline templates trigger on. So the connectors domain seeds one connector
per deployment on that bucket, through the same repository path as ``POST /connectors``:
the record, its storage registration and ``ConnectorCreated`` in one transaction.

The seed is deterministic and owned:

* the connector id is a UUIDv5 of the tenant and bucket (``managed_connector_id``), so
  every deploy names the same connector, and the uploads domain names it too for its
  intake alias without reading this domain's table;
* the record carries ``seededBy``; a redeploy refreshes the seed-owned descriptive fields
  (recorded as ``ConnectorUpdated`` when they change) but never a record an operator took
  over, and never the state or the provisioned identifiers.

It is created ``inactive`` and the connectivity gate enables it once provisioning has
built its Worker (``ConnectorEnabled``).
"""

from __future__ import annotations

import uuid
from typing import Any

from domain import lifecycle_events
from infra import connector_outbox

from handler import logger, recording, repository

#: Marks a record as owned by the seed.
SEEDED_BY = "cdk-seed"

#: Must match ``infra/custom_resources/seed_managed_connector`` and the uploads alias seed.
_ID_NAMESPACE = uuid.UUID("6ba7b810-9dad-11d1-80b4-00c04fd430c8")

#: Keys under this prefix are agent scratch files (``uploads_bucket.SCRATCH_PREFIX``) that
#: expire after a day and never become assets, so the connector must not register them.
SCRATCH_EXCLUDE = "scratch/"

#: Fields the seed owns and may refresh on a redeploy (snake_case record fields).
#: Never ``status``, ``status_message`` or a provisioned identifier.
SEED_OWNED_FIELDS: dict[str, Any] = {
    "name": "Media Lake intake",
    "description": "Managed intake bucket — direct uploads and media saved from generation.",
    # Media Lake deployed this bucket: that is what makes the connector undeletable and
    # what tells provisioning there is no role to assume and no CORS to write.
    "ownership": "managed",
}


def intake_settings(bucket_name: str, bucket_region: str) -> dict[str, Any]:
    """The settings the seed owns, under the S3 type's declared names (verbatim).

    Provisioning validates them against the version it deploys and fills every default,
    so only what differs from the defaults is set. No prefix: the bucket has two
    ownership roots, ``shared/`` and ``user/``, and a connector scoped to one would
    ignore the other. ``scratch/`` is excluded: it shares the bucket but is ephemeral and
    never an asset. The intake presigns browser PUTs here, so uploads are read-write.
    """
    return {
        "bucketName": bucket_name,
        "bucketRegion": bucket_region,
        "uploadPermission": "read_write",
        "prefixFilter": {"include": [], "exclude": [SCRATCH_EXCLUDE]},
    }


def managed_connector_id(tenant_id: str, bucket_name: str) -> str:
    """The managed intake connector's id for a tenant and bucket."""
    return str(uuid.uuid5(_ID_NAMESPACE, f"medialake:connector:{tenant_id}:{bucket_name}"))


def seed_managed_connector(
    *, tenant_id: str, bucket_name: str, bucket_region: str, revision: str
) -> dict[str, Any] | None:
    """Create or refresh the managed intake connector; ``None`` if an operator owns it."""
    connector_id = managed_connector_id(tenant_id, bucket_name)
    existing = repository.get_connector(connector_id, tenant_id)
    if existing is None:
        record_events, entries = recording(lifecycle_events.CREATED, SEEDED_BY)
        item = repository.create_connector(
            tenant_id,
            {
                **SEED_OWNED_FIELDS,
                "connector_type": "s3",
                "config": intake_settings(bucket_name, bucket_region),
                "status": "inactive",
                "status_message": "Awaiting asynchronous provisioning",
            },
            SEEDED_BY,
            connector_id=connector_id,
            extra_fields={"seededBy": SEEDED_BY, "seedRevision": revision},
            record_events=record_events,
        )
        connector_outbox.publish(entries)
        logger.info("Seeded the managed intake connector", extra={"connector_id": connector_id})
        return item

    if existing.get("seededBy") != SEEDED_BY:
        logger.info(
            "Left the managed intake connector alone: an operator owns it",
            extra={"connector_id": connector_id},
        )
        return None

    changed = {k: v for k, v in SEED_OWNED_FIELDS.items() if existing.get(k) != v}
    # The seed's settings are set over the stored ones, never by replacing them: a
    # default provisioning recorded survives. The write is conditioned on config_rev,
    # so an operator change made after the read is never overwritten.
    config = existing.get("config") if isinstance(existing.get("config"), dict) else {}
    seeded = {**config, **intake_settings(bucket_name, bucket_region)}
    if seeded != config:
        changed["config"] = seeded
    if not changed:
        repository.update_connector(tenant_id, connector_id, {"seedRevision": revision}, SEEDED_BY)
        return existing
    record_events, entries = recording(
        lifecycle_events.UPDATED,
        SEEDED_BY,
        extra={"updated_fields": sorted(changed), "updatedFields": sorted(changed)},
    )
    after = repository.apply_change(
        tenant_id,
        connector_id,
        {**changed, "seedRevision": revision},
        SEEDED_BY,
        current=existing,
        record_events=record_events,
    )
    connector_outbox.publish(entries)
    logger.info("Refreshed the managed intake connector", extra={"connector_id": connector_id})
    return after
