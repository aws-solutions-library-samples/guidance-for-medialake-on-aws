---
type: Domain Overview
id: domain-uploads
title: Uploads
description: The Uploads service issues presigned upload URLs, tracks each upload as a session, controls who may upload to which target, and links a landed object back to the asset it became.
status: draft
owners:
- media-platform
resource_refs:
- stack:UploadsServiceStack
sources:
- id: backend-src-uploads
  title: backend/src/uploads
  resource: ../../../backend/src/uploads
- id: uploads-api-handler
  title: backend/src/uploads/api/handler.py
  resource: ../../../backend/src/uploads/api/handler.py
- id: uploads-config
  title: backend/src/uploads/config.py
  resource: ../../../backend/src/uploads/config.py
- id: uploads-contexts
  title: backend/src/uploads/contexts.py
  resource: ../../../backend/src/uploads/contexts.py
- id: uploads-stack
  title: infra/stacks/uploads_service_stack.py
  resource: ../../../infra/stacks/uploads_service_stack.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
- id: uploads-dynamodb
  title: backend/src/uploads/utils/dynamodb.py
  resource: ../../../backend/src/uploads/utils/dynamodb.py
- id: uploads-grants
  title: backend/src/uploads/grants.py
  resource: ../../../backend/src/uploads/grants.py
- id: uploads-aliases
  title: backend/src/uploads/aliases.py
  resource: ../../../backend/src/uploads/aliases.py
- id: uploads-locations
  title: backend/src/uploads/locations.py
  resource: ../../../backend/src/uploads/locations.py
- id: uploads-worker
  title: backend/src/uploads/workers/asset_registered/handler.py
  resource: ../../../backend/src/uploads/workers/asset_registered/handler.py
- id: media-assets-bucket
  title: infra/constructs/domain/mediaconvert_infra.py
  resource: ../../../infra/constructs/domain/mediaconvert_infra.py
---

# Uploads

## Purpose

The Uploads service is how bytes enter Media Lake from a browser or a client. It issues presigned
S3 URLs, so file content never passes through the API, and records each transfer as an upload
session. It decides which bucket and key an object lands at, checks that what landed matches what
was declared, hands a completed upload to the Assets service for registration, and later links
the resulting asset back to the session.

## Responsibilities

The service owns:

- upload sessions: creation, ownership checks, completion, abort and expiry;
- presigned single-part URLs, and signed parts for multipart uploads;
- upload contexts, which fix the destination, accepted types, size ceiling and registrant of an
  upload;
- upload targets: aliases (named destinations that hide their connector), the open, restricted
  and closed access mode of each alias and connector, and the user and team grants behind it;
- each user's recent and favorite upload locations;
- the correlation of an `AssetCreated` event to the upload session that produced the asset, and the
  `UploadRegistered` event that follows.

It does not own:

| Concern | Owner |
|---|---|
| Creating the asset record, duplicate detection and storage roots | [Assets](../assets/overview.md) |
| Connector records, their buckets and prefixes, and the ingest of objects that land in a connector bucket | [Connectors](../connectors/overview.md) |
| Delivering the "upload is ready" notification | [Notifications](../notifications/overview.md) |
| Evaluating roles, permissions and the Cedar policies at the API edge | [Auth](../auth/overview.md) |

## Key concepts

| Term | Meaning |
|---|---|
| Upload session | One record of one transfer, keyed by tenant and upload identifier, with a status and an expiry. |
| Upload context | A server-side policy named `asset`, `scratch`, `shared_media`, `user_media`, `connector` or `alias`. It fixes where the bytes land, which types are accepted, how large the file may be, how long the session lives and who registers the asset. |
| Registrant | The party that turns a landed object into an asset: the Assets service called by Uploads (`core`), the connector that watches the bucket (`connector`), or nobody (`none`). |
| Target | A connector or an alias that an upload is addressed to. |
| Alias | A named destination that resolves on the server to one connector and one folder, with optional type and size limits. A user granted an alias needs no connector permission. |
| Prefix jail | The connector's own prefix. A destination folder must lie inside it. |
| Access mode | `open`, `restricted` or `closed`; decides which callers may upload to a target. |
| Grant | A statement that a user or a team may upload to a restricted target. |
| Location | A target plus a folder; the unit of the recent and favorite lists. |
| Claim | A conditional status change (`pending` to `completing` or `aborting`) that only one of two racing requests wins. |

