---
type: Domain Topic
title: Connector ingest
description: How the S3 connector Worker turns a storage event into an asset registration, how it handles refusals and failures, and how first-part intake registers an upload before it completes.
status: draft
owners:
- media-platform
sources:
- id: s3-handler
  title: extensions/connectors/s3/1.0.0/src/handler.py
  resource: ../../../extensions/connectors/s3/1.0.0/src/handler.py
- id: s3-handler-1-1
  title: extensions/connectors/s3/1.1.0/src/handler.py
  resource: ../../../extensions/connectors/s3/1.1.0/src/handler.py
- id: s3-event-routing
  title: extensions/connectors/s3/1.1.0/src/event_routing.py
  resource: ../../../extensions/connectors/s3/1.1.0/src/event_routing.py
- id: s3-worker-runtime
  title: extensions/connectors/s3/1.1.0/src/worker_runtime.py
  resource: ../../../extensions/connectors/s3/1.1.0/src/worker_runtime.py
- id: s3-object-ingest
  title: extensions/connectors/s3/1.1.0/src/object_ingest.py
  resource: ../../../extensions/connectors/s3/1.1.0/src/object_ingest.py
- id: s3-characterisation
  title: extensions/connectors/s3/1.1.0/tests/test_characterisation.py
  resource: ../../../extensions/connectors/s3/1.1.0/tests/test_characterisation.py
- id: s3-classifier
  title: extensions/connectors/s3/1.0.0/src/classifier.py
  resource: ../../../extensions/connectors/s3/1.0.0/src/classifier.py
- id: s3-prefix-filter
  title: extensions/connectors/s3/1.0.0/src/prefix_filter.py
  resource: ../../../extensions/connectors/s3/1.0.0/src/prefix_filter.py
- id: s3-failure-store
  title: extensions/connectors/s3/1.0.0/src/failure_store.py
  resource: ../../../extensions/connectors/s3/1.0.0/src/failure_store.py
- id: s3-breaker
  title: extensions/connectors/s3/1.0.0/src/breaker.py
  resource: ../../../extensions/connectors/s3/1.0.0/src/breaker.py
- id: s3-requirements
  title: extensions/connectors/s3/1.0.0/src/requirements.txt
  resource: ../../../extensions/connectors/s3/1.0.0/src/requirements.txt
- id: checksum-worker
  title: backend/src/connectors/workers/checksum_compute/handler.py
  resource: ../../../backend/src/connectors/workers/checksum_compute/handler.py
- id: prefix-scope
  title: backend/src/connectors/domain/prefix_scope.py
  resource: ../../../backend/src/connectors/domain/prefix_scope.py
- id: human-review-domain
  title: backend/src/connectors/domain/human_review.py
  resource: ../../../backend/src/connectors/domain/human_review.py
- id: breaker-state
  title: backend/src/connectors/domain/breaker_state.py
  resource: ../../../backend/src/connectors/domain/breaker_state.py
---

# Connector ingest

## Overview

The Worker is the code a connector runs. Its package is `extensions/connectors/s3/{version}`; each
connector runs the version recorded in its `deployed_version`. The Worker reads S3 events from
the connector's ingestion queue, applies the connector's prefix filter, classifies each object,
reads its checksum and registers it with the Assets service. When the registration brings new
content into the catalog, the Worker publishes `ObjectIngested`, which starts pipelines. The
Assets service owns every decision about what a registration means; see
[Assets ingest](../assets/ingest.md).

## Rules and behaviour

### Worker versions and module layout

The S3 Worker ships two versions, `1.0.0` and `1.1.0`. They declare the same settings,
capabilities, resource names and environment variables, and they behave the same: `1.1.0` only
splits the single 3,257-line `handler.py` of `1.0.0` into one module per job behind one dispatch
table. A connector on `1.0.0` upgrades to `1.1.0` through the ordinary upgrade route, in place,
and can roll back; see [Worker versions](versions.md). The `1.0.0` package is not changed.

In `1.1.0`, `handler.py` holds the Lambda entry point (`handler.handler`) and the SQS record
loop. `event_routing.EVENT_HANDLERS` maps each S3 event name prefix to the module and function
that handle it, tried in table order: the delete-marker prefix comes before the permanent-delete
prefix because the second is a prefix of the first.

