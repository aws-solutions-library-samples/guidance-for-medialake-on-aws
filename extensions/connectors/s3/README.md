# s3-connector

Media Lake S3 Connector for processing S3 events forwarded via SQS queue.

## Versions

- **1.1.0** reorganises the worker and changes nothing it does. `src/handler.py` keeps the
  Lambda entry point and the SQS record loop; each job has its own module behind the dispatch
  table in `src/event_routing.py` (`object_ingest`, `multipart_intake`, `delete_events`,
  `restore_events`, `storage_class_events`, `tag_events`, `annotation_events`,
  `restore_version_command`, `tier_commands`). Shared pieces are `worker_runtime` (settings,
  clients, per-record context), `asset_client`, `event_publisher`, `checksum_gate`, `s3_access`
  and `s3_event_models`. The settings, capabilities, resource names, environment variables,
  event shapes and log fields are those of 1.0.0, so a connector upgrades in place and can roll
  back. `tests/test_characterisation.py` runs the same recorded events through both versions and
  requires the same results, calls, logs and metrics.
- **1.0.0** is the single-file worker. It is not changed.

## Declared settings

- **Declared settings.** The template declares the connector's settings
  (`parameters`, `immutable_parameters`, `capabilities: [browse, sync, upload]`);
  the connectors service validates them, stores them as the connector's `config`
  and gives them to the worker as `CONNECTOR_CONFIG`. The worker refuses a batch
  when `CONNECTOR_CONFIG` is missing rather than ingesting with no filter.
- **Key filter as two lists.** `prefixFilter` is `{include, exclude}`: an object
  is ingested when its key matches an include pattern (or include is empty) and
  no exclude pattern.
- **Duplicate handling** is the `dedupStrategy` setting.
- **A realtime event keeps its object version.** EventBridge names the version
  `version-id` and the ETag `etag` in `detail.object`; both those spellings and
  the notification spellings (`versionId`, `eTag`) are read.

## First-part intake on multipart uploads

A connector created with `partIngest` registers a multipart upload from its first part. Connectors created
without `partIngest` ingest an object only when it completes.

- **First-part intake (S3 GetPart).** A connector created with `partIngest: true`
  registers an object as soon as part 1 of its multipart upload lands. The worker reads up
  to 10 MB of part 1 with `GetPart` (no `VersionId`: an upload in progress has none), runs
  the checks the object path runs on an object's head (key filter, magic-byte typing,
  ffprobe), and registers with `uploadStatus: in_progress`. The asset is minted with a
  `receiving` location and starts no ordinary pipelines. `ObjectIngestStarted` announces
  it, with `decodable_from_start` (whether the media can be decoded before the rest
  arrives) and a trigger envelope whose `params.uploadId` names the upload. Each later part
  publishes `ObjectPartReceived` (part number, size, ETag) without reading the part.
- **Completion finalizes the same asset.** The upload's `Object Created` registers as
  before; the Asset Service answers `upload_finalized` (size, CRC64NVME, storage class and
  S3 version land on the receiving location). `ObjectIngested` starts pipelines with
  `ingest_phase: finalized`, and `ObjectIngestCompleted` resumes any run paused on the
  upload (`wait-for-ingest`). An aborted upload marks the asset deleted and publishes
  `ObjectIngestAborted`; an abort over an object that already exists changes nothing.
- **Driven by S3's multipart-upload events.** The rule of a `partIngest` connector also
  routes `Object Multipart Upload Part Created` (one per UploadPart) and `Object Multipart
  Upload Aborted` to the connector's queue. The worker reads the upload id, part number,
  part size and part ETag from the event's `detail.multipart-upload-event-data`. A
  `partIngest` connector always gets a classic default-bus rule, because the shared
  EventsV2 `aws.s3` event source admits only the object events. First-part intake is
  same-account only.
- **IAM.** The connector role gains `s3:GetIncompleteUpload` on the bucket's objects only
  when `partIngest` is set.
