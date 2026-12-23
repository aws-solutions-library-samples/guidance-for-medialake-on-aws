---
type: Domain Topic
title: Google Cloud Storage connector
description: How a Google Cloud Storage connector copies the objects of one bucket into a landing bucket of its own, keeps the copy in step with Google from signed notices that are only hints, reports what only Google knows to the asset, and what the platform checks while the customer sets up their side.
status: draft
owners:
- media-platform
sources:
- id: gcs-template
  title: extensions/connectors/gcs/1.0.0/template.yaml
  resource: ../../../extensions/connectors/gcs/1.0.0/template.yaml
- id: gcs-handler
  title: extensions/connectors/gcs/1.0.0/src/handler.py
  resource: ../../../extensions/connectors/gcs/1.0.0/src/handler.py
- id: gcs-auth
  title: extensions/connectors/gcs/1.0.0/src/gcs_auth.py
  resource: ../../../extensions/connectors/gcs/1.0.0/src/gcs_auth.py
- id: gcs-api
  title: extensions/connectors/gcs/1.0.0/src/gcs_api.py
  resource: ../../../extensions/connectors/gcs/1.0.0/src/gcs_api.py
- id: gcs-store
  title: extensions/connectors/gcs/1.0.0/src/gcs_store.py
  resource: ../../../extensions/connectors/gcs/1.0.0/src/gcs_store.py
- id: gcs-hooks
  title: extensions/connectors/gcs/1.0.0/src/hooks.py
  resource: ../../../extensions/connectors/gcs/1.0.0/src/hooks.py
- id: gcs-live-check
  title: extensions/connectors/gcs/1.0.0/LIVE-CHECK.md
  resource: ../../../extensions/connectors/gcs/1.0.0/LIVE-CHECK.md
- id: core-worker
  title: layers/shared-utilities/python/shared_utilities/copy_worker/worker.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/copy_worker/worker.py
- id: core-decide
  title: layers/shared-utilities/python/shared_utilities/copy_worker/decide.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/copy_worker/decide.py
- id: core-listing
  title: layers/shared-utilities/python/shared_utilities/copy_worker/listing.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/copy_worker/listing.py
- id: core-copy-run
  title: layers/shared-utilities/python/shared_utilities/copy_worker/copy_run.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/copy_worker/copy_run.py
- id: core-report-run
  title: layers/shared-utilities/python/shared_utilities/copy_worker/report_run.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/copy_worker/report_run.py
- id: core-state
  title: layers/shared-utilities/python/shared_utilities/copy_worker/state.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/copy_worker/state.py
- id: core-cleanup
  title: layers/shared-utilities/python/shared_utilities/copy_worker/cleanup.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/copy_worker/cleanup.py
- id: gcs-notification
  title: backend/src/webhooks/domain/gcs_notification.py
  resource: ../../../backend/src/webhooks/domain/gcs_notification.py
- id: manage-setup
  title: backend/src/connectors/api/routes/manage_setup.py
  resource: ../../../backend/src/connectors/api/routes/manage_setup.py
- id: gcs-end-to-end
  title: backend/tests/connectors/api/test_gcs_landing_end_to_end.py
  resource: ../../../backend/tests/connectors/api/test_gcs_landing_end_to_end.py
---

# Google Cloud Storage connector

## Overview

A Google Cloud Storage connector copies the objects of one bucket into a bucket Media Lake makes
for that connector (its landing bucket) and keeps the copy in step with Google: new objects,
overwrites and deletes. The published S3 package, run as the connector's **ingest function**,
registers each copy as an asset of the Google connector itself, so filters, facets and the
delete choices work on those assets. The connector never writes to Google, and it stores no
Google secret: it signs in with its own AWS role.

Four functions run for each connector: the ingest function, and three of the connector's own.
The **control worker** decides what to copy and what to report: it takes the notices, lists the
bucket, answers the sync, the setup check, the cleanup and the stats. The **copy function** moves
the bytes, one object per queue message, through the shared copy engine. The **report function**
looks for the asset of an object just copied and reports the object's facts to it. All of the
logic that is not Google's lives in the shared layer
(`shared_utilities.copy_worker`); the connector's package adds the sign-in, the JSON API client
and the reading of a notice.

The customer sets up their own side first: they deploy one Terraform folder
(`extensions/connectors/gcs/1.0.0/customer/`) in their Google project. Until Check connection
passes, the connector waits in `awaiting_setup` and nothing runs.

## Rules and behaviour

### Settings

| Setting | Values | Fixed after create |
|---|---|---|
| `projectId` | The Google project's id; the push service account's address is built from it | Yes |
| `projectNumber` | The project's number; the sign-in names the pool by it | Yes |
| `sourceBucket` | The one bucket to copy from | Yes |
| `include`, `exclude` | Patterns over the object's name, in the S3 connector's pattern rules | No |
| `onSourceDelete` | `keep` (default) or `trash` | No |
| `fullSyncSchedule` | `daily` (default), `weekly` or `off` | No |
| `maxCopyRuns` | Copy runs at once, default 8 | No |
| `dedupStrategy` | The S3 connector's choices and default; read by the ingest function | No |

