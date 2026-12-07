---
type: Domain Topic
title: Connector storage tiering
description: How a connector opts into Media Lake-managed lifecycle rules, and how the Worker tags, copies, restores and retrieves objects on the Assets service's command.
status: draft
owners:
- media-platform
sources:
- id: tiering-domain
  title: backend/src/connectors/domain/tiering.py
  resource: ../../../backend/src/connectors/domain/tiering.py
- id: tier-object
  title: backend/src/connectors/api/routes/tier_object.py
  resource: ../../../backend/src/connectors/api/routes/tier_object.py
- id: restore-object
  title: backend/src/connectors/api/routes/restore_object.py
  resource: ../../../backend/src/connectors/api/routes/restore_object.py
- id: manage-connectors
  title: backend/src/connectors/api/routes/manage_connectors.py
  resource: ../../../backend/src/connectors/api/routes/manage_connectors.py
- id: provisioner
  title: backend/src/connectors/api/provisioner.py
  resource: ../../../backend/src/connectors/api/provisioner.py
- id: role-boundary
  title: backend/src/connectors/api/connector_role_boundary.json
  resource: ../../../backend/src/connectors/api/connector_role_boundary.json
- id: s3-handler
  title: extensions/connectors/s3/1.0.0/src/handler.py
  resource: ../../../extensions/connectors/s3/1.0.0/src/handler.py
- id: explorer-domain
  title: backend/src/connectors/domain/explorer.py
  resource: ../../../backend/src/connectors/domain/explorer.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
---

# Connector storage tiering

## Overview

The Assets service decides when an object should move to another storage class or be retrieved
from an archive, and records the request; see [Assets storage tiering](../assets/storage.md).
It holds no write permission on connector buckets. Every change to bytes is a command to the
owning connector's Worker, which acts on its own role. This page describes the connector's
tiering settings, the lifecycle rules Media Lake writes into a bucket, and the commands the
Worker carries out.

## Rules and behaviour

### Tiering settings

A connector record carries `tiering: {enabled, classes: {online, nearline, offline}}`. The
default mapping is `STANDARD` for `online`, `GLACIER_IR` for `nearline` and `DEEP_ARCHIVE` for
`offline`. A class must be one of `STANDARD`, `INTELLIGENT_TIERING`, `STANDARD_IA`, `ONEZONE_IA`,
`GLACIER_IR`, `GLACIER` and `DEEP_ARCHIVE`, and a tier name must be one of the three tiers;
anything else answers `400`. `PATCH /connectors/{connectorId}` carries the block in `tiering`,
and the detail returns it with `available` and `unavailableReason`.

Tiering is not available for a connector that is not an S3 connector, for a connector on a
managed bucket, whose lifecycle the deployment defines, or for a `read_only` connector, whose
Worker may not tag objects. Enabling it on such a connector answers `422 TIERING_UNAVAILABLE`.

The lifecycle event of a connector carries the block, so the Assets service's storage-root
projection holds the mapping and the opt-in. See [lifecycle](lifecycle.md).

### Lifecycle rules

Enabling tiering writes one lifecycle rule for each colder class (`INTELLIGENT_TIERING`,
`STANDARD_IA`, `ONEZONE_IA`, `GLACIER_IR`, `GLACIER` and `DEEP_ARCHIVE`) into the connector's
bucket:

- The rule id is `{prefix}-{env}-tier-{CLASS}`.
- The filter selects objects tagged `medialake-tier={CLASS}`, under the connector's prefix when
  it has one.
- The rule transitions the object to that class at day 0, which S3 applies at its next
  lifecycle evaluation.

The service merges its rules with the bucket's existing configuration. A rule that is not
ours is kept as read, ours are replaced by id, and the order is the customer's rules first.
Disabling tiering, and deleting the connector, remove only the rules whose ids carry that
prefix. The bucket's lifecycle configuration is deleted only when ours were the only rules,
because an empty configuration is not valid. Each rule is registered as an `s3_lifecycle_rule`
runtime resource with the bucket name, so the Deprovision sweeper removes it by id when a
deployment is deleted.

The write happens before the record changes. When S3 refuses it, the route answers
`422 TIERING_UNAVAILABLE`, names the missing grant (`s3:GetLifecycleConfiguration` and
`s3:PutLifecycleConfiguration` on the bucket), and leaves the stored setting unchanged. The
API role holds both actions. A satellite is written through its provisioning role.

### Tier commands

`POST /connectors/{connectorId}/tier-object` queues one command on the connector's ingestion
queue and answers `202` with `connectorId`, `command`, `key`, `requestId` and status `queued`.
The caller is the Assets service's identity, with the permission `connectors:tier_object`.

| Field | Rule |
|---|---|
| `command` | `restore_archived`, `set_tier` or `copy_class`. |
| `key` | Required, at most 1,024 characters, inside the connector's prefix. |
| `objectVersionId` | Optional, at most 1,024 characters. |
| `storageClass` | Required for `set_tier` and `copy_class`, at most 32 characters. |
| `retrievalTier` | Optional, at most 16 characters. |
| `days` | Optional, 1 to 365. |
| `assetId`, `representationId` | Required. |
| `requestId` | Required, at most 128 characters. |

The route refuses a writing command (`set_tier`, `copy_class`) on a `read_only` connector with
`422 CONNECTOR_READ_ONLY`, `set_tier` on a connector that has not enabled tiering with
`422 TIERING_NOT_ENABLED`, a connector with no queue with `409 CONNECTOR_NOT_PROVISIONED`, and
a key outside the prefix with `422 LOCATION_OUTSIDE_ROOT`. `restore_archived` writes no bytes, so
it is allowed on a `read_only` connector.