- **Bundles boto3/botocore 1.44.15** (pinned in `src/requirements.txt`), the first public
  SDK with `s3.get_part`; the Lambda runtime's boto3 is older. It also carries
  `eventbridgev2`, which the connector needs from 1.44.0.

## Caller identity and storage roots

- **Caller proof.** Every Asset Service call carries a presigned `sts:GetCallerIdentity`
  URL inside its signature, so the API authorizer binds `connector-worker` to this
  connector's own role and tenant.
- **Storage roots.** Objects are addressed by this connector's root (its id) and the object
  key; the Asset Service derives the bucket and URI from the root. A registration refused with
  `ROOT_NOT_ACCEPTING` (the connector is paused or its root is not projected yet) stays on the
  queue with a growing backoff and is re-sent before the redrive limit; `ROOT_DELETED` drops the
  message with a metric; `LOCATION_OUTSIDE_ROOT` goes to Human Review.
- **EventsV2 publish retries.** Entries refused with `Throttling` or `InternalFailure` are
  retried, only the refused ones, up to six attempts with jittered backoff.

## S3 object versions

One S3 key is one asset; every S3 version of it is a version of the asset's source
representation.

- **Every event names its S3 version.** The connector reads `version-id`, `etag` and
  `sequencer` from both the classic and the EventsV2 envelope, reads and classifies that
  exact version (`GetObject`/`HeadObject` with `VersionId`), and registers it with the
  Asset Service. The registration answer (`new_version`, `touched`, `version_of`,
  `link_as_version`, …) is carried on `ObjectIngested` as `decision`, with
  `representation_id`, `representation_version` and `s3_version_id`, and the envelope
  subject is pinned to that version (`metadata.representation`), so a pipeline runs on
  the version that started it.
- **Hashless versions are decided before pipelines start.** Without a native CRC64NVME the
  registration carries the object's other S3 checksums (`nativeChecksums`) and the ETag, and
  offers to wait (`deferHashless`). When those cannot decide (same size, no comparable
  checksum) the Asset Service answers `hash_pending`: no `ObjectIngested` is published and the
  event is queued to the checksum worker, which streams the version, computes its CRC64NVME
  (resumably, so any size) and returns the event to this connector's queue with `_checksum`.
  That registration publishes as usual. A returned event is never held twice.
- **Same bytes again records activity only.** An overwrite with identical bytes is
  `touched`: the current version's `last_seen_at` moves, no version is added and no
  `ObjectIngested` is published.
- **Older events cannot overtake newer ones.** S3 events arrive unordered on every path.
  The Worker sends the object's `LastModified` as `objectModifiedAt`; a version older than
  the current one is recorded as history behind it (`late_version`) and never becomes
  current or starts a pipeline.
- **Removing a noncurrent S3 version** (`DeleteObject` with a `VersionId`) marks that
  version not restorable in the catalog. The asset and its current version are untouched.
- **Version retention.** The connector forwards its effective retention
  (`VERSION_RETENTION`) on every registration; the Asset Service keeps that many source
  versions, the current one included, and drops older catalog rows. Media Lake never
  deletes an S3 object or object version.
- **Explicit linking.** A new object carrying the S3 annotation `medialake.version-of` with
  payload `{"assetId": "...", "representationId": "..."}` registers as the next version of
  that representation (sent as `versionOf {assetId, representationId, carrier:
  "annotation"}`); the target must live in the same storage root. Tags are not read. An
  annotation added after upload (`Object Annotation Created`) links an object that was
  already registered on its own; that standalone asset is merged and deleted.
- **Restore by copy.** The Asset Service asks the connector (`POST
  /connectors/{id}/restore-object`, only when `uploadPermission` is `read_write`) to copy an
  older object version back over the key. The Worker runs the `CopyObject`; the new object
  version registers as the newest version, `restoredFrom` the old one. A failed copy is
  published as `AssetVersionRestoreFailed`.
