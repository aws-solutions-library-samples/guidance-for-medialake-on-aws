---
type: Domain Topic
title: Azure Blob Storage connector
description: How an Azure Blob Storage connector copies the blobs of one container into a landing bucket of its own, keeps the copy in step with Azure from Event Grid notices that are only hints, signs in with an AWS web identity token and no stored secret, skips the blobs it cannot copy with a named reason, and what the platform checks while the customer sets up their side.
status: draft
owners:
- media-platform
sources:
- id: azure-template
  title: extensions/connectors/azure-blob/1.0.0/template.yaml
  resource: ../../../extensions/connectors/azure-blob/1.0.0/template.yaml
- id: azure-handler
  title: extensions/connectors/azure-blob/1.0.0/src/handler.py
  resource: ../../../extensions/connectors/azure-blob/1.0.0/src/handler.py
- id: azure-auth
  title: extensions/connectors/azure-blob/1.0.0/src/azure_auth.py
  resource: ../../../extensions/connectors/azure-blob/1.0.0/src/azure_auth.py
- id: azure-api
  title: extensions/connectors/azure-blob/1.0.0/src/azure_api.py
  resource: ../../../extensions/connectors/azure-blob/1.0.0/src/azure_api.py
- id: azure-store
  title: extensions/connectors/azure-blob/1.0.0/src/azure_store.py
  resource: ../../../extensions/connectors/azure-blob/1.0.0/src/azure_store.py
- id: azure-hooks
  title: extensions/connectors/azure-blob/1.0.0/src/hooks.py
  resource: ../../../extensions/connectors/azure-blob/1.0.0/src/hooks.py
- id: azure-live-check
  title: extensions/connectors/azure-blob/1.0.0/LIVE-CHECK.md
  resource: ../../../extensions/connectors/azure-blob/1.0.0/LIVE-CHECK.md
- id: core-worker
  title: layers/shared-utilities/python/shared_utilities/copy_worker/worker.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/copy_worker/worker.py
- id: core-decide
  title: layers/shared-utilities/python/shared_utilities/copy_worker/decide.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/copy_worker/decide.py
- id: core-store
  title: layers/shared-utilities/python/shared_utilities/copy_worker/store.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/copy_worker/store.py
- id: core-objects
  title: layers/shared-utilities/python/shared_utilities/copy_worker/objects.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/copy_worker/objects.py
- id: core-listing
  title: layers/shared-utilities/python/shared_utilities/copy_worker/listing.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/copy_worker/listing.py
- id: azure-notification
  title: backend/src/webhooks/domain/azure_notification.py
  resource: ../../../backend/src/webhooks/domain/azure_notification.py
- id: declaration
  title: backend/src/connectors/domain/declaration.py
  resource: ../../../backend/src/connectors/domain/declaration.py
- id: azure-end-to-end
  title: backend/tests/connectors/api/test_azure_blob_landing_end_to_end.py
  resource: ../../../backend/tests/connectors/api/test_azure_blob_landing_end_to_end.py
---

# Azure Blob Storage connector

## Overview

An Azure Blob Storage connector copies the blobs of one container into a bucket Media Lake makes
for that connector (its landing bucket) and keeps the copy in step with Azure: new blobs,
overwrites and deletes. The published S3 package, run as the connector's **ingest function**,
registers each copy as an asset of the Azure connector itself, so filters, facets and the delete
choices work on those assets. The connector never writes to Azure, and it stores no Azure secret:
it signs in with its own AWS role.

It is the second connector on the shared copying worker
(`shared_utilities.copy_worker`), after [Google Cloud Storage](gcs.md). The control worker, the
copy function and the report function are the shared core's; this connector's package adds the
sign-in (`azure_auth.py`), the Blob REST client (`azure_api.py`), the store that turns Azure's
answers into the worker's facts (`azure_store.py`) and the reading of an Event Grid notice
(`hooks.py`).

The customer sets up their own side first: they deploy one ARM template
(the file `template.json` in the version's `customer` folder, written by the template part of
this build) in their subscription, then type
the identity's client id back into Media Lake. Until Check connection passes, the connector waits
in `awaiting_setup` and nothing runs.

