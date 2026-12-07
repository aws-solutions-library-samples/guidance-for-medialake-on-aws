---
type: Domain Topic
title: Upload sessions and presigning
description: How an upload is validated, presigned, tracked as a session, completed, registered as an asset and aborted, and which contexts decide where the bytes land.
status: draft
owners:
- media-platform
sources:
- id: uploads-api-handler
  title: backend/src/uploads/api/handler.py
  resource: ../../../backend/src/uploads/api/handler.py
- id: uploads-models
  title: backend/src/uploads/api/models.py
  resource: ../../../backend/src/uploads/api/models.py
- id: uploads-contexts
  title: backend/src/uploads/contexts.py
  resource: ../../../backend/src/uploads/contexts.py
- id: uploads-destination
  title: backend/src/uploads/destination.py
  resource: ../../../backend/src/uploads/destination.py
- id: uploads-config
  title: backend/src/uploads/config.py
  resource: ../../../backend/src/uploads/config.py
- id: uploads-validation
  title: backend/src/uploads/utils/validation.py
  resource: ../../../backend/src/uploads/utils/validation.py
- id: uploads-s3
  title: backend/src/uploads/utils/s3.py
  resource: ../../../backend/src/uploads/utils/s3.py
- id: uploads-dynamodb
  title: backend/src/uploads/utils/dynamodb.py
  resource: ../../../backend/src/uploads/utils/dynamodb.py
- id: uploads-registration
  title: backend/src/uploads/registration.py
  resource: ../../../backend/src/uploads/registration.py
- id: uploads-stack
  title: infra/stacks/uploads_service_stack.py
  resource: ../../../infra/stacks/uploads_service_stack.py
- id: media-assets-bucket
  title: infra/constructs/domain/mediaconvert_infra.py
  resource: ../../../infra/constructs/domain/mediaconvert_infra.py
- id: assets-storage-roots
  title: backend/src/assets/domain/storage_roots.py
  resource: ../../../backend/src/assets/domain/storage_roots.py
---

# Upload sessions and presigning

## Overview

An upload begins when a caller asks for a presigned URL. The service validates the declared file,
chooses the destination, records an upload session and returns either one presigned `PUT` URL or
the identifiers of a multipart upload. The caller sends the bytes to S3 directly. A call to
complete the upload then checks the object in S3, closes the session and, for the contexts that
mint an asset, starts registration.

A session is private to the user who created it. Its status moves through a small set of
states, and the two transitions that end a session are conditional writes, so that a
completion and an abort cannot both succeed.

## Rules and behaviour

### Upload contexts

An upload context is a server-side policy. The request body names a context in `context`; an
omitted or empty value means `asset`, and any other unknown value answers `VALIDATION_ERROR`.

| Context | Key layout | Accepted types | Registrant | Directly selectable |
|---|---|---|---|---|
| `asset` | `assets/{tenantId}/{userId}/{uuid8}/{name}` | `image/`, `audio/`, `video/` | `core` | Yes |
| `scratch` | `{SCRATCH_KEY_PREFIX}/{tenantId}/{userId}/{uuid8}/{name}` | Any | `none` | Yes |
| `shared_media` | `{SHARED_MEDIA_KEY_PREFIX}/{tenantId}/{uuid8}/{name}` | `image/`, `audio/`, `video/` | `core` | No |
| `user_media` | `{USER_MEDIA_KEY_PREFIX}/{tenantId}/{userId}/{uuid8}/{name}` | `image/`, `audio/`, `video/` | `core` | No |
| `connector` | `{destination}{name}`, inside the connector's prefix | `image/`, `audio/`, `video/` | `connector` | No, use the connector route |
| `alias` | `{destination}{name}`, from the alias | The alias's list, else `image/`, `audio/`, `video/` | `connector` | No, use the alias route |

`{uuid8}` is the first eight hexadecimal characters of a random identifier, and `{name}` is the
sanitized file name. The `shared_media` layout has no user segment, because the tenant owns the
content and the uploader is attribution only. The `shared_media` and `user_media` contexts are
defined in the registry, and no route of the Uploads API selects them.