- **EventsV2 publishes carry a `DeduplicationId`**:
  `sha256(source|detail-type|bucket|key|versionId|sequencer)`, so an SQS redelivery of
  the same S3 event is `DEDUPLICATED` instead of starting its pipelines again. An event
  with neither a version id nor a sequencer gets none.
- **IAM.** The connector roles hold the versioned object reads (`s3:GetObjectVersion`,
  `s3:GetObjectVersionTagging`, `s3:GetObjectVersionAttributes`), the annotation reads
  (`s3:ListObjectAnnotations`, `s3:GetObjectAnnotation`), and the bucket reads
  `s3:ListBucketVersions`, `s3:GetBucketVersioning` and `s3:GetLifecycleConfiguration`
  (`backend/src/connectors/domain/s3_grants.py`).

Sync (connectors domain) imports an object's older S3 versions as history when the
connector's `syncConfig.importHistory` is on, for new and already-known assets; the Worker
queues a checksum compute for each imported version.

## Overview

This connector processes S3 event notifications delivered as EventBridge events
via SQS. It supports the full range of S3 event types and provides:

- **Object classification** — magic-byte detection (python-magic), extension
  fallback, and ffprobe enrichment for video/audio
- **Key filtering** — include / exclude lists of prefixes and glob patterns
- **Checksum acquisition** — S3-native CRC64NVME only (via
  `GetObjectAttributes`); when absent the object registers hashless and the
  digest is computed asynchronously (generate-on-absent, `CHECKSUM_COMPUTE_QUEUE_URL`).
  There is no CRC32C/SHA256/ETag waterfall for dedup. Other S3 checksums and the
  ETag are sent only to compare two versions of the same key
- **Deduplication** — configurable strategies (prevent, link_auto_accept,
  link_and_review, independent_copy)
- **Asset Service integration** — four-axis registration via `POST /assets` (decision rule)
- **EventBridge publishing** — fire-and-forget connector events
- **Sidecar & package detection** — captions, XMP, DCP/IMF, Adobe projects
- **Partial batch failure** — Powertools BatchProcessor with SQS partial response

## Event Flow

```
S3 Bucket → EventBridge (default bus) → SQS Queue → This Lambda
```

Each SQS record body is a JSON-serialized EventBridge event:

```json
{
  "version": "0",
  "source": "aws.s3",
  "detail-type": "Object Created",
  "region": "us-east-1",
  "time": "2026-03-14T12:00:00Z",
  "detail": {
    "bucket": { "name": "my-bucket" },
    "object": { "key": "uploads/photo.jpg", "size": 12345, "etag": "abc123", "version-id": "v1" }
  }
}
```

No other input format is supported (no SNS wrapping, no legacy S3 notification format).

## Directory Structure

```
1.0.0/
├── src/
│   ├── __init__.py       # Package marker (tests import via `src.`)
│   ├── handler.py        # Main Lambda handler
│   ├── classifier.py     # Object classification engine
│   ├── four_axis.py      # Classification → {mediaType, format, grouping} contract subset
│   ├── prefix_filter.py  # Key filter (include / exclude)
│   ├── breaker.py        # Asset Service circuit breaker (self-contained)
│   ├── caller_proof.py   # Presigned sts:GetCallerIdentity proof on Asset Service calls
│   ├── failure_store.py  # Terminal-failure → Human Review writer
│   └── requirements.txt  # Python dependencies
├── tests/
│   ├── __init__.py
│   ├── test_handler.py       # Unit tests
│   ├── test_classifier.py
│   ├── test_four_axis.py
│   ├── test_failure_store.py
│   ├── test_part_ingest.py   # First-part intake (fixtures/s3-events: captured S3 events)
│   └── test_prefix_filter.py
├── conftest.py           # Test path/env bootstrap
├── template.yaml         # Connector configuration
├── build.sh
└── README.md
```

## Supported Events