## Rules and behaviour

### Settings

| Setting | Values | Fixed after create |
|---|---|---|
| `tenantId` | The customer's directory (a GUID) | Yes |
| `storageAccount` | The storage account's name | Yes |
| `container` | The one container to copy from | Yes |
| `clientId` | The managed identity's client id. Not asked at create; typed back after the deployment (`PATCH` while `awaiting_setup`) | No |
| `include`, `exclude` | Patterns over the blob's name, in the S3 connector's pattern rules | No |
| `onSourceDelete` | `keep` (default) or `trash` | No |
| `fullSyncSchedule` | `daily` (default), `weekly` or `off` | No |
| `maxCopyRuns` | Copy runs at once, default 8 | No |
| `dedupStrategy` | The S3 connector's choices and default; read by the ingest function | No |

The settings reach the worker as `CONNECTOR_CONFIG` at provisioning and again when they change, so
the client id typed back is in the worker's settings at once. A pattern without `*`, `?` or `[` is a
name prefix; a name that ends in `/` is never copied. Exclusion wins.

### Setup

The type declares `setup` with `kind: file`: the web app offers the template file with Media Lake's
values filled in as parameter defaults, and a button that makes a new event key and shows it once.
The values are the issuer
address of the AWS account's web identity tokens (`awsIssuerUrl`), the connector's role
(`awsRoleArn`), the endpoint address, the storage account, the container and the connector's short
id. The one secret, `eventKey`, is the connector's own key secret (the platform makes it because the
setup declares a secret); the customer types it into the template's hidden field.

The key is made by the control worker's `setup_secret` action (`{"action": "setup_secret",
"name": "eventKey"}`, in the shared core's `setup_secret` module). It needs `WEBHOOK_KEY_SECRET_ARN`
(else `409 SETUP_NOT_SUPPORTED`), refuses a key made less than 60 seconds ago (`409
SETUP_SECRET_BUSY`, nothing written) and refuses a connector that is being deleted. It asks Secrets
Manager for a 64 character key and writes `{"value": <new>, "previousValidUntil": <now + 86400>}`
in one `PutSecretValue`, so the old key stays as `AWSPREVIOUS` and works for 24 hours, and answers
the name, the key and the time once. A stored key is never read back, and the key is never logged:
the worker logs the action and the outcome only. Only the newest key and the one before it work, so
two new keys within 24 hours end the oldest at once; the endpoint keeps a key for up to a minute, so
a new key may take that long to work. A secret that is not `{"value": ...}` is refused
(`500 SETUP_SECRET_UNREADABLE`) and Secrets Manager failing is `502 SETUP_SECRET_UNAVAILABLE`,
neither with a write.

The template makes a user-assigned managed identity `medialake-{s}` with a federated credential
(issuer = the AWS issuer, subject = the role ARN, audience `api://AzureADTokenExchange`), the
Storage Blob Data Reader role on the one container, an Event Grid system topic and a subscription
that posts `BlobCreated` and `BlobDeleted` for this container to the endpoint with the event key in
a secret header. Its output is the identity's `clientId`.

Check connection asks the worker's `check_setup`: rows `sign_in`, `read` and `events`.