A pattern without `*`, `?` or `[` is a name prefix, with no leading slash (`raw/2026/`); a name
that ends in `/` (a folder placeholder) is never copied. Exclusion wins.

### Setup

The setup view (`GET /connectors/{id}/setup`) gives the kind (`git`), the repository, the folder
and the release tag, and one value, `medialake_setup`: a base64 JSON document with exactly six keys
and no secret.

| Key | Value |
|---|---|
| `aws_account_id` | Media Lake's AWS account |
| `aws_role_name` | The connector's role |
| `endpoint_url` | The connector's endpoint address |
| `bucket_name` | `sourceBucket` |
| `connector_short_id` | The first 8 characters of the connector's id |
| `project_id` | `projectId` |

The Terraform makes a workload identity pool and an AWS provider whose condition names the
account and this role only, a read grant (the Storage Object Viewer role) on the bucket for that
role, a Pub/Sub topic and a bucket notification (finalize, delete, archive) to it, a push service
account, and a push subscription that calls the endpoint with a token whose audience is the
endpoint address. Names are fixed by the short id: pool `medialake-{s}`, provider `medialake-aws`, topic and
subscription `medialake-{s}`, push account `medialake-push-{s}@{projectId}.iam.gserviceaccount.com`.

Check connection (`POST /connectors/{id}/setup/check`) asks the worker's `check_setup`: rows
`sign_in`, `read` (one page of the bucket listed) and `events`. `events` is `warn`
(`NO_EVENT_YET`) until a notice for this bucket has arrived: nothing in Google can be read back
with read-only rights to prove the subscription exists, so "none yet" never blocks. A pass
activates the connector and starts one `count` sync as the system.

### Sign-in

```
Lambda role -> signed GetCallerIdentity request -> Google STS -> access token (1 hour) -> JSON API
```

The worker signs an AWS `GetCallerIdentity` request with the role's own credentials, with the
pool provider as a signed header (`x-goog-cloud-target-resource`), and exchanges it at
`https://sts.googleapis.com/v1/token` for a token with the read-only Storage scope. The token is
cached until 5 minutes before it ends; a 401 from the JSON API makes the worker ask again once,
and a second 401 is a lost sign-in. Nothing signed, no token and no object byte is logged.

### Notices are hints

A Pub/Sub push reaches the connector's endpoint, which verifies Google's signed token (issuer,
audience, sender) and queues one hint (`gcs.notification`). The worker never trusts what a hint
says; it asks Google what the object is at that moment and judges that.

| Notice | Worker's action |
|---|---|
| `OBJECT_FINALIZE` | Read the object; copy it if it is new or changed |
| `OBJECT_DELETE` with `overwrittenByGeneration` | Ignore: the finalize notice of the new generation follows |
| `OBJECT_DELETE` | Read the object; if it is gone, report it removed at source |
| `OBJECT_ARCHIVE` | As delete (a bucket that keeps versions) |
| `OBJECT_METADATA_UPDATE` | Ignore |

Dropped without a look-up: a notice that is not this kind or is malformed, a notice that names
another bucket than the connector's, one seen before (the Pub/Sub message id, remembered for the
life of the container), a second notice for the same object in one batch, and every notice while
the connector is paused or being deleted. A resume starts one full check, because deliveries sent
while paused were refused. A failed look-up is a batch item failure, so only that message is
retried.

### What the worker does with one object

One rule (`decide.py`) serves the listing, the notices, the failure list's retry and a copy that
found its object changed:

| Google says | Row | Decision |
|---|---|---|
| Present, passes the patterns | none | Copy |
| Present, version (generation) differs | copied, failed, or queued for an older one | Copy as a new version |
| Present, same version | copied | Nothing |
| Present, same version | removed | Back: mark copied, report the object present again |
| Present, queued for this version | queued, not older than an hour | Nothing |
| Present, failed for this version | failed | Nothing, unless a sync or a retry forces it |
| Absent | any row that is not removed | Removed at source |
| Present, fails the patterns | any | Left alone, its asset stays |

### State rows