The Worker carries out the command:

- **`restore_archived`** calls `RestoreObject` with the retrieval tier (default `Standard`) and
  `days`, when given, on the named version. `RestoreAlreadyInProgress` counts as success.
  `InvalidObjectState` means the object is already readable, so the Worker records the
  location as `available`. `GlacierExpeditedRetrievalNotAvailable` on an `Expedited` request
  retries as `Standard` and publishes `StorageTierRetrievalDowngraded`. Success records the
  location status `restore_initiated`.
- **`set_tier`** reads the object's tags, adds `medialake-tier={class}`, writes the whole tag set
  back, and records the class and `tierTag` on the location. The lifecycle rule then moves the
  object, and the resulting event completes the request.
- **`copy_class`** reads the object's head. An offline object that is not yet restored gets a
  one-day `Standard` restore (without `Days` for Intelligent-Tiering) and the command ends, or
  ends at once when a restore is already ongoing. Otherwise the Worker copies the object onto
  itself in the target class with `MetadataDirective=COPY` and its tags minus `medialake-tier`.
  An object over 5 GB is copied in 1 GiB ranges with `UploadPartCopy`, and a failed multipart
  copy is aborted. The copy is a new object version with the same bytes; its `Object Created`
  event registers as a repeat and reconciles the class.

An object is offline when its class is `GLACIER` or `DEEP_ARCHIVE`, or when it is in
`INTELLIGENT_TIERING` with an archive access tier. A failure of any command publishes
`StorageTierRequestFailed` with the `kind` (`retrieve` or `tier`), the error code and the
message, and the command is not retried.

### Keeping the catalog current

The Worker reports storage changes to the Assets service as location updates:

- A storage-class transition event records the object's current class.
- An Intelligent-Tiering access-tier event records the class and the access tier, read from the
  object's head or from the event's destination tier.
- `Object Restore Completed` records `restore_completed` with the restore expiry read from the
  head's `Restore` header.

The Explorer's archive classes are `GLACIER` and `DEEP_ARCHIVE`. `GLACIER_IR` is not archived,
because a plain read answers in milliseconds and S3 refuses a restore of it.

### Restore by copy

`POST /connectors/{connectorId}/restore-object` queues a `restore_version` command that copies an
older object version back as the newest. The Assets service sends it when a person restores a
representation version. The route needs `connectors:restore_object` and a body with `key`,
`objectVersionId`, `assetId`, `representationId` and `versionId`. It refuses a `read_only`
connector with `422 CONNECTOR_READ_ONLY`, a connector with no queue with
`409 CONNECTOR_NOT_PROVISIONED`, and a key outside the prefix with `422 LOCATION_OUTSIDE_ROOT`,
and answers `202` with status `queued`.

The Worker calls `CopyObject` from that version with metadata and tags copied. The copy writes a
new object version and deletes nothing, and its storage event registers it as the next catalog
version. A refusal publishes `AssetVersionRestoreFailed` with the S3 error code.

### Grants

| Role | Grant |
|---|---|
| Worker, every connector | `s3:RestoreObject` on its prefix. |
| Worker, `read_write` connector | `s3:PutObject`, `s3:PutObjectTagging`, `s3:PutObjectVersionTagging`, multipart abort and part listing, on its prefix. |
| Worker | `s3:GetObjectTagging` and the version read actions, on the bucket's objects. |
| Connectors API | `s3:GetLifecycleConfiguration` and `s3:PutLifecycleConfiguration` on buckets. |

The role boundary includes each Worker action. See [provisioning](provisioning.md#role-boundary).

## Interfaces

- Routes: `PATCH /connectors/{connectorId}`, `POST /connectors/{connectorId}/tier-object` and
  `POST /connectors/{connectorId}/restore-object`, in [API](api.md).
- Events: `StorageTierRequestFailed`, `StorageTierRetrievalDowngraded`,
  `AssetStorageClassChanged`, `AssetRestoreInitiated`, `AssetRestoreCompleted`,
  `AssetRestoreExpired` and `AssetVersionRestoreFailed`, in [events](events.md).
- Contracts: `openwiki/contracts/storage-tier-request-failed.md` and
  `openwiki/contracts/asset-storage-class-changed.md`.

## Errors

| Code | Status | Condition |
|---|---|---|
| `TIERING_UNAVAILABLE` | 422 | The connector cannot opt in, or S3 refused the lifecycle write. |
| `TIERING_NOT_ENABLED` | 422 | `set_tier` on a connector that has not opted in. |
| `CONNECTOR_READ_ONLY` | 422 | A command that writes, on a `read_only` connector. |
| `CONNECTOR_NOT_PROVISIONED` | 409 | The connector has no ingestion queue. |
| `LOCATION_OUTSIDE_ROOT` | 422 | The key is outside the connector's prefix. |

An unknown command, a missing `storageClass`, or a field outside its length answers `400`.

## Limits

| Limit | Value |
|---|---|
| Key, object version id | 1,024 characters |
| `days` | 1 to 365 |
| `requestId` | 128 characters |
| Single-call copy | 5 GB |
| Multipart copy part | 1 GiB |

## Related

- [Overview](overview.md)
- [Ingest](ingest.md)
- [Provisioning](provisioning.md)
- [Assets storage tiering](../assets/storage.md)
