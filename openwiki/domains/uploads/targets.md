---
type: Domain Topic
title: Upload targets, access and locations
description: How an upload is addressed to a connector or an alias, how the target's access mode and grants decide who may upload, and how recent and favorite locations are kept.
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
- id: uploads-connector-targets
  title: backend/src/uploads/connector_targets.py
  resource: ../../../backend/src/uploads/connector_targets.py
- id: uploads-aliases
  title: backend/src/uploads/aliases.py
  resource: ../../../backend/src/uploads/aliases.py
- id: uploads-grants
  title: backend/src/uploads/grants.py
  resource: ../../../backend/src/uploads/grants.py
- id: uploads-locations
  title: backend/src/uploads/locations.py
  resource: ../../../backend/src/uploads/locations.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
- id: authorizer-resource-attributes
  title: backend/src/auth/custom_authorizer/resource_attributes.py
  resource: ../../../backend/src/auth/custom_authorizer/resource_attributes.py
- id: authorization-stack
  title: infra/stacks/authorization_stack.py
  resource: ../../../infra/stacks/authorization_stack.py
- id: uploads-stack
  title: infra/stacks/uploads_service_stack.py
  resource: ../../../infra/stacks/uploads_service_stack.py
- id: seed-managed-intake
  title: infra/custom_resources/seed_managed_intake/handler.py
  resource: ../../../infra/custom_resources/seed_managed_intake/handler.py
---

# Upload targets, access and locations

## Overview

Besides the managed contexts, an upload can be addressed to a target: a connector, which owns a
customer bucket and a prefix, or an alias, a named destination that points at one connector
and one folder. A target has an access mode and, when restricted, an allow-list of users and teams.
The service keeps those records, resolves a target to a bucket and key, and remembers each user's
recent and favorite locations.

The two targeted presign routes are authorized twice. The edge checks the `uploads:create`
permission and then the Cedar `upload` action on the connector or alias instance. The handler then
validates the target and the destination on the server.

## Rules and behaviour

### Connector lookup

The service reads a connector through the Connectors API and never reads the connectors table.
It sends a SigV4-signed `GET` to `/connectors/{id}`, or to `/connectors` for the target list, with the
headers `X-Tenant-ID` and `X-Source-Service` (`uploads-service`) and a caller proof inside the signature.
Another tenant's connector and a deleted connector both answer 404, so they read as
`CONNECTOR_NOT_FOUND`. The lookup times out after 5 seconds.

| Condition | Code |
|---|---|
| Connectors API answers 404, or the record has status `deleted` | `CONNECTOR_NOT_FOUND` |
| API not configured, unreachable, or answers anything other than 200 or 404 | `CONNECTOR_UPLOADS_UNCONFIGURED` |
| The record's `config.uploadPermission` setting is not `read_write` (a missing value counts as `read_only`) | `CONNECTOR_NOT_WRITABLE` |
| Record has no `bucketName` | `CONNECTOR_MISCONFIGURED` |

The lookup returns the bucket, the connector's `prefix` and the bucket's region. The presigned
request is signed against the bucket's regional endpoint, and a connector record without a region falls
back to the managed bucket's region.

### Destination folder and prefix jail

A destination folder is normalized and checked against the connector's prefix, called the jail.

- A control character, including NUL, is refused with `INVALID_DESTINATION`.
- Leading slashes are removed, repeated slashes collapse, and a trailing slash is added.
- A `.` or `..` segment is refused with `INVALID_DESTINATION`.
- An empty folder resolves to the jail itself.
- A folder that does not start with the jail is refused with `DESTINATION_OUTSIDE_PREFIX`.

The object key is the destination followed by the sanitized file name. No generated folder is
inserted, and an upload of a name that already exists at that key replaces the object.

On the connector route, the caller chooses the folder with `destinationPrefix`. On the alias
route, the alias's stored folder is used and `destinationPrefix` in the body is ignored.

### Aliases

An alias stores `aliasId`, `connectorId`, `destinationPrefix`, `displayName`, `allowedTypes`,
`createdAt` and, optionally, `maxSize`, `createdBy` and `system`.

- **Create.** Requires `uploads.aliases:create`. The connector must resolve and be writable, and the
  destination must lie inside its jail. The display name has 1 to 120 characters, `maxSize` must be
  greater than zero when given, and `allowedTypes` is a list of MIME prefixes. The response carries
  `aliasId`, `displayName` and `destinationPrefix`.