The session lifecycle is described in [sessions](sessions.md) and the target model in
[targets](targets.md). Tenant isolation follows [tenancy](../../concepts/tenancy.md).

## Architecture

```mermaid
flowchart LR
    client[Browser or client] --> gw[API Gateway]
    gw --> api[Uploads API function]
    api --> sess[(upload-sessions table)]
    api --> alias[(upload-aliases table)]
    api --> s3[(S3 buckets)]
    api --> conn[Connectors API]
    api --> assets[Assets API]
    client -- presigned PUT or part --> s3
    assets --> bus{{Event bus}}
    bus -- AssetCreated --> q[[uploads-asset-registered queue]]
    q --> worker[asset_registered worker]
    worker --> sess
    worker -- UploadRegistered --> bus
    auth[API authorizer] --> alias
```

The diagram shows the client uploading bytes straight to S3 with a presigned request, the Uploads
function holding session state and calling the Connectors and Assets APIs, the worker that
correlates `AssetCreated` back to a session, and the authorizer reading the access rows in the
aliases table.

One Lambda function serves every route under `/uploads`, and one worker function consumes the
correlation queue. A seeding custom resource writes the protected intake alias. See
[architecture](architecture.md).

## Data model

Sessions live in the `upload-sessions` table. Aliases, grants, access rows and location memory
live in the `upload-aliases` table. Every key begins with the tenant, so a record of another
tenant reads as absent.

```mermaid
erDiagram
    UPLOAD_SESSION {
        string partition_key PK "TENANT#{tenantId}#UPLOAD#{uploadId}"
        string sort_key "METADATA"
        string status "pending, completing, completed, aborting, aborted, failed"
        string context "asset, scratch, connector, alias"
        string asset_id "set once registered"
        number ttl "epoch seconds"
    }
    UPLOAD_ALIAS {
        string partition_key PK "TENANT#{tenantId}"
        string sort_key "UPLOAD_ALIAS#{aliasId}"
        string connector_id
        string destination_prefix
    }
    UPLOAD_ACCESS {
        string partition_key PK "TENANT#{tenantId}#UPLOAD_TARGET#{TYPE}#{targetId}"
        string sort_key "ALLOWLIST"
        string upload_access "open, restricted, closed"
    }
    UPLOAD_GRANT {
        string partition_key PK "TENANT#{tenantId}#{USER or TEAM}#{principalId}"
        string sort_key "UPLOAD_GRANT#{TYPE}#{targetId}"
    }
    UPLOAD_LOCATION {
        string partition_key PK "TENANT#{tenantId}#USER#{userId}"
        string sort_key "UPLOAD_LOC#RECENT or UPLOAD_LOC#FAV#{fingerprint}"
    }
    UPLOAD_ALIAS ||--o| UPLOAD_ACCESS : "has access mode"
    UPLOAD_ALIAS ||--o{ UPLOAD_GRANT : "is granted by"
    UPLOAD_ACCESS ||--o{ UPLOAD_GRANT : "lists the principals of"
    UPLOAD_SESSION }o--o| UPLOAD_ALIAS : "is addressed to"
    UPLOAD_LOCATION }o--o| UPLOAD_ALIAS : "points at"
```

The diagram shows the record kinds, that a session may be addressed to an alias, and that
an access row holds the same principals as the grants it mirrors.

