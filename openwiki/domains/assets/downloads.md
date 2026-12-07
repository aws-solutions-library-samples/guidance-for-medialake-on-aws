---
type: Domain Topic
title: Assets downloads
description: How a selection of assets, files and segments becomes a download, including restores
  from archive storage, zip assembly, clips and notifications.
status: draft
owners:
- media-platform
sources:
- id: assets-download-routes
  title: backend/src/assets/downloads_api/routes/jobs.py
  resource: ../../../backend/src/assets/downloads_api/routes/jobs.py
- id: assets-download-http
  title: backend/src/assets/infra/download_http.py
  resource: ../../../backend/src/assets/infra/download_http.py
- id: assets-download-service
  title: backend/src/assets/domain/download_service.py
  resource: ../../../backend/src/assets/domain/download_service.py
- id: assets-download-selection
  title: backend/src/assets/domain/download_selection.py
  resource: ../../../backend/src/assets/domain/download_selection.py
- id: assets-download-jobs
  title: backend/src/assets/domain/download_jobs.py
  resource: ../../../backend/src/assets/domain/download_jobs.py
- id: assets-download-worker
  title: backend/src/assets/domain/download_worker.py
  resource: ../../../backend/src/assets/domain/download_worker.py
- id: assets-download-render
  title: backend/src/assets/domain/download_render.py
  resource: ../../../backend/src/assets/domain/download_render.py
- id: assets-zip-layout
  title: backend/src/assets/domain/zip_layout.py
  resource: ../../../backend/src/assets/domain/zip_layout.py
- id: assets-download-retrieval
  title: backend/src/assets/infra/download_retrieval.py
  resource: ../../../backend/src/assets/infra/download_retrieval.py
- id: assets-storage-tier
  title: backend/src/assets/domain/storage_tier.py
  resource: ../../../backend/src/assets/domain/storage_tier.py
- id: downloads-config
  title: infra/config/models/yaml_models.py
  resource: ../../../infra/config/models/yaml_models.py
---

# Assets downloads

## Overview

A user, an assistant or a pipeline step acting for a user can download any mix of assets, single
files and parts of assets in one request. One readable file is returned as a signed URL at once.
Anything larger becomes a **download job**: the service restores archived files, cuts clips,
stills, crops and page ranges, assembles a zip in S3, and notifies the job's owner when it is
ready. Downloads run in their own API function and worker queue.

## Rules and behaviour

### Request

`POST /downloads` takes:

| Field | Meaning |
|---|---|
| `items[]` | `{assetId, purpose?, representationId?, versionId?, componentId?, extent?}` per item. |
| `quality` | `viewing` (the default: what the player shows) or `original`. |
| `includeMetadata` | Add a JSON sidecar per asset with its identity, representation, files and metadata. |
| `archiveName` | The zip's name. |
| `restoreTier` | The restore speed to use for archived files. Requires `assets:restore`. |
| `alwaysJob` | Create a job even for one readable file, for a caller that cannot use a URL at once, such as a pipeline step acting for a user. |

- With nothing pinned, an item downloads `proxy/viewing`, else `source/original`.
- An item with an `extent` downloads part of the asset: a `time_range` of video or audio as a
  **clip**, a `time_point` of a video as a **still** (PNG), a `region` of an image or frame as a
  **crop** (PNG), or a `page_range` of a PDF as **pages**. MediaConvert cuts clips; the
  `download_cut` worker cuts stills, crops and pages.
- Every refusal is per item with a stable code, so one asset the user may not download does not
  stop the rest.
- One readable file answers `200` with `{mode: "direct", files: [{url, filename}]}`: an S3
  presigned URL with an attachment filename.
- A selection with archived files and no `restoreTier` creates nothing. It answers `200` with
  `{mode: "restore_required"}`, the number of archived files and the restore options, so the
  caller can confirm the cost and send the same request again with `restoreTier`.
- Anything else creates a job and answers `{mode: "job", job}`: `202` while the job is in
  progress, `200` when it is already ready.

### Job states

```mermaid
stateDiagram-v2
    [*] --> restoring : archived files, restoreTier sent
    [*] --> rendering : clips selected
    [*] --> queued
    restoring --> queued : every file restored
    rendering --> queued : every clip settled
    queued --> hashing
    hashing --> assembling
    assembling --> ready
    ready --> [*]
```

The diagram shows the path of a job from creation to a ready zip. A job may also fail, or be
cancelled by its owner, from any state before `ready`.

| State | Meaning |
|---|---|
| `restore_required` | Waiting for the owner to confirm a restore. `POST /downloads` does not create jobs in this state. |
| `restoring` | Restores were requested and are being waited for. |
| `rendering` | Clips are being cut. |
| `queued` | Waiting for the worker. |
| `hashing` | Computing each file's CRC-32 for the zip. |
| `assembling` | Writing the zip. |
| `ready` | The zip can be fetched. URLs are minted on request. |
| `failed` | The job failed. Each failed file carries its reason. |
| `cancelled` | The owner cancelled the job. |
| `expired` | The zip, or a restored copy, aged out. |

### Processing

- The `assets-downloads` queue carries every step of a job except stills, crops and page cuts,
  which go to the `assets-downloads-cut` queue that the `download_cut` worker reads. Jobs within the fast tier run in one
  invocation; larger jobs fan the CRC computation and the zip parts out over the queue. Each
  result is recorded in the same transaction that counts it, so a redelivered step never counts
  twice.
- Every read and copy carries the ETag recorded when the job was planned. A source that changed
  fails the job with `OBJECT_CHANGED`. A computed CRC is kept on the location for reuse.