| Row | Pass | Fails with |
|---|---|---|
| `sign_in` | A token from Entra | `CLIENT_ID_MISSING` (not typed back yet, nothing is asked of AWS or Azure), `WEB_IDENTITY_UNSUPPORTED` (the runtime's SDK has no `get_web_identity_token`), `WEB_IDENTITY_DISABLED` (outbound federation is off for the AWS account), `WEB_IDENTITY_DENIED`, `SIGN_IN_REFUSED` (Entra refused; the message names its `AADSTS` number) |
| `read` | One blob listed | `READ_DENIED` (the role assignment is missing), `CONTAINER_NOT_FOUND` |
| `events` | A notice for this container has arrived | Never fails: `warn` (`NO_EVENT_YET`) until the first one |

The design asks `events` to show that the handshake was answered. The worker cannot see that (the
webhooks service answers it, and nothing is queued for it), so `events` is the same as Google's:
the first real event settles it. A pass activates the connector and starts one `count` sync.

### Sign-in

```
Lambda role -> sts:GetWebIdentityToken (RS256, audience api://AzureADTokenExchange, 300 s)
            -> Entra token endpoint (client id, the AWS token as the client assertion)
            -> access token (about an hour) -> Blob REST API
```

The AWS token comes from `boto3`'s `sts.get_web_identity_token(Audience=[...],
SigningAlgorithm="RS256", DurationSeconds=300)` on a regional endpoint (the operation is not on the
global one); the parameters are those of the STS API reference
(`API_GetWebIdentityToken`). It is the connector's role that asks: its policy has the
`sts:GetWebIdentityToken` statement for exactly the audience the type's `identity.web_identity`
block names, and no other type's role has it. The Entra token is cached until 5 minutes before it
ends; a 401 from Blob Storage makes the worker ask again once, and a second 401 is a lost sign-in
(a copy then waits five minutes; it is not the blob's failure). Neither token, the assertion, a
response body nor a blob byte is ever logged.

### Notices are hints

Event Grid posts one event per request to the connector's endpoint, which checks the event key and
queues one hint (`azure.notification`). The worker never trusts what a hint says; it asks Azure
what the blob is at that moment and judges that.

| Notice | Worker's action |
|---|---|
| `Microsoft.Storage.BlobCreated` | Read the blob's properties; copy it if it is new or changed |
| `Microsoft.Storage.BlobDeleted` | Read the blob's properties; if it is gone, report it removed at source |
| Anything else (a rename, a tier change) | Ignore (counted as an arrival) |

The blob's name is the percent-decoded path after the container in the event's `url`. A hint whose
account or container is not this connector's is dropped before anything is read, as are a notice
of another kind or shape, one seen before (the event id), a second notice for the same blob in one
batch, and every notice while the connector is paused or being deleted. Renames of an account with
a hierarchical namespace are left out of this version.

### What the worker does with one blob

One rule (`decide.py`) serves the listing, the notices, the failure list's retry and a copy that
found its blob changed. It is the Google connector's, with one more row:

| Azure says | Row | Decision |
|---|---|---|
| Present, passes the patterns, copyable | none | Copy |
| Present, version differs | copied, failed, or queued for an older one | Copy as a new version |
| Present, same version | copied | Nothing |
| Present, queued or failed for this version | queued, failed | Nothing (a sync or a retry forces a failed one) |
| Present, the store gives a skip reason | any, unless this version was copied | **Skipped**: recorded with the reason, counted in `objects_skipped` and in `stats`, not queued |
| Absent | any row that is not removed | Removed at source |
| Present, fails the patterns | any | Left alone, its asset stays |

### Version, checksum and what is skipped

- **Version.** The blob's version id when the account keeps versions (`x-ms-version-id`,
  `VersionId` in a listing), else its ETag. A version travels in a tag, a ledger key and a queue
  message, so it is written in a safe form: a version id as it is, an ETag as `e-{etag}` (without
  its quotes). A read is pinned to exactly that version: a version id with the `versionid`
  parameter (an overwrite cannot break it, the old version stays readable), an ETag with
  `If-Match`. A 404 or a 412 means the version is gone: the copy is dropped and the blob judged
  again, so the newer version's copy follows.
- **Checksum.** The blob's `Content-MD5` when it has one (a blob made by a block upload may have
  none). With one, the copy is checked against it under 5 GiB, or at any size with `deepVerify`;
  the tag is `medialake-copy-checksum = md5:{32 hex}`. Without one, the copy is checked by size
  and carries no checksum tag.
- **Skipped, with a reason.** A page blob (`page_blob_unsupported`), an append blob
  (`append_blob_unsupported`), a blob in the archive tier (`archive_tier`: it cannot be read without
  rehydration), a name over 1,024 bytes (`name_too_long`: the landing bucket's key limit) and a
  directory placeholder of an account with a hierarchical namespace (`directory_marker`). A skipped
  blob is not tried again until it changes: a rehydrated blob has no reason any more, so the next
  listing or notice copies it.

### Blob REST calls

Plain HTTPS with `requests`, no Azure library, with `x-ms-version: 2024-11-04` pinned. Blob names
are percent-encoded one path segment at a time (UTF-8, `/` kept). The listing is XML, read with the
standard library after refusing any `<!` that is not a comment or a CDATA section (no DOCTYPE, no
entity), any NUL, anything that is not UTF-8, and any page over 16 MiB; a page that is not well
formed, or a blob that lacks its name, ETag or length, refuses the whole page. 429, 500, 502, 503
and 504 are retried with jittered back-off honouring `Retry-After` (capped at 30 s), then
`STORE_UNAVAILABLE`.

### Sync: count, then copy; state; deleting

As the Google connector: a `count` writes no object rows and leaves skipped blobs out of the
objects and bytes; the first `copy` is a person's choice; the scheduled full check starts only after
a first copy and runs daily by default; the rows are `FILE#`, `FACTS#`, `COPY#`, `LIST#`,
`SYNCJOB#` and `STREAM#` in the connector's own partition; `cleanup` stops all work, aborts open
uploads and removes the rows, and the landing bucket is kept. A skipped blob has a `FILE#` row with
status `skipped` and `skip_reason`; `stats` answers `files.skipped` and `files.skipReasons`
beside the `copies` block.

