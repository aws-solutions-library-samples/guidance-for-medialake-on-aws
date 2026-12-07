---
type: Domain Topic
title: Users self-service identity
description: The profile, account, tenant and assistant-context routes the Users service serves under
  /me for the signed-in person, and how it resolves tenant names and team names.
status: draft
owners:
- media-platform
sources:
- id: users-handler
  title: backend/src/users/api/handler.py
  resource: ../../../backend/src/users/api/handler.py
- id: users-me-profile
  title: backend/src/users/api/routes/me_profile.py
  resource: ../../../backend/src/users/api/routes/me_profile.py
- id: users-me-account
  title: backend/src/users/api/routes/me_account.py
  resource: ../../../backend/src/users/api/routes/me_account.py
- id: users-me-tenants
  title: backend/src/users/api/routes/me_tenants.py
  resource: ../../../backend/src/users/api/routes/me_tenants.py
- id: users-me-assistant-context
  title: backend/src/users/api/routes/me_assistant_context.py
  resource: ../../../backend/src/users/api/routes/me_assistant_context.py
- id: users-me-models
  title: backend/src/users/api/me_models.py
  resource: ../../../backend/src/users/api/me_models.py
- id: users-account-facts
  title: backend/src/users/infra/account_facts.py
  resource: ../../../backend/src/users/infra/account_facts.py
- id: users-self-service-repository
  title: backend/src/users/infra/self_service_repository.py
  resource: ../../../backend/src/users/infra/self_service_repository.py
- id: users-tenant-display
  title: backend/src/users/infra/tenant_display_client.py
  resource: ../../../backend/src/users/infra/tenant_display_client.py
- id: users-team-names
  title: backend/src/users/infra/team_names_client.py
  resource: ../../../backend/src/users/infra/team_names_client.py
- id: users-stack
  title: infra/stacks/users_service_stack.py
  resource: ../../../infra/stacks/users_service_stack.py
---

# Users self-service identity

## Overview

The `/me` URL space belongs to two services. The Users function serves the identity routes: the
profile, the account overview, the password change, the tenant list, the active tenant and the
assistant context. The Me function serves the person's preferences, described in
[Me](../me/overview.md). API Gateway routes only the paths listed in
`UsersServiceStack.IDENTITY_ROUTES_ON_ME` to the Users function, and every other path under `/me`
to the Me function. The routes act on the caller and take no user id from the request.

## Rules and behaviour

### Who may call

Before any `/me` route runs, a middleware requires a signed-in person: a principal of type
`user` with a non-empty user id. An API-key or service principal answers `FORBIDDEN`. The one
exception is `GET /me/assistant-context`, which accepts a service principal that carries an acting
service and acts for a user. The routes have no coarse permission at the edge; each is
self-service.

### Profile

```mermaid
sequenceDiagram
    participant C as Client
    participant U as Users API
    participant G as Cognito
    participant T as Tenants display API
    participant M as Teams API
    C->>U: GET /me
    par account facts
        U->>G: AdminGetUser
    and tenant display
        U->>T: GET display record
    and team names
        U->>M: GET teams for the member
    end
    U->>U: read the profile row
    U-->>C: profile
```

The diagram shows `GET /me` running its three outside lookups in parallel while the function reads
the profile row itself.

- `GET /me` returns `userId`, `email`, `displayName`, `avatarUrl`, `memberSince`, `lastLogin`,
  `mfaEnabled`, `tenant`, `groups`, `createdAt` and `updatedAt`. The email comes from Cognito and
  falls back to the token's email. The display name comes from the profile row and falls back to the
  part of the email before `@`. `lastLogin` is always empty, because Cognito records no sign-in time
  on a user.
- A Cognito failure fails the request, because account facts are not invented. The tenant and team
  lookups degrade: a missing tenant record gives no `tenant` object, and a missing team name gives
  the team identifier as the name. The team lookup runs only when the token lists at least one team.
- The team names come from `GET` `/teams` on the shared API with the query parameter `memberId`
  set to the user id, signed as the `users-service` identity, with a 3-second timeout.
- `PATCH /me` sets the display name. The service normalises the name to Unicode NFC form, trims it
  and collapses inner runs of whitespace. The result must have 1 to 64 characters, each a letter, a
  combining mark, a digit, a space, or one of `.` `'` `-` `’`. Control and format characters are
  refused, so a name cannot hide text or reorder what other people see. The route creates the
  profile row when none exists, publishes `ProfileUpdated` and returns `userId`, `displayName` and
  `updatedAt`.

### Account and password