The generic route `POST /uploads/presigned-url` refuses a context that is not directly selectable
with `VALIDATION_ERROR`. For `connector` and `alias` the message names the targeted route. For
`shared_media` and `user_media` no route exists, and the message names a path that is not served. The connector and alias routes are described
in [targets](targets.md).

### Validation at presign

Every presign checks the file name, the size and the type before any S3 call.

- The file name must be present and at most 255 characters. The request model requires one to 255
  characters.
- The size must be greater than zero and at most the context's ceiling, which is 5 TiB for every
  context. An alias may set a smaller `maxSize`.
- The type must be present. The `asset` context and the connector route require an effective type
  that starts with `image/`, `audio/` or `video/`. The `scratch` context accepts any type.
- The effective type is the reported `fileType`, except when the reported type is empty,
  `application/octet-stream` or `binary/octet-stream`. Then the file name extension is looked up in a
  table of professional media formats such as `exr`, `dpx`, `hdr`, `tga`, `psd` and camera raw
  formats. The presigned URL still signs the type the client reported.
- `metadata`, when present, is stored on the session as sent. It must have at most 50
  top-level keys and at most 32 KiB when serialized.

### Destination and key

The destination is derived on the server from the authenticated identity and the context, never
from a client-supplied key. The key of a managed context embeds the tenant. The file name is
sanitized: control characters are removed, path separators and any character outside letters, digits,
dot, hyphen and underscore become underscores, runs of underscores collapse, leading and trailing dots and
spaces are removed, and a name longer than 200 characters is cut while keeping an extension of up to 10
characters. An empty result becomes `unnamed_file`.

A completed `asset` upload is registered with the storage root `managed:media-assets`. That root
of the Assets service admits only keys of the form `{area}/{tenantId}/…`, which is why every key
of a managed context contains the tenant as its second segment.

### Single-part and multipart

An upload is multipart when the request sets `isMultipart` or declares more than 100 MiB.

- **Single part.** The response carries `uploadId`, `s3Key`, `context`, `isMultipart`, `url`,
  `headers` and `expiresIn`. The URL signs the content type and the declared content length, so S3 rejects a body of
  another length. It is valid for 3,600 seconds.
- **Multipart.** The service creates an S3 multipart upload and returns `uploadId`, `s3Key`,
  `s3UploadId`, `context`, `isMultipart` and `expiresIn`. The caller requests one URL per part from
  `POST /uploads/sign-part`, which is valid for 14,400 seconds. The service does not prescribe a part
  size. The `expiresIn` of a multipart presign response is 14,400, the lifetime of a part URL.

`sign-part` requires the session to belong to the caller and be `pending`, the session to be a
multipart upload, and the `key` in the body to equal the session's key.

### Completion

`POST /uploads/complete` runs these steps in order.

1. Load the session by tenant and `uploadId`. A missing session is `NOT_FOUND`, another user's
   session is `FORBIDDEN`, and a session that is not `pending` is `CONFLICT`.
2. Check that `s3Key` equals the session's key and that `isMultipart` equals the session's value.
   A multipart completion also requires a non-empty `parts` list.
3. Claim the session by changing `pending` to `completing` with a conditional write. A lost claim
   answers `CONFLICT` and names the status that won.
4. For a multipart upload, complete it in S3, sorting the parts by `partNumber`. For a single-part
   upload, take the `eTag` from the request.
5. Read the object's metadata with `HeadObject`. When the object is absent, return the session to
   `pending` and answer `S3_NOT_FOUND`, so the client can upload again and retry.
6. When the actual size is larger than the declared size, set the session to `failed`, delete
   the object and answer `SIZE_MISMATCH`. An object that is smaller than declared is accepted.
7. Set the session to `completed` and return `s3Key`, `fileName`, `fileSize`, `fileType` and
   `eTag`.