- **Read and list.** A tenant's aliases come from one partition query. The list returns
  `aliasId`, `displayName`, `connectorId`, `destinationPrefix` and `allowedTypes`; reading one alias
  also returns `maxSize`.
- **Presign.** The alias is read first, and a missing alias answers `NOT_FOUND`. When
  `allowedTypes` is set, a trailing `*` on each entry is removed and the file is checked against those
  prefixes and the alias's `maxSize` (or 5 TiB). When it is empty, the file is checked as an `asset`
  upload and then against `maxSize`; a larger file answers `INVALID_FILE_SIZE`. The connector is then
  resolved from the alias.
- **Delete.** A missing alias answers `NOT_FOUND`. An alias with `system` set answers
  `SYSTEM_ALIAS_PROTECTED` before anything changes. Otherwise the service revokes every grant of the
  alias, deletes the alias, then deletes its access row, so that a deleted alias is never an
  authorizable target.

A custom resource seeds one protected alias, named `Media Lake intake`, for the `default` tenant. It
points at the managed intake connector and the folder `shared/{tenantId}/uploads/`. The seed writes
it only while the row is still seed-owned, and the alias carries no access row, so it is open.

### Access modes

Each connector and alias has one of three modes, stored as `uploadAccess` on the target's access
row. A target without a row, or a row without a mode, is `open`.

| Mode | Who may upload |
|---|---|
| `open` | Every caller who holds `uploads:create`. |
| `restricted` | Only the users and teams on the target's allow-lists, among callers who hold `uploads:create`. |
| `closed` | Nobody, platform operators included. |

The mode is enforced in two places that read the same row:

- the API authorizer evaluates the Cedar `upload` action for the connector and alias presign
  routes; an unknown stored mode denies the request;
- `GET /uploads/targets` lists a target only when the caller may upload to it, so a target
  that the caller sees is a target the caller may use. No role bypasses a closed target.

The managed contexts of `POST /uploads/presigned-url` have no target and no access mode.

`GET /uploads/targets/{targetType}/{targetId}/access` returns `mode`, `users` and `teams`. `PUT`
on the same path takes `mode` and returns it. Both require `uploads.aliases:manage` and the target
to exist: an unknown `targetType` answers `VALIDATION_ERROR`, a missing alias answers `NOT_FOUND`, and a
connector goes through the lookup above.

### Grants

A grant names a user or a team (`principalType` `user` or `team`) and a target. The service stores
each grant as one item and keeps a second copy current:

- the grant item is keyed by principal, which answers "what may this principal upload to", and is
  indexed by target, which answers "who may upload to this target";
- the allow-list sets `uploadAllowedUsers` and `uploadAllowedTeams` on the target's access row, which
  the authorizer reads.

A grant adds the principal to the allow-list with an atomic set addition, so concurrent
changes converge. A revoke removes the principal from the allow-list first and then deletes the
grant item, so that a failure between the two steps leaves the principal already denied.
Granting checks that the target exists in the caller's tenant; revoking does not. Both are
idempotent. An unknown `targetType` or `principalType` answers `VALIDATION_ERROR`.

### Target list

`GET /uploads/targets` returns the aliases of the tenant and the writable connectors of the tenant
whose mode admits the caller: `open`; `restricted` with the caller's user identifier on the user
list or one of the caller's teams on the team list; never `closed`. Each entry has `type`, `id` and
`displayName`, and an alias also has `allowedTypes`. The connector list follows `nextCursor` for at
most 10 pages of 100, and an unreachable Connectors API yields the connectors read so far.

### Location memory

A location is `targetType`, `targetId` and `folder`. The service keeps two lists for each user and
tenant.

- **Recent.** Every connector or alias presign records the location of the object's folder as the
  most recent one. The list is deduplicated and holds the latest 3. Recording is best effort; a
  failure is logged and never fails the upload.
- **Favorites.** `POST` and `DELETE` on `/uploads/locations/favorites` add and remove a favorite,
  keyed by a fingerprint of the target type, target and folder. Both are idempotent. A folder is
  normalized without leading slashes and with one trailing slash. `targetType` is not validated, and
  there is no cap on the number of favorites.

`GET /uploads/locations` returns `recent` and `favorites`.