| Record | Table | Retention |
|---|---|---|
| Upload session | `upload-sessions`, with the `userId-createdAt-index` index for a user's list | Removed by the DynamoDB time-to-live on `ttl`, set from the context's retention (24 hours by default). |
| Alias | `upload-aliases` | Kept until deleted. |
| Grant | `upload-aliases`, with the `resource-index` index for the principals of a target | Kept until revoked or until its alias is deleted. |
| Access row (`ALLOWLIST`) | `upload-aliases` | Kept until its alias is deleted; a connector's row has no deletion path in this service. |
| Recent and favorite locations | `upload-aliases` | Kept; no expiry. |

Uploaded objects live in S3: in the media-assets bucket for the managed contexts, and in the
connector's own bucket for connector and alias targets. The service stores no object bytes.

The API authorizer reads the access rows to decide on the two targeted presign routes. The
Assets service receives the object as a registration request and is the system of record for the
asset. See [targets](targets.md) for the grant and access records and [sessions](sessions.md)
for the session attributes.

## Interfaces

| Interface | Reference |
|---|---|
| HTTP API, `/uploads` | [API](api.md) |
| Events | [Events](events.md) |
| Upload sessions, contexts and errors | [Sessions](sessions.md) |
| Targets, access modes, grants and locations | [Targets](targets.md) |
| Permissions | `backend/src/auth/custom_authorizer/route_permissions.py` |

Routes require these permissions:

| Permission | Routes |
|---|---|
| `uploads:create` | Presign (generic, connector and alias), sign part, complete, abort, add and remove a favorite location. |
| `uploads:read` | Read one session, read location memory. |
| `uploads:list` | List the caller's sessions, list the targets the caller may upload to. |
| `uploads.aliases:list`, `:create`, `:read`, `:delete` | List, create, read and delete an alias. |
| `uploads.aliases:manage` | Grant or revoke upload access, read or set a target's access mode. |