| Module | Job or shared piece |
|---|---|
| `object_ingest` | `Object Created`: key filter, classification, checksum, registration and `ObjectIngested`. |
| `multipart_intake` | First-part intake and aborted uploads. |
| `delete_events` | Permanent removals, removed versions and delete markers. |
| `restore_events` | Restore initiated, completed and expired. |
| `storage_class_events` | Lifecycle transitions and Intelligent-Tiering moves. |
| `tag_events` | Tags put and deleted. |
| `annotation_events` | Annotations and ACL changes. |
| `restore_version_command` | The `restore_version` platform command. |
| `tier_commands` | The three storage-tiering commands. |
| `event_routing` | The dispatch table, the EventBridge detail-type map and the routing of one record. |
| `worker_runtime` | Settings from the environment, the S3, EventBridge and SQS clients, and the per-record context. |
| `asset_client` | Asset Service requests, idempotency keys and the deferral of `ROOT_NOT_ACCEPTING`. |
| `event_publisher` | Publishing connector events to the classic or EventsV2 bus. |
| `checksum_gate` | The native checksum and the hold-for-compute path. |
| `s3_access` | Reads of the watched bucket: head, tags, version link, visibility, storage class. |
| `s3_event_models` | The S3 event record. |

`classifier`, `prefix_filter`, `failure_store`, `breaker`, `four_axis`, `caller_proof` and
`identity_proof` are the `1.0.0` files, byte for byte. The Worker keeps its own copies of
`caller_proof` and `identity_proof` rather than importing the shared-utilities layer: a
connector attaches the layer version it was created with, and an older layer may not hold them.

Code that changes a setting, a client or a function that tests replace reads it through its
module (`worker_runtime.ASSET_SERVICE_URL`, `asset_client._asset_service_request`), so one
replacement is seen by every caller.

The proof that `1.1.0` behaves as `1.0.0` is `extensions/connectors/s3/1.1.0/tests/test_characterisation.py`. It runs 110
recorded scenarios through both Workers, one process each, with every AWS and Asset Service call
stubbed, and requires the same results, errors, calls in order, logs and metrics. One log field
differs by design: the file, line and module of a traceback.

### Message handling

- The event source mapping delivers batches of 10 with partial batch failures reported. A record
  that raises is retried; a record that returns is acknowledged.
- The body must be an EventBridge envelope whose `source` is `aws.s3` and whose `detail` carries
  `bucket` and `object`. Any other source returns `skipped`. A body that is not JSON raises.
- A body with `_command` is a platform command, not a storage event. `restore_version` and the
  three tiering commands are handled before any event routing. See
  [storage tiering](tiering.md).
- The ingest origin is `sync` when the body carries `_origin: sync` (set by the sync relay) or
  the queue's name contains `sync`, and `realtime` otherwise. A sync failure is filed under its
  own origin, and realtime health excludes sync.
- The Worker refuses to start a batch when `ASSET_SERVICE_URL` is unset, and the messages stay
  on the queue.

### Events and their handlers

| S3 detail type | Handler | Effect |
|---|---|---|
| `Object Created` | `handle_object_created` | Registers the object. |
| `Object Deleted`, a permanent removal of a registered version | `_handle_version_removed` | Tells the Assets service the version was removed and publishes `AssetVersionRemoved` with the current version. |
| `Object Deleted`, permanent, object still visible | `handle_object_deleted` | Marks the location available and publishes `AssetFileRestored`. |
| `Object Deleted`, permanent, object gone | `handle_object_deleted` | Marks the location deleted and publishes `AssetDeleted`. |
| `Object Deleted`, delete marker created | `handle_delete_marker` | Sets the location status `delete_marker` and publishes `AssetFileDeleteMarkerCreated`. |
| `Object Restore Initiated` | `handle_restore_initiated` | Sets `restore_initiated` and publishes `AssetRestoreInitiated`. |
| `Object Restore Completed` | `handle_restore_completed` | Sets `restore_completed` with the restore expiry and publishes `AssetRestoreCompleted`. |
| `Object Restore Expired` | `handle_restore_expired` | Sets `restore_expired` and publishes `AssetRestoreExpired`. |
| `Object Storage Class Changed` | `handle_lifecycle_transition` | Records the current class and publishes `AssetStorageClassChanged`. |
| `Object Access Tier Changed` | `handle_intelligent_tiering` | Records the class and access tier and publishes `AssetStorageClassChanged`. |
| `Object Tags Added`, `Object Tags Deleted` | `handle_tags_put`, `handle_tags_delete` | Publishes `AssetTagsSynced`. |
| `Object Annotation Created` | `handle_annotation_put` | Re-registers the version when the annotation is `medialake.version-of`, which links it as the next version of the named asset. Other annotations are ignored. |
| `Object Annotation Removed` | `handle_annotation_removed` | Records only. A removed link annotation does not unlink the version. |
| `Object ACL Updated` | `handle_acl_updated` | Counts the event. |
| `Object Multipart Upload Part Created`, `Object Multipart Upload Aborted` | `handle_part_uploaded`, `handle_upload_aborted` | First-part intake. See below. |