- `GET /me/account` returns `status` (`active` or `disabled`, from Cognito's `Enabled` flag),
  `mfaEnabled`, `mfaType`, `createdAt`, and empty `lastLogin` and `deletionRequest`. A person has
  multi-factor authentication when `UserMFASettingList` is not empty; `mfaType` is the preferred
  factor or the first listed one. When no user pool is configured, the route reports an active
  account without multi-factor authentication.
- `POST /me/account/change-password` takes `currentPassword` and `newPassword`. The new password
  has at least 8 characters and differs from the current one. The service calls Cognito
  `ChangePassword` with the caller's own access token, which Cognito authorizes and checks against
  the current password. After success the service publishes `PasswordChanged`. The route resolves
  the tenant before it calls Cognito, so a request without a tenant fails before any change.

### Tenants

- `GET /me/tenants` lists the caller's active memberships. Each entry has `tenantId`, `name`,
  `role`, `isActive`, `available`, `joinedAt` and `branding`. `isActive` is true for the tenant the
  active-tenant pointer names. `available` is false for a suspended or inactive tenant. A tenant
  whose display record cannot be read counts as available and shows its identifier as the name.
- `GET /me/active-tenant` returns the tenant of the pointer when the person's membership in it is
  active and the tenant is available. When there is no usable pointer and the person has exactly
  one active membership, that tenant is returned. The service does not store this choice. In every
  other case the person is in the lobby and the answer has an empty `tenantId`, so the client shows
  the tenant picker.
- `PUT /me/active-tenant` takes `tenantId`. The person needs an active membership in it
  (`NOT_A_MEMBER`) and the tenant must be available (`TENANT_INACTIVE`). The service writes the
  pointer in one transaction that checks the membership is still active, so a removal or
  suspension that lands after the first read is refused too. It publishes `ActiveTenantChanged` and
  returns the tenant with the person's role and branding. The next token of the person is minted
  for that tenant.

### Tenant display records

The service reads a tenant's name, branding and availability from the Tenants service through
`GET` `/tenants/{tenantId}/display`, and for a list through one batched
`GET` `/tenants/displays` request of up to 50 ids. It does not read the tenant's table. Both calls
are SigV4-signed, carry `X-Source-Service: users-service`, and name a tenant the person belongs to
in `X-Tenant-ID`. Each call has a 3-second timeout. Any failure returns no record, and the caller
shows the tenant identifier.

Each container caches up to 64 records. A found record is served for 300 seconds, and a missing
one for 30 seconds. A failed batch caches nothing.

### Assistant context

`GET /me/assistant-context` is the `get_context` tool of the assistant gateway. It answers who an
assistant acts as, without account metadata: no email, and no Cognito call. The response has:

| Field | Value |
|---|---|
| `id` | The user id, the Cognito `sub`, stable and opaque. |
| `name` | The display name from the profile row, or `null` when the person has not set one. |
| `tenantId`, `tenantName` | The caller's tenant and its display name. |
| `teams` | The identifiers of the caller's teams, sorted. |
| `can` | A summary of the request context's permissions for the families `search`, `assets`, `collections`, `entities`, `pipelines`, `models` and `reviews`. |

In `can`, each family lists the actions of the permissions whose resource part starts with that
family. A sub-resource keeps its name: `assets.comments:write` appears as `comments:write` under
`assets`. A wildcard action, such as `assets:*`, reports `["*"]` for the family. A permission with
resource `*` reports `["*"]` for every family. The route is served by the Users function because
the display name and the tenant display record belong to it.

## Interfaces

- Routes: the `/me` resources in [API](api.md).
- Events: `ProfileUpdated`, `PasswordChanged` and `ActiveTenantChanged`; see [events](events.md).
- Records: the profile, membership and active-tenant rows in [overview](overview.md#data-model).

## Errors

| Code | Status | Condition |
|---|---|---|
| `FORBIDDEN` | 403 | The caller is not a signed-in person. |
| `UNAUTHORIZED` | 401 | The token carries no tenant, or the request has no bearer token on the password change. |
| `VALIDATION_ERROR` | 400 | The request body fails validation, for example a new password shorter than 8 characters or equal to the current one. |
| `INVALID_DISPLAY_NAME` | 400 | The display name is empty, longer than 64 characters or has a refused character. |
| `INVALID_CURRENT_PASSWORD` | 400 | Cognito rejects the current password. |
| `PASSWORD_POLICY_VIOLATION` | 400 | The new password does not meet the pool's password policy. |
| `TOO_MANY_ATTEMPTS` | 429 | Cognito limits the password change attempts. |
| `NOT_A_MEMBER` | 403 | The person has no active membership in the requested tenant. |
| `TENANT_INACTIVE` | 403 | The requested tenant is suspended or inactive. |
| `INTERNAL_ERROR` | 500 | Cognito fails the password change for another reason. |

## Limits

| Limit | Value |
|---|---|
| Display name | 1 to 64 characters after normalisation; the request field accepts at most 256 characters. |
| New password | At least 8 characters. |
| `tenantId` in `PUT /me/active-tenant` | 1 to 50 characters. |
| Tenant display lookup | 3-second timeout, 50 ids per batch, 64 cached records. |
| Team name lookup | 3-second timeout. |

## Related

- [Overview](overview.md)
- [Administration](administration.md)
- [Me](../me/overview.md)
- [Tenants](../tenants/overview.md)
- [Teams](../teams/overview.md)