The two targeted presign routes are also authorized as the Cedar `upload` action on the connector or
alias instance, which applies the target's access mode. Error codes are listed in
[sessions](sessions.md#errors) and [targets](targets.md#errors).

## Configuration

The service reads environment variables set by `UploadsServiceStack`; it has no block in the
deployment configuration of `infra/config/models/yaml_models.py`.

| Setting | Default | Meaning |
|---|---|---|
| `S3_BUCKET` | none, required | Bucket for the managed contexts; the stack sets it to the media-assets bucket. |
| `ASSET_UPLOADS_TABLE` | none, required | The `upload-sessions` table. |
| `UPLOAD_ALIASES_TABLE` | empty | The `upload-aliases` table. When empty, the target list and location reads return empty results and location writes answer `Location memory unavailable`. |
| `PLATFORM_API_BASE_URL` | none | Base URL of the shared API, used for the registration call and for connector lookups. When unset, registration is skipped and connector lookups fail with `CONNECTOR_UPLOADS_UNCONFIGURED`. |
| `SCRATCH_KEY_PREFIX` | `scratch` | Key prefix of the scratch context. |
| `SCRATCH_TTL` | `86400` seconds | Session retention of the scratch context. |
| `SHARED_MEDIA_KEY_PREFIX`, `USER_MEDIA_KEY_PREFIX` | `shared`, `user` | Key prefixes of the generated-media contexts. |
| `ASSET_SERVICE_TIMEOUT` | `10` seconds | Timeout of the registration call. |
| `UPLOADS_SOURCE_SERVICE` | `uploads-service` | Service identity sent as `X-Source-Service` on the registration call to the Assets API. Connector lookups always send `uploads-service`. |

The stack sets `SCRATCH_TTL` and `SCRATCH_KEY_PREFIX` from `UploadsServiceStackProps`, with the
same defaults.

## Dependencies

| Calls | For |
|---|---|
| Assets API, `POST` `/assets` | Registering a completed `asset` upload. |
| Connectors API, `GET` `/connectors` and `GET` `/connectors/{id}` | Resolving a connector's bucket, prefix and upload permission, and listing upload targets. |
| S3 | Presigned requests, multipart creation and completion, `HeadObject`, tags and deletion. |
| DynamoDB | The two tables. |
| EventBridge | Publishing `UploadRegistered` and receiving `AssetCreated`. |

| Called by | For |
|---|---|
| The web application and API clients | Every `/uploads` route. |
| The API authorizer | Reading the access rows of connectors and aliases. |

## Security and tenancy

- Every session, alias, grant, access and location key contains the tenant. A session read with
  another tenant's identifier finds nothing, and an empty tenant raises an error rather than
  addressing a shared partition.
- A session belongs to the user who created it. Read, sign part, complete and abort answer
  `FORBIDDEN` to any other user, including users of the same tenant.
- The client never names a bucket or a key. The service builds the key from the authenticated
  tenant and user, or from the resolved target, and compares the key a client sends to complete
  or to sign a part with the one stored on the session.
- Object keys carry a sanitized file name; characters outside letters, digits, dot, hyphen and
  underscore become underscores.
- The service's Lambda role has S3 object permissions on the media-assets bucket and on every
  bucket in the deployment Region, because connector buckets are created at run time. The
  decision on a connector or alias target is made at the API edge by the access mode and by the prefix jail.
  The role also has data-key permissions on the platform core KMS key.
- The Lambda role may invoke `POST` `/assets` and `GET` `/connectors` on the shared API. The
  authorizer grants the `uploads-service` identity only `assets:create`, `connectors:read` and
  `connectors:list`.
- Both tables use DynamoDB-managed encryption, and point-in-time recovery is on by default.

## Limits

| Limit | Value | Reference |
|---|---|---|
| Largest declared file size | 5 TiB, or an alias's `maxSize` when smaller | [Sessions](sessions.md#limits) |
| File name length | 255 characters; key names are cut to 200 | [Sessions](sessions.md#limits) |
| Multipart threshold | Above 100 MiB, or when `isMultipart` is set | [Sessions](sessions.md#limits) |
| Single-part URL lifetime | 3,600 seconds | [Sessions](sessions.md#limits) |
| Part URL lifetime | 14,400 seconds | [Sessions](sessions.md#limits) |
| Session retention | 86,400 seconds for every context unless `SCRATCH_TTL` changes the scratch context | [Sessions](sessions.md#limits) |
| Sessions returned by a list | 50 | [Sessions](sessions.md#limits) |
| Session `metadata` | 50 top-level keys and 32 KiB serialized | [Sessions](sessions.md#limits) |
| Recent locations per user | 3 | [Targets](targets.md#limits) |
| Alias display name | 1 to 120 characters | [Targets](targets.md#limits) |

## Operations

- The `uploads-asset-registered` queue dead-letters a message after three receives. The alarm
  `{prefix}-{env}-uploads-asset-registered-dlq-depth` fires when the oldest message in the
  dead-letter queue is older than 360 seconds, which means the dead-letter escalator did not store
  it. The alarm `{prefix}-{env}-uploads-asset-registered-dlq-escalated` fires when a message is
  recorded in the failed-message store. Both publish to the platform alarm topic.
- The worker emits the `UploadsCorrelated` metric with each session it links to an asset.
- A session that stays `completing` after an exception during completion expires only through the
  table time-to-live. A completed session whose registration call failed keeps `registrationStatus`
  `pending`, because the service does not retry the call, unless an `AssetCreated` event that
  carries the session identifier arrives from another source; see [sessions](sessions.md#errors).
- The media-assets bucket aborts incomplete multipart uploads after seven days and expires the `scratch/`
  prefix after one day. See [sessions](sessions.md#limits).
- The platform runbooks are in `openwiki/runbooks/runbook-operations.md`.

## Related

- [Sessions](sessions.md)
- [Targets](targets.md)
- [Events](events.md)
- [Architecture](architecture.md)
- [API](api.md)
- [Assets](../assets/overview.md)
- [Connectors](../connectors/overview.md)
- [Notifications](../notifications/overview.md)
- [Tenancy](../../concepts/tenancy.md)
- [Authentication and authorization](../../concepts/authentication-authorization.md)
- [Event-driven architecture](../../concepts/event-driven-architecture.md)