A permanent removal is told apart from a delete marker by `deletion-type`. A removal of a
delete marker makes the object visible again, so the Worker reconciles against the object's
current state with `HeadObject` instead of trusting event order. When the state cannot be read,
the record fails and is retried. A detail type the Worker does not know returns `ignored`.

### Registering an object

For `Object Created`, the Worker does the following, reading every object attribute pinned to the
event's S3 version:

1. **Key filter.** The `prefixFilter` setting of `CONNECTOR_CONFIG` holds two lists, `include` and
   `exclude`. An object is ingested when its key matches an `include` pattern, or `include` is
   empty, and matches no `exclude` pattern. A match on `exclude` always skips the object. A
   pattern without `*`, `?` or `[` is a key prefix; a pattern with them is a case-sensitive glob.
   Blank patterns are ignored. A skipped object returns `skipped` and counts `ObjectsSkipped`.
2. **Head.** One `HeadObject` supplies the size, the modification time and the storage class.
   The event's size wins when it is not zero or missing.
3. **Classification.** The result is a media type, a format and a grouping. An object of at most
   10 MB is read whole. A larger object is read as a 512 KB head and, when it is at least 1 MB,
   a 512 KB tail. When ffprobe finds no essence in a large object's head and tail, the probe
   retries with 1 MB and 5 MB windows.
   Magic bytes decide the type, and the extension is the fallback. A caption extension
   classifies as `caption`. Sidecar detection is off unless `SIDECAR_DETECTION` is `true`.
   Package roots and glTF companions are recognised from key patterns. The grouping is advisory:
   the Worker never merges objects.
4. **Checksum.** `GetObjectAttributes` returns the native `ChecksumCRC64NVME`. Any other native
   checksum is sent as `nativeChecksums`, so the Assets service can recognise a re-upload of
   the same bytes without reading them.
5. **Tags and links.** The object's tags are sent as `objectTags`. The `medialake.version-of`
   annotation is read when the Region supports annotations; a failure registers the object
   without a link.
6. **Registration.** A signed `POST` `/assets` carries `source: connector`, the location
   (`rootId` equal to the connector id, `key`, `objectVersionId` and `storageClass`), the
   classification, `connectorId`, size, `eTag`, `sequencer`, `objectModifiedAt`, the checksum,
   `nativeChecksums`, `objectTags`, `versionOf`, the configured `dedupStrategy` setting, the effective
   `versionRetention`, and the sync's `history`. `Idempotency-Key` is a hash of the method,
   path, canonical URI, `eTag`, version id and, for part-time registrations, the upload id and
   status, so a redelivery returns the cached answer.
7. **Announcement.** The Assets service answers with a `decision`. The Worker publishes
   `ObjectIngested` only for decisions that bring new processable content into the catalog:
   `new_asset`, `independent`, `duplicate_linked`, `new_version`, `version_of`,
   `link_as_version` and `upload_finalized`. A `no_op`, a duplicate held for review, a prevented
   or merged duplicate and a reconciliation publish nothing and count `IngestEventSuppressed`.
   The event carries the asset id, the location, size, media type, format, MIME type,
   `ingest_phase`, `decision`, `object_version_id` and the trigger envelope. When the
   registration returns a representation and version, the event carries them and the envelope
   pins them.
8. **Grouping candidate.** An object whose grouping is not `standalone` also publishes
   `GroupingCandidateDetected`. No consumer acts on it.

The Worker calls the Assets API as the `connector-worker` identity, signed with SigV4 and with
a presigned `sts:GetCallerIdentity` URL inside the signature. Its client timeout is 30 seconds,
longer than API Gateway's limit, so the Worker sees the service's real answer.

### Checksums without a native digest

An object with no native `ChecksumCRC64NVME` registers hashless, and the Assets service decides
what to do. When the decision is `hash_pending`, the service holds the version and writes
nothing. The Worker then sends a request to the checksum compute queue that carries the original
message, and the checksum worker returns that message to the connector queue with the digest
(`_checksum`). The Worker registers it on the second pass. In every other case the Worker
registers immediately and sends a best-effort compute request, and the checksum worker attaches
the digest later. Imported older versions get one compute request each. A message that has
already come back once, or a connector with no compute queue, registers with
`checksumUnavailable` instead of being held. A failure to queue a held version raises, because
the service wrote nothing for it.