After step 7, a context that mints an asset (every context except `scratch`) stamps these object
tags: `medialake-upload-session`, `medialake-uploaded-by` and `medialake-context`. An S3 client error while
tagging is logged and does not fail the upload. The registrant then decides what happens next.

- **`core` registrant** (`asset`, `shared_media`, `user_media`). The service sends a SigV4-signed `POST` to `/assets` on the shared
  API, as the `uploads-service` identity, with `source` set to `upload`, the storage location
  (`managed:media-assets`, the key and the class `STANDARD`), a media type derived from the content
  type (`image`, `video`, `audio` or `other`), `grouping` set to `standalone`, the file name as title,
  the object tags, the verified size and the verified entity tag. The call times out after 10
  seconds by default. When the Assets service answers with an asset identifier, the response gains
  `resourceId`, `resourceUrl` (`/assets/{assetId}`) and `registrationDecision`, and the session stores
  `assetId` and `registrationStatus` `registered`. When the base URL is not configured or the call
  fails, the response carries `registrationStatus` `pending` and the session stores the same value.
- **`connector` registrant** (`connector`, `alias`). The service makes no registration call. The
  connector that watches the bucket registers the object when it ingests it, and the tags let
  that registration carry the upload session identifier.
- **No registrant** (`scratch`). Nothing registers the object.

An unknown context on a stored session does not fail a completed upload; the service skips the
registration step.

When an `AssetCreated` event later carries the session identifier, the correlation worker sets
`assetId` and `registrationStatus` `registered`; see [events](events.md).

### Abort

`POST /uploads/abort` answers success without any change when the session is already `aborted`.
Otherwise it claims the session from `pending` to `aborting`. The winner aborts the S3 multipart
upload when the session is multipart, then sets `aborted`. A failure of the S3 abort is logged and does
not fail the request. A single-part session has no S3 upload to abort, so abort changes only the
session; an object already sent stays in S3. The `s3Key` in the abort body is ignored.

### Reading sessions

`GET /uploads` returns the caller's sessions, newest first, from the `userId-createdAt-index` index,
filtered to the caller's tenant. `GET /uploads/{uploadId}` returns one session and answers
`FORBIDDEN` to any other user. Both return the same view: `uploadId`, `fileName`, `fileSize`,
`fileType`, `status`, `context`, `createdAt`, and, when present, `resourceId` and `resourceUrl`,
`registrationStatus`, and `targetType` with `targetId`.

## States and transitions

```mermaid
stateDiagram-v2
    [*] --> pending: presign
    pending --> completing: complete claims
    pending --> aborting: abort claims
    completing --> completed: object verified
    completing --> pending: object absent
    completing --> failed: object larger than declared
    aborting --> aborted: multipart aborted
    completed --> completed: registration outcome recorded
    pending --> [*]: expires
    completed --> [*]: expires
```

The diagram shows the session statuses and the transitions that the complete and abort
requests make; every status ends when the session's time-to-live passes.

| Status | Meaning | Left by |
|---|---|---|
| `pending` | The session exists and no terminal request has claimed it. | Complete, abort, expiry. |
| `completing` | A complete request holds the claim. | The same request: `completed`, `failed`, or `pending` when the object is absent. |
| `completed` | The object is verified. `assetId` and `registrationStatus` may be added. | Expiry. |
| `aborting` | An abort request holds the claim. | The same request: `aborted`. |
| `aborted` | The transfer was cancelled. | Expiry. |
| `failed` | The object exceeded its declared size and was deleted. | Expiry. |

`registrationStatus` is separate from `status`. It is `pending` when the inline registration call
produced no asset identifier, and `registered` once an asset identifier is recorded.

## Interfaces

| Route | Purpose |
|---|---|
| `POST /uploads/presigned-url` | Create a session and presign a managed context. |
| `POST /uploads/sign-part` | Presign one part of a multipart upload. |
| `POST /uploads/complete` | Complete an upload. |
| `POST /uploads/abort` | Abort an upload. |
| `GET /uploads` | List the caller's sessions. |
| `GET /uploads/{uploadId}` | Read one session. |