- The zip uses STORE (no compression), with ZIP64 only where a field overflows and UTF-8 names.
  File bodies are copied into the zip by S3 part copy, so only headers and a small part of each
  file pass through compute. A selection larger than the maximum archive size is split into
  standalone volumes.
- Names are sanitised and de-duplicated without regard to case. A copy is named by its purpose,
  for example `Interview (viewing).mp4` beside `Interview.mov`, and copies of one purpose by what
  tells them apart, for example `Interview (reframe 9x16).mp4`.
- Whether a file needs a restore comes from the shared storage classification; see
  [storage tiering](storage.md). `GLACIER_IR` is read directly. `GLACIER`, `DEEP_ARCHIVE` and
  Intelligent-Tiering archive tiers need a restore.
- For a job created with `restoreTier`, the worker asks each offline file's connector to retrieve
  it, in parallel. It sends `restore_archived` through `POST /connectors/{connectorId}/tier-object`
  with the request id `dl-{jobId}-{index}`, the same command a user's retrieval sends. The
  connector Worker calls `RestoreObject` on its own role and records `restore_initiated` on the
  shared location. No download role holds `s3:RestoreObject`.
- A file in a managed root, in an unknown root or outside its connector's bucket, or a 4xx other
  than 429 from the connectors API, fails the job with that code. A 429 or 5xx retries the step,
  and files already asked for are not asked again.
- When S3 refuses the retrieval, the connector Worker reports `StorageTierRequestFailed` with the
  download's request id. The `handle_version_restore_failed` worker queues a `retrieval_failed`
  step, and the download worker fails the job at once with `DOWNLOAD_RETRIEVAL_FAILED` and S3's
  error in the message, if that file is still waiting on the retrieval.
- The `download_sweep` worker runs every minute. It checks each waiting object again when its
  retrieval speed is due (after 1 minute for `Expedited`, 15 for `Standard`, 30 for `Bulk`) and
  advances jobs whose files are restored. It fails a job when S3 shows no retrieval of a file 15 minutes after it was asked
  for (`DOWNLOAD_RETRIEVAL_NOT_STARTED`, for a command that no Worker received), and a queued, hashing or assembling job with no
  heartbeat for 45 minutes. A rendering job with no news for 15 minutes has its clips checked
  directly, and fails after 6 hours.

### Access and notification

Every route except creation is scoped to the job's owner; another user's job reads as not found.
URLs are minted when asked for and never stored. API Gateway body logging is turned off for these
routes because responses carry presigned URLs. `DownloadRestoreStarted`, `DownloadReady` and
`DownloadFailed` notify only the job's owner.

## Interfaces

| Route | Permission | Purpose |
|---|---|---|
| `POST /downloads` | `assets:download` | Start a download. |
| `GET /downloads` | `assets:download` | The caller's jobs, newest first. |
| `GET /downloads/{jobId}` | `assets:download` | One job; `includeFiles=true` adds its files. |
| `POST /downloads/{jobId}/url` | `assets:download` | Mint URLs for a ready job. |
| `POST /downloads/{jobId}/restore` | `assets:restore` | Confirm the restore for a job in `restore_required`. `POST /downloads` never creates such a job: it answers `restore_required` and the caller sends the request again with `restoreTier`. |
| `DELETE /downloads/{jobId}` | `assets:download` | Cancel an active job, or remove a finished one and its zip. |

## Errors

| Code | Condition |
|---|---|
| `DOWNLOAD_INVALID` | The request is malformed. |
| `DOWNLOAD_NOTHING_TO_DOWNLOAD` | No item could be downloaded. |
| `DOWNLOAD_LIMIT_EXCEEDED` | The selection exceeds the file or size limit. |
| `DOWNLOAD_NOT_FOUND` | The job does not exist or belongs to another user. |
| `DOWNLOAD_CONFLICT` | The command does not fit the job's state. |
| `DOWNLOAD_UNAVAILABLE` (503) | The job could not be started. Try again. |
| `DOWNLOAD_STALLED` | A queued, hashing or assembling job had no heartbeat for 45 minutes. |
| `OBJECT_CHANGED` | A source object changed after the job was planned. |
| `OBJECT_ARCHIVED` | A read reached an archived object that was not restored. |
| `RETRIEVAL_NOT_SUPPORTED`, `ROOT_NOT_FOUND` | A file's storage cannot be retrieved through a connector: a managed root, or a file outside its connector's bucket, or an unknown root. |
| `DOWNLOAD_RETRIEVAL_FAILED` | S3 refused a file's retrieval. The message carries S3's error. |
| `DOWNLOAD_RETRIEVAL_NOT_STARTED` | S3 showed no retrieval of a file 15 minutes after the connector was asked. |
| The connector's code | The connector refused the retrieval. |
| `RENDER_FAILED`, `RENDER_REJECTED` | A clip could not be cut. |
| `RENDER_TIMEOUT` | Clips were still rendering after 6 hours. |

## Limits

Deploy-time settings in the `downloads` block of the deployment configuration:

| Setting | Default |
|---|---|
| `fast_tier_max_bytes` | 2 GiB |
| `fast_tier_max_files` | 500 |
| `zip_retention_days` | 5 days |
| `zip_storage_class` | `STANDARD` |
| `presign_ttl_seconds` | 3,600 seconds |
| `restore_days` | 7 days |
| `restore_default_tier` | `Standard` |
| `max_job_files` | 10,000 |
| `max_job_bytes` | No limit |
| `max_archive_bytes` | 5 TB per volume |
| `max_job_segments` | 100 |
| `max_render_seconds` | 4 hours |

Scratch files are kept for one day. A request may list at most `max_job_files` items.

## Related

- [Delivery](delivery.md)
- [Storage tiering](storage.md)
- [Notifications](../notifications/overview.md)
