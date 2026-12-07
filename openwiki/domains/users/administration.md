---
type: Domain Topic
title: Users administration
description: How a tenant administrator and a platform operator create, list, change, disable,
  reset and delete users, and the errors each operation returns.
status: draft
owners:
- media-platform
sources:
- id: users-admin-routes
  title: backend/src/users/api/routes/admin_users.py
  resource: ../../../backend/src/users/api/routes/admin_users.py
- id: users-bulk-routes
  title: backend/src/users/api/routes/admin_bulk.py
  resource: ../../../backend/src/users/api/routes/admin_bulk.py
- id: users-access
  title: backend/src/users/api/routes/_access.py
  resource: ../../../backend/src/users/api/routes/_access.py
- id: users-models
  title: backend/src/users/api/models.py
  resource: ../../../backend/src/users/api/models.py
- id: users-services
  title: backend/src/users/domain/services.py
  resource: ../../../backend/src/users/domain/services.py
- id: users-cognito
  title: backend/src/users/infra/cognito_client.py
  resource: ../../../backend/src/users/infra/cognito_client.py
- id: users-repositories
  title: backend/src/users/infra/repositories.py
  resource: ../../../backend/src/users/infra/repositories.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
---

# Users administration

## Overview

The `/users` routes let a tenant administrator manage the members of the administrator's tenant,
and let a platform operator list users across tenants and create a user in any active tenant.
Each operation changes two stores: the Cognito identity and the `users` table. The identity is
the source of truth; the table holds the membership and the list row that mirrors the identity.
The route reference is [API](api.md); the permission each route requires is in
[overview](overview.md#interfaces).

## Rules and behaviour

### Addressing and tenant isolation

- A user is addressed by its Cognito `sub`. Every operation first reads the caller tenant's
  membership row for that id. A missing row answers `NOT_FOUND` before any Cognito call, so an
  email address, an unknown id and a user of another tenant all give the same answer.
- The Cognito lookup reads the user by `sub`. When Cognito has no user with that username, the
  client searches `ListUsers` with a filter on `sub`, so a federated (SSO) user, whose username is
  `{Provider}_{id}`, resolves too. Only a value shaped like a UUID reaches the filter. A lookup
  that fails for any other reason raises `SERVICE_UNAVAILABLE` and never reads as "absent".
- Rename, enable, disable, password reset and delete act on the identity that every tenant of the
  user shares. They run only when the caller's tenant holds the user's sole membership; otherwise
  the route answers `MULTI_TENANT_IDENTITY` and the administrator removes the membership through
  the Tenants API instead.

### Create

1. The caller needs `users:create`. The target tenant is the body's `tenantId` or, when that is
   absent or blank, the tenant of the caller's token. A different tenant needs
   `platform.users:create`; without it the route answers `FORBIDDEN`. When neither names a tenant,
   the route answers `VALIDATION_ERROR`.
2. The stack always configures the tenant config table, so the target tenant must exist and be
   `active` there (a record with no status counts as active): `INVALID_TENANT` when it does not exist, `TENANT_NOT_ACTIVE` when it
   is not active.
3. The service creates the Cognito user with the lower-cased email as the username,
   `email_verified` set, `custom:tenant_id` set, the optional names, and an invitation email. An
   existing email answers `USER_ALREADY_EXISTS`; an exhausted daily email quota of the pool answers
   `EMAIL_QUOTA_EXCEEDED`.
4. The service writes the membership with the requested `role` (default `viewer`, `none` means
   access through teams only) and the full list row, in status `FORCE_CHANGE_PASSWORD`. Teams are
   added afterwards through the Teams API. The membership write is mandatory: when it fails, the
   service deletes the Cognito user it just created and fails the request, so no user exists
   without a tenant. When that deletion also fails, the service logs a critical entry and the user
   needs manual cleanup.
5. The service seeds the profile row with the display name taken from the given and family names,
   or from the part of the email before `@`. A failure here is logged and does not fail the
   request.
6. The service publishes `UserCreated` and answers `201` with `userId`, `email`, `userStatus`,
   `enabled`, `createdAt` and `role`.

### List and read

- `GET /users` lists the members of the caller's tenant from the membership index. The query
  parameters are `pageSize`, `cursor`, `q` and `status`. `q` is a case-insensitive substring match
  over names and email. `status` is `enabled`, `disabled` or `pending`; any other value applies no
  filter. A malformed cursor, or one that names another tenant's index key, answers
  `INVALID_CURSOR`. See [list read model](list-read-model.md).
- `GET /users/global` lists identities from Cognito across every tenant. It needs
  `platform.users:list`. `q` is an email prefix, lower-cased, up to 128 characters; longer text
  answers `INVALID_QUERY`, and text containing a quote or a backslash answers `BAD_REQUEST`. The
  `cursor` is Cognito's pagination token; Cognito rejecting it answers `INVALID_CURSOR`. Each row
  carries `tenantId`, the identity's `custom:tenant_id` attribute, or `null` when empty.
- `GET /users/available-tenants` needs `platform.users:create` and returns `tenantId` and `name`
  of every tenant whose status is `active`, scanning the tenant config table. A failed read
  answers `SERVICE_UNAVAILABLE` instead of an empty list.
- `GET /users/{userId}` returns the live Cognito record of a member: `userId`, `email`,
  `givenName`, `familyName`, `userStatus`, `enabled`, `tenantId`, `createdAt` and `lastModified`.

### Change, enable, disable, reset and delete

- **Rename.** `PATCH /users/{userId}` takes `givenName` and `familyName`; at least one must be
  present. The service updates the Cognito attributes, rewrites the list row, keeping the row's
  own `enabled` and `user_status` when it has them, and publishes `UserUpdated`. The display name
  in the profile row does not change.
- **Enable and disable.** The service calls Cognito, then writes the `enabled` value it just set to
  the list row, then publishes `UserEnabled` or `UserDisabled`. Disabling one's own account
  answers `SELF_TARGET`.
- **Reset password.** A disabled user answers `VALIDATION_ERROR`. When the pool's daily email
  quota is spent, the route answers `EMAIL_QUOTA_EXCEEDED`, including on the invitation re-send. A user in
  `FORCE_CHANGE_PASSWORD` has no password to reset, so the service re-sends the invitation with a
  fresh temporary password and answers `invitationResent: true`. Any other user receives a Cognito
  reset by email, the list row's `user_status` becomes `RESET_REQUIRED`, and the answer is
  `invitationResent: false`. Both paths publish `UserPasswordReset`.
- **Delete.** The caller confirms with `?confirm=true` (`true`, `1` or `yes`) or a JSON body
  `{"confirm": true}`; without either the route answers `INVALID_CONFIRMATION`. Deleting one's own
  account answers `SELF_TARGET`. When Cognito has no record of the identity, only the caller tenant's
  profile partition, membership row and matching active-tenant pointer are removed, and
  `UserDeleted` carries `identity_deleted: false`. Otherwise the service deletes the Cognito user,
  then the user's profile partition in the tenant and every membership and active-tenant row of
  the user, and publishes `UserDeleted` with `identity_deleted: true`. The answer carries
  `deletedRecords`, the number of table rows removed. A Cognito fault other than "user does not
  exist" stops the delete before any row is removed.
- **Event delivery.** A failure to publish an event is logged as a warning and does not fail the
  operation.

### Batch operations

`POST /users/batch/enable`, `/users/batch/disable` and `/users/batch/delete` take `userIds`,
and delete also requires `"confirm": true`. The service processes the ids one at a time with the
same rules as the single routes and answers `200` with `total`, `successful`, `failed` and one
result per id. A failed item carries a reason code, never exception text, because AWS messages
include account identifiers and resource names.

| Reason | Cause |
|---|---|
| `USER_NOT_FOUND` | The user is not a member of the tenant, or the identity is gone. |
| `MULTI_TENANT_IDENTITY` | The user belongs to another tenant too. |
| `SELF_TARGET` | The batch names the caller (disable and delete). |
| `INVALID_STATE` | A validation rule refused the operation. |
| `SERVICE_UNAVAILABLE` | A dependency was unavailable. |
| A Cognito error code | A Cognito call failed with that code. |
| `INTERNAL_ERROR` | An unexpected failure, logged with a stack trace. |

## States and transitions

```mermaid
stateDiagram-v2
    [*] --> Pending : create user
    Pending --> Confirmed : first sign-in
    Pending --> Pending : reset password re-sends the invitation
    Confirmed --> ResetRequired : reset password
    ResetRequired --> Confirmed : person sets a new password
    Pending --> [*] : delete
    Confirmed --> [*] : delete
    ResetRequired --> [*] : delete
```

The diagram shows the Cognito status of a user that the list row mirrors: `Pending` is
`FORCE_CHANGE_PASSWORD`, `ResetRequired` is `RESET_REQUIRED` and `Confirmed` is `CONFIRMED`. A
second, independent flag `enabled` toggles between enabled and disabled through the enable and
disable routes.

| Transition | Trigger | List row update |
|---|---|---|
| Create to `Pending` | `POST /users` | The row is created with status `FORCE_CHANGE_PASSWORD` and no sync stamp. |
| `Pending` to `Confirmed` | The person signs in for the first time. | The next list request re-reads the row and writes `CONFIRMED`. |
| `Confirmed` to `ResetRequired` | `POST /users/{userId}/reset-password` | The row is written with `RESET_REQUIRED`. |
| `ResetRequired` to `Confirmed` | The person completes the reset. | The list re-reads the row once its last sync is older than 300 seconds. |

## Interfaces

- Routes: see [API](api.md), resources `/users`.
- Events: `UserCreated`, `UserUpdated`, `UserDeleted`, `UserEnabled`, `UserDisabled` and
  `UserPasswordReset`; see [events](events.md).
- Records: the membership and profile rows described in [overview](overview.md#data-model).

## Errors

| Code | Status | Condition |
|---|---|---|
| `FORBIDDEN` | 403 | The caller lacks the permission, or asks to create a user in another tenant without platform authority. |
| `UNAUTHORIZED` | 401 | The token carries no tenant. Every `/users` route except `GET /users/global` and `GET /users/available-tenants` requires one. |
| `VALIDATION_ERROR` | 400 | No target tenant is named, a reset targets a disabled user, or the request body fails validation (email shape, name length, a rename with no field, a batch with no ids or more than 100). |
| `INVALID_TENANT` | 400 | The target tenant does not exist. |
| `TENANT_NOT_ACTIVE` | 409 | The target tenant is not active. |
| `USER_ALREADY_EXISTS` | 409 | A user with the email exists. |
| `EMAIL_QUOTA_EXCEEDED` | 429 | The user pool cannot send another email today (create and reset password). |
| `NOT_FOUND` | 404 | The user is not a member of the caller's tenant, or the identity is gone. |
| `MULTI_TENANT_IDENTITY` | 409 | The user belongs to other tenants too. |
| `SELF_TARGET` | 409 | The caller deletes or disables their own account. |
| `INVALID_CONFIRMATION` | 400 | A delete is not confirmed. |
| `INVALID_CURSOR` | 400 | The pagination cursor is malformed or belongs to another tenant. |
| `INVALID_QUERY` | 400 | The global search text exceeds 128 characters. |
| `BAD_REQUEST` | 400 | The global search text contains a quote or a backslash. |
| `SERVICE_UNAVAILABLE` | 503 | Cognito or the tenant config table cannot answer. |

## Limits

| Limit | Value |
|---|---|
| Page size, tenant list | Default 50, maximum 100. A malformed value falls back to the default. |
| Page size, global list | Default 50, maximum 60, the page size of Cognito `ListUsers`. |
| Email address | 5 to 254 characters, shaped like an address. The service lower-cases and trims it. |
| `givenName`, `familyName` | 100 characters each. |
| `tenantId` in a create request | 128 characters. |
| `userIds` in a batch | 1 to 100 ids of 1 to 128 characters from `A-Z`, `a-z`, `0-9`, `_` and `-`. |

## Related

- [Overview](overview.md)
- [List read model](list-read-model.md)
- [Tenant deprovisioning](deprovisioning.md)
- [Events](events.md)
- [Teams](../teams/overview.md)
- [Tenants](../tenants/overview.md)