## States and transitions

The access mode is the only target state. Aliases have no other lifecycle states: an alias exists
until it is deleted.

```mermaid
stateDiagram-v2
    [*] --> open: no access row
    open --> restricted: PUT mode restricted
    open --> closed: PUT mode closed
    restricted --> open: PUT mode open
    restricted --> closed: PUT mode closed
    closed --> open: PUT mode open
    closed --> restricted: PUT mode restricted
```

The diagram shows that a target starts open and that an administrator can set any mode from any
other mode. Changing the mode keeps the grants; they apply while the mode is `restricted`.


## Interfaces

| Route | Permission | Purpose |
|---|---|---|
| `POST /uploads/connectors/{connectorId}/presigned-url` | `uploads:create` and the `upload` action on the connector | Presign into a connector bucket. |
| `POST /uploads/aliases/{aliasId}/presigned-url` | `uploads:create` and the `upload` action on the alias | Presign through an alias. |
| `GET /uploads/targets` | `uploads:list` | List the targets the caller may use. |
| `GET /uploads/aliases`, `POST /uploads/aliases` | `uploads.aliases:list`, `uploads.aliases:create` | List and create aliases. |
| `GET /uploads/aliases/{aliasId}`, `DELETE /uploads/aliases/{aliasId}` | `uploads.aliases:read`, `uploads.aliases:delete` | Read and delete an alias. |
| `GET /uploads/targets/{targetType}/{targetId}/access`, `PUT` on the same path | `uploads.aliases:manage` | Read and set the access mode. |
| `POST /uploads/targets/{targetType}/{targetId}/grants`, `DELETE` on the same path | `uploads.aliases:manage` | Grant and revoke a user or team. |
| `GET /uploads/locations` | `uploads:read` | Read recent and favorite locations. |
| `POST /uploads/locations/favorites`, `DELETE` on the same path | `uploads:create` | Add and remove a favorite. |

The request and response shapes are in [API](api.md). Sessions created by these routes record
`targetType`, `targetId` and the bucket and region, so completion, part signing and abort act on the
same bucket. See [sessions](sessions.md).

## Errors

| Code | Status | Condition |
|---|---|---|
| `CONNECTOR_NOT_FOUND` | 404 | The connector is absent, deleted or belongs to another tenant. |
| `CONNECTOR_NOT_WRITABLE` | 403 | The connector's `uploadPermission` setting is not `read_write`. |
| `CONNECTOR_UPLOADS_UNCONFIGURED` | 503 | The Connectors API is not configured, is unreachable or refused the service. |
| `CONNECTOR_MISCONFIGURED` | 500 | The connector record has no bucket. |
| `INVALID_DESTINATION` | 400 | The folder contains a control character or a `.` or `..` segment. |
| `DESTINATION_OUTSIDE_PREFIX` | 400 | The folder is not inside the connector's prefix. |
| `NOT_FOUND` | 404 | The alias does not exist in the caller's tenant. |
| `SYSTEM_ALIAS_PROTECTED` | 409 | The alias is provisioned by the platform and cannot be deleted. |
| `VALIDATION_ERROR` | 400 | A body field is invalid, the access mode is not one of the three, or the target type or principal type is unknown. |
| `INVALID_FILE_TYPE`, `INVALID_FILE_SIZE` | 400 | The file fails the alias's type or size limits. |

When the Connectors API answers 401 or 403, the service logs an error naming the
`SERVICE#uploads-service` registry item, because the cause is a deployment problem and the caller
sees only `CONNECTOR_UPLOADS_UNCONFIGURED`.

An alias whose connector is deleted stays in the table, and an upload through it answers
`CONNECTOR_NOT_FOUND`. The service has no consumer of connector lifecycle events.

## Limits

| Limit | Value |
|---|---|
| Alias display name | 1 to 120 characters |
| Alias `maxSize` | Greater than zero when set |
| Recent locations per user | 3 |
| Connectors API lookup timeout | 5 seconds |
| Connector pages in the target list | At most 10 pages of 100 |
| Keys per batch read of access rows | 100 |

## Related

- [Overview](overview.md)
- [Sessions](sessions.md)
- [API](api.md)
- [Connectors](../connectors/overview.md)
- [Authentication and authorization](../../concepts/authentication-authorization.md)
- [Tenancy](../../concepts/tenancy.md)