The request and response shapes are in [API](api.md). The session record is stored in the
`upload-sessions` table with the attributes `uploadId`, `userId`, `tenantId`, `fileName`,
`fileSize`, `fileType`, `s3Key`, `isMultipart`, `status`, `context`, `createdAt`, `expiresAt` and
`ttl`, plus `s3UploadId`, `s3Bucket`, `s3Region`, `targetType`, `targetId`, `metadata`, `assetId`,
`registrationStatus`, `notifiedAt`, `pendingActions` and `updatedAt` when they apply. Registration
and its events are described in [events](events.md).

## Errors

Error bodies use the shared envelope with the `code` shown.

| Code | Status | Condition |
|---|---|---|
| `VALIDATION_ERROR` | 400 | A request field fails validation, the context is unknown or not directly selectable, `key` or `s3Key` differs from the session's, `isMultipart` differs, parts are missing, or the session is not multipart when it must be. |
| `INVALID_FILE_NAME` | 400 | The service's own file name check fails. The request model rejects an empty or over-long name earlier, with `VALIDATION_ERROR`. |
| `INVALID_FILE_SIZE` | 400 | The size is above the context ceiling or above an alias's cap. The request model rejects a size of zero or less earlier, with `VALIDATION_ERROR`. |
| `INVALID_FILE_TYPE` | 400 | The effective type is not accepted by the context. |
| `SIZE_MISMATCH` | 400 | The object that landed is larger than declared. The object is deleted and the session is `failed`. |
| `FORBIDDEN` | 403 | The session belongs to another user. |
| `NOT_FOUND` | 404 | No session with that identifier exists in the caller's tenant. |
| `S3_NOT_FOUND` | 404 | The object is not in S3 at completion. |
| `CONFLICT` | 409 | The session is not `pending`, or another request won the claim. The claim message is `Upload is already {status}` with a `details` entry for `status`. |
| `INTERNAL_ERROR` | 500 | The session has no key, or an S3 call raised an error that no code maps. |

Failure modes without a dedicated code:

- Any exception after the claim leaves the session in `completing`: a failure of the S3 multipart
  completion, a `HeadObject` error other than 404, or a failed delete of an oversized object. Only
  the absent-object branch releases the claim, so the session stays `completing` until its
  time-to-live removes it, and further complete and abort requests answer `CONFLICT`.
- A failed or skipped registration call leaves `registrationStatus` as `pending`. The service does
  not retry the call, so only an `AssetCreated` event that carries the session identifier, emitted
  by another source, changes it.
- A tag that cannot be written is logged. A `core` registration still sends the tags in its request,
  but a connector reads them from the object, so a connector registration then lacks the session
  identifier and the worker cannot link the session.

## Limits

| Limit | Value |
|---|---|
| Declared file size | 1 byte to 5 TiB |
| File name in the request | 255 characters |
| File name in the key | 200 characters |
| Multipart threshold | More than 100 MiB, or `isMultipart` set |
| Single-part URL lifetime | 3,600 seconds |
| Part URL lifetime | 14,400 seconds |
| Session retention | 86,400 seconds; `SCRATCH_TTL` sets the `scratch` context |
| Sessions returned by `GET /uploads` | 50 |
| `metadata` | 50 top-level keys, 32 KiB serialized |
| Registration call timeout | 10 seconds, `ASSET_SERVICE_TIMEOUT` |
| Incomplete multipart uploads in the media-assets bucket | Aborted by bucket lifecycle after 7 days |
| Objects under the `scratch/` prefix of the media-assets bucket | Expire after 1 day |

The bucket lifecycle rule for scratch names the literal prefix `scratch/`, so a different
`SCRATCH_KEY_PREFIX` is not covered by it.

## Related

- [Overview](overview.md)
- [Targets](targets.md)
- [Events](events.md)
- [API](api.md)
- [Assets ingest and registration](../assets/ingest.md)
- [Tenancy](../../concepts/tenancy.md)