The checksum worker streams the object in 8 MiB chunks and computes CRC64NVME with the AWS
CRT. With 90 seconds of its time left, it saves the offset and the running value to its own
queue and continues in a new invocation with a ranged read, so no object is too large to hash.
A plain request looks the asset up by location, reads its media type, and registers through
`POST` `/assets` with the digest; a location that is not registered yet redelivers the request.
A replay request first hashes the replaced version when that version has no hash, then returns
the original event to the connector's queue. An object that has been deleted ends the request.
When a replay cannot be hashed because access is denied or the request is on its fourth receive,
the worker returns the event with `_checksum: {unavailable: true}`, so the version registers
instead of being lost.

The checksum worker reads any bucket's objects and versions, and its role holds `kms:Decrypt`
through S3 in the deployment's Region, so objects encrypted with a key of this account hash. A
key in another account needs its own key policy.

### Refusals and failures

| Asset service answer | Worker behaviour |
|---|---|
| Timeout, connection error or 5xx | The record fails and is redelivered. After 3 receives it lands in the dead-letter queue. |
| Breaker open | The record fails fast with no call. |
| `409 ROOT_NOT_ACCEPTING` | Deferred without a failure; see below. |
| `410 ROOT_DELETED` | The object is dropped and `RootDeletedDropped` counts. |
| `429`, or a 4xx whose code is not terminal | The record fails and is redelivered. |
| A terminal 4xx | The Worker writes a Human Review item and acknowledges the record. |

**Terminal codes** are `ACCESS_DENIED`, `BUCKET_ACCESS_DENIED`, `INVALID_CONFIGURATION`,
`CONFIGURATION_ERROR`, `VALIDATION_ERROR`, `PREFIX_FILTER_REJECTED`, `LOCATION_OUTSIDE_ROOT`,
`UNRESOLVABLE_CLASSIFICATION` and `CLASSIFICATION_FAILED`. The Human Review item is keyed by
tenant, connector, failure class and a hash of the URI, so the same failure always updates the
same item. It records the error code, a severity, the origin, the original location and a
`ttl` 90 days ahead. When the write fails, the record fails, and the message follows the
dead-letter path.

**Deferral of `ROOT_NOT_ACCEPTING`.** The connector is paused or its root is not projected yet.
Before the last receive, the Worker extends the message's visibility by a backoff of 30 seconds
doubling per receive, with up to 25 percent jitter, capped at 15 minutes, and fails the record.
At the last receive before the queue's redrive limit, read from the queue's redrive policy
(default 3), it sends an identical copy with a delay and the first-receipt time, and acknowledges
the original, so the dead-letter queue receives only real failures. A copy older than the
queue's 14-day retention is dropped and counts `RootNotAcceptingExpired`. The metrics are
`RootNotAcceptingDeferred` and `RootNotAcceptingRequeued`. When the Worker cannot change
visibility or send, the record falls back to an ordinary redelivery.