| EventBridge detail-type       | S3 Event Mapped To                          | Handler                      |
| ----------------------------- | ------------------------------------------- | ---------------------------- |
| Object Created                | ObjectCreated:Put                           | `handle_object_created`      |
| Object Deleted                | ObjectRemoved:Delete                        | `handle_object_deleted`      |
| Object Restore Initiated      | ObjectRestore:Post                          | `handle_restore_initiated`   |
| Object Restore Completed      | ObjectRestore:Completed                     | `handle_restore_completed`   |
| Object Restore Expired        | ObjectRestore:Delete                        | `handle_restore_expired`     |
| Object Tags Added             | ObjectTagging:Put                           | `handle_tags_put`            |
| Object Tags Deleted           | ObjectTagging:Delete                        | `handle_tags_delete`         |
| Object Annotation Created     | ObjectAnnotation:Put                        | `handle_annotation_put` |
| Object Annotation Removed     | ObjectAnnotation:Delete                     | `handle_annotation_removed` |
| Object Multipart Upload Part Created (partIngest only) | MultipartUpload:PartUploaded | `handle_part_uploaded` |
| Object Multipart Upload Aborted (partIngest only)      | MultipartUpload:Aborted      | `handle_upload_aborted` |

Additional S3 events handled via event routing:

- `LifecycleTransition`, `LifecycleExpiration:Delete`, `LifecycleExpiration:DeleteMarkerCreated`
- `IntelligentTiering`
- `Replication:OperationFailedReplication`
- `ReducedRedundancyLostObject`

## Classification Engine

The classifier detects object types using a three-tier approach:

1. **Magic bytes** (python-magic) — reads the first 512 KB via S3 range request
   (head + tail for large objects; objects up to 10 MB are read whole so ffprobe
   sees the full file)
2. **Extension mapping** — 60+ extensions across video, audio, image, document,
   archive, project, and 3D model categories
3. **ffprobe enrichment** — extracts container format, codecs, duration for
   video/audio files

Special detection:

- **Sidecars**: captions (.srt, .vtt, .ttml), XMP, metadata JSON, tech metadata,
  AI insights, QC reports
- **Packages**: DCP (ASSETMAP), IMF (CPL, PKL), Adobe projects (.prproj, .aep)

## Environment Variables

| Variable                      | Required | Description                                |
| ----------------------------- | -------- | ------------------------------------------ |
| `CONNECTOR_ID`                | Yes      | Unique connector instance ID               |
| `TENANT_ID`                   | Yes      | Tenant identifier                          |
| `EVENT_BUS_NAME`              | Yes      | EventBridge bus name for connector events  |
| `ASSET_SERVICE_URL`           | Yes      | Asset service base URL — `handler()` fails the batch fast when unset |
| `DEPLOYED_VERSION`            | No       | Version string (default: 1.0.0)            |
| `ASSET_SERVICE_TIMEOUT`       | No       | Client timeout in seconds for synchronous Asset Service calls (default: 30). Must exceed API Gateway's 29s integration timeout so a slow-but-alive service is not misreported as unavailable |
| `CHECKSUM_COMPUTE_QUEUE_URL`  | No       | SQS queue for the async generate-on-absent CRC64NVME compute. Empty disables that path (objects then stay hashless) |
| `SIDECAR_DETECTION`           | No       | `true` re-enables connector-side sidecar detection (grouping=companion + advisory groupKey). Default `false` — association is a pipeline concern |
| `HUMAN_REVIEW_TABLE`          | No       | DynamoDB table for terminal failures and the circuit-breaker snapshot |
| `CONNECTOR_CONFIG`            | Yes      | The connector's validated settings as JSON (`prefixFilter`, `dedupStrategy`, …) |
| `FFPROBE_PATH`                | No       | Path to ffprobe binary (default: /opt/bin/ffprobe) |
| `VERSION_RETENTION`           | No       | JSON effective version retention (`{"max_versions": N, "source": "..."}`), written by the Connectors API. Absent: the Asset Service's deploy default |

## Testing

```bash
cd extensions/connectors/s3/1.0.0
pip install -r src/requirements.txt pytest
pytest tests/ -v
```