All rows are in the connector's own partition: `FILE#{sha256(name)}` (name, version, size,
status `queued`, `copied`, `failed` or `removed`, the copied and queued versions, the asset id),
`FACTS#{fileId}` (the object's facts wait for an asset), `COPY#{copyId}` (the copy engine's
ledger), `LIST#{jobId}` (a listing's saved place), `SYNCJOB#{syncId}` (a sync's counters) and
`STREAM#` (the closing mark, the time of the last notice, `first_copy_at`, `last_full_check_at`,
`paused` and the tick's lock).

### Sync: count, then copy

| Step | What happens | Who starts it |
|---|---|---|
| Activation | Notices flow. New and changed objects are copied from now on | Automatic |
| Count | The bucket is listed and the objects and bytes that pass the patterns are reported. Nothing is copied and no object row is written | Automatic, right after activation, and on request |
| First copy | The bucket is listed again and every object the catalog lacks is queued | A person presses Start |
| Scheduled full check | The same listing, daily by default. Not before a first copy has finished once, and never while a listing is running or the connector is paused | The tick |
| Sync Now | The same listing, on demand | A person |

A listing saves its place after each page of 1,000 and continues in a new run a minute before its
Lambda would end; the tick restarts one that went quiet for 20 minutes. In `copy` mode each
object seen is stamped with the listing's id; when the listing ends, a second pass asks Google
about every row it did not see and reports it removed when Google says it is gone. The sync's
report carries `total_objects_scanned` and `total_bytes_scanned` (and the rest of the platform's
report statistics); a sync ends when its listing is done and every copy it queued has ended.

### Copying

One object is one multipart upload in slices, several at once, its state in a `COPY#` ledger row.
The read is a `Range` request with the generation pinned: a 404 means the generation is gone, and
the copy is dropped and the object judged again, so the newer version's copy follows. The whole
object's CRC32C is checked against Google's at any size (each part's CRC is kept in the ledger and
the parts are combined at the end), so a mismatch aborts the upload (`checksum_mismatch`) and is
tried again, three tries in all, before the object is listed as failed with its reason. The copy's
key in the landing bucket is the object's name, unchanged. Each copy carries the contract's tags:
the `file-id` is the SHA-256 of the object's name (a name does not fit a tag value), the version is
the generation, the checksum `crc32c:{8 hex}`. A lost sign-in is not the object's failure: the
message waits five minutes.

### Facts

The report function finds the asset by the connector's own root and the copy's key and sends
`PUT /assets/{id}/source-facts` with the object's name (the last segment), its path, its modified
time, `followName`, and `location {key: name, versionId: generation, state}`. The Assets service
writes the asset's Original location from it. A removal sends `removedAtSource: true`,
`onRemoved` from `onSourceDelete`, and the location `deleted`; the asset is kept and marked, or
moved to the trash, as chosen. While the asset is not registered yet the report function sends
itself the next message (15 to 900 seconds); after two days it gives up and leaves the reason on
the object's row, where `stats` counts it and `asset_update_retry` finds it.

### Deleting the connector

`cleanup` stops all work (a closing mark on `STREAM#`), aborts each open multipart upload and
proves it gone, waits until no listing has moved for 90 seconds, then removes every row of the
worker's own kinds. The landing bucket and its copies are kept; nothing in Google is touched. The
customer deletes their own deployment.

### Stats

The `stats` answer starts with the `copies` block every landing worker answers: `copied`,
`waiting`, `failed`, `bytesCopied`, and `lastEventAt` and `lastFullCheckAt` once they exist.

## What is not proven

The tests run against an in-memory Google. Nobody has yet shown, against a real project, that
Google accepts the signed request in the shape the worker builds (design V1), that a real notice
has the attributes the hint parser reads (V12), that the 64 ordering groups keep up with a bulk
upload (V6), that Infrastructure Manager takes the one long `medialake_setup` value (V7), or that
`awscrt` is in the Lambda runtime (V14). `LIVE-CHECK.md` beside the template is the short script a
person runs to prove them.

## Interfaces

| Interface | What |
|---|---|
| `GET /connectors/{id}/setup` | The setup view above |
| `POST /connectors/{id}/setup/check` | Runs `check_setup`; a pass activates |
| `POST /connectors/{id}/sync` | `mode` `count` or `copy` (default `copy`) |
| `GET /connectors/{id}/stats` | The worker's `stats` answer, unread |
| Worker actions | `tick`, `sync`, `sync_retry`, `list`, `check_setup`, `cleanup`, `stats`, `webhook_pause`, `webhook_resume`, `asset_update_retry` |

## Errors

| Code | Meaning |
|---|---|
| `SIGN_IN_LOST` | Google refused the AWS request or the token; Check connection names the cause |
| `OBJECT_NOT_FOUND` | Google has no such object |
| `STORE_REFUSED` | Google refused the request (a 403: the grant is missing) |
| `STORE_UNAVAILABLE` | Google did not answer after the retries (429 and 5xx are retried with back-off) |
| `CONNECTOR_CLOSING` | The connector is being deleted |
| `CONNECTOR_MISCONFIGURED` | The worker cannot read its settings |

## Limits

- One bucket per connector.
- Listing pages of 1,000 objects; an object name of up to 1,024 bytes.
- An object of up to 8,192 parts of at most 5 GiB each.
- One copy run is at most 30 minutes and stops at 25. Memory is about eight slices of 128 MiB, so
  the copy function has 3,008 MB.
- Left out of this version: requester-pays buckets, customer-supplied encryption keys, object
  metadata and custom time as asset metadata, metadata-update notices.

## Related

- [Connector provisioning](provisioning.md): the landing shape and the `setup` block.
- [Connector sync](sync.md): the worker engine and its report route, including `count`.
- [Connector lifecycle](lifecycle.md): pause, resume and delete.
- [Box connector](box.md): the other landing-shape worker.