**Circuit breaker.** After 5 consecutive failures the Worker's breaker opens, and calls fail
fast. After 30 seconds it half-opens, and 3 successes close it. Each Worker instance keeps a
local copy and writes a snapshot to the Human Review table (`BREAKER#ASSET_SERVICE` under the
connector's partition) on every state change. The API reads the snapshot to show the state
and to gate replay.

### Events the Worker publishes

Every event uses source `media-lake.connectors`, snake_case detail keys, `connector_id`,
`tenant_id` and `version`. The trigger envelope keeps its own camelCase keys. On an EventsV2 bus
each event is grouped per connector, and a redelivery of the same S3 event carries the same
deduplication id, so pipelines start once. Entries refused with `Throttling` or `InternalFailure`
are retried, only the refused ones, up to six attempts with jittered backoff. A publish failure
is logged and does not fail the record. See [events](events.md).

### First-part intake

A connector created with `partIngest` registers an object from the first part of its multipart
upload, before the upload completes.

- **Events.** The route also matches S3's part-created and aborted events. The Worker reads the
  upload id, part number, part size and part ETag from `detail.multipart-upload-event-data`.
- **Part 1.** The Worker applies the prefix filter, then reads part 1 with `GetPart`, at most
  10 MB, with no `VersionId`, because an upload in progress has none. It classifies from those
  bytes alone and registers with `uploadStatus: in_progress` and `uploadId`. The Assets service
  mints the asset with a `receiving` location and starts no ordinary pipelines. When the
  decision is `new_asset`, the Worker publishes `ObjectIngestStarted` with
  `ingest_phase: started`, `ingest_status: receiving`, the trigger envelope with
  `params.uploadId`, and `decodable_from_start`.
- **`decodable_from_start`** is true for Matroska and WebM, for MPEG-TS, and for an MP4 or MOV
  whose `moov` box precedes `mdat` or that is fragmented. It is false for everything else,
  including MXF and an MP4 whose index is at the end.
- **Later parts.** A part after the first publishes `ObjectPartReceived` with the asset id,
  upload id, part number, size and ETag, for the asset found by location. The part's bytes are
  not read. A part handled before part 1 has registered the asset publishes nothing.
- **Completion.** The `Object Created` event of `CompleteMultipartUpload` registers as usual.
  The Assets service answers `upload_finalized`, and the Worker publishes `ObjectIngested` with
  `ingest_phase: finalized` and `ObjectIngestCompleted` with `ingest_status: completed`.
- **Abort.** An aborted upload marks the receiving location deleted, publishes `AssetDeleted`
  with `deletionSource: upload_aborted`, and publishes `ObjectIngestAborted` when an asset was
  registered. When an object already exists at the key, the abort changes nothing.
- **Skips.** `NoSuchUpload`, `NoSuchPart` and `MethodNotAllowed` skip the record. A part
  handled after the upload completed is skipped. `AccessDenied` and throttling raise and are
  redelivered.

S3 does not order these events, so each handler reconciles with current state. The async job
router consumes `ObjectIngestCompleted` and `ObjectIngestAborted` to resume or fail runs parked
on `wait-for-ingest`. The package bundles `boto3` and `botocore` 1.44.15, the first release with
`get_part`. First-part intake needs a same-account connector, and the Worker role gains
`s3:GetIncompleteUpload` only for it.

## Interfaces

- Queue: the connector's ingestion queue; the sync relay writes `Object Created` envelopes with
  `_origin: sync` to the same queue.
- Registration: `POST` `/assets` and the `GET` `/assets/by-location` and `PATCH`
  `/assets/{assetId}/locations/{locationId}` routes of the Assets API.
- Events: see [events](events.md).
- Records: Human Review items and the breaker snapshot in the Human Review table.
- Metrics, namespace `MediaLake/Connectors`, dimensions `ConnectorId`, `TenantId` and `Origin`:
  `BatchSize`, `ObjectsIngested`, `ObjectsIngestedByType` (dimension `MediaType`),
  `ObjectsSkipped`, `ProcessingErrors`, `ParseErrors`, `AssetServiceUnavailable`,
  `AssetServiceServerError`, `AssetServiceRejected`, `AssetServiceBreakerOpen`,
  `TerminalFailureToHumanReview`, `IngestEventSuppressed` and the deferral metrics above.
- Log line: `worker.invocation` with the object key, origin, outcome (`ingested`, `skipped`,
  `deferred` or `failed`), error code and duration, which the Debug Console reads.

## Errors

| Condition | Result |
|---|---|
| Asset service unavailable, 5xx, breaker open | Redelivery, then the dead-letter queue. |
| Retryable 4xx | Redelivery. |
| Terminal 4xx | Human Review item, record acknowledged. |
| `ROOT_NOT_ACCEPTING` | Deferred; never reaches the dead-letter queue. |
| `ROOT_DELETED` | Dropped. |
| Object visibility cannot be determined | Record fails and is retried. |

## Limits

| Limit | Value |
|---|---|
| Worker timeout | 300 seconds |
| Asset service client timeout | 30 seconds |
| Classification read | Whole object up to 10 MB; otherwise 512 KB head and tail |
| First-part read | 10 MB |
| Breaker | Opens after 5 failures; half-opens after 30 seconds; closes after 3 successes |
| Deferral backoff | 30 seconds doubling, at most 15 minutes |
| Human Review item lifetime | 90 days |
| Checksum worker chunk, resume margin | 8 MiB, 90 seconds |
| EventsV2 publish attempts | 6 |

## Related

- [Overview](overview.md)
- [Provisioning](provisioning.md)
- [Event routing](routing.md)
- [Sync](sync.md)
- [Storage tiering](tiering.md)
- [Health and monitoring](health.md)
- [Events](events.md)
- [Assets ingest](../assets/ingest.md)