## What is not proven

The tests run against an in-memory Azure and a fake AWS token service. Nobody has yet shown, against
a real tenant, that Entra accepts AWS's token for the federated credential (design V2), that the
Lambda runtime's boto3 has `get_web_identity_token` (V4), that Event Grid sends the secret header on
the validation request (V9), or that a real blob event has the fields the hint parser reads (V12).
Two more are not proven: that a listing and a Get Blob Properties call give the same version when
the account keeps versions (if not, every full check would copy every blob again), and that Entra's
token lasts about an hour. `LIVE-CHECK.md` beside the template is the short script a person runs.

## Interfaces

| Interface | What |
|---|---|
| `POST /connectors/{id}/setup/check` | Runs `check_setup`; a pass activates |
| `PATCH /connectors/{id}` | The customer types `clientId` back while `awaiting_setup` |
| `POST /connectors/{id}/sync` | `mode` `count` or `copy` (default `copy`) |
| `GET /connectors/{id}/stats` | The worker's `stats` answer, unread |
| Worker actions | `tick`, `sync`, `sync_retry`, `list`, `check_setup`, `cleanup`, `stats`, `webhook_pause`, `webhook_resume`, `asset_update_retry` |

## Errors

| Code | Meaning |
|---|---|
| `SIGN_IN_LOST` | Azure or AWS refused the sign-in; Check connection names the cause |
| `OBJECT_NOT_FOUND` | Azure has no such blob |
| `STORE_REFUSED` | Azure refused the request (a 403: the role assignment is missing) |
| `STORE_UNAVAILABLE` | Azure did not answer after the retries |
| `STORE_ERROR` | A listing page was not a well formed listing, or was refused as unsafe or too large |
| `CONNECTOR_CLOSING` | The connector is being deleted |
| `CONNECTOR_MISCONFIGURED` | The worker cannot read its settings |

## Limits

- One container per connector.
- Listing pages of 1,000 blobs; a blob name of up to 1,024 bytes.
- A blob of up to 8,192 parts of at most 5 GiB each. A copy run is at most 30 minutes.
- Left out of this version: page and append blobs, blobs in the archive tier, snapshots,
  soft-deleted blobs, renames, sovereign clouds.

## Related

- [Google Cloud Storage connector](gcs.md): the same worker on another store.
- [Connector provisioning](provisioning.md): the landing shape, the `setup` and `identity` blocks.
- [Connector sync](sync.md): the worker engine and its report route.
- [Connector lifecycle](lifecycle.md): pause, resume and delete.
