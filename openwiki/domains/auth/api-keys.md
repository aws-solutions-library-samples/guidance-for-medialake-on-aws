---
type: Domain Topic
title: Auth API keys
description: How the Auth service issues, lists, rotates and revokes tenant API keys, and how the authorizer validates one.
status: draft
owners:
- media-platform
sources:
- id: api-handler
  title: backend/src/auth/api/handler.py
  resource: ../../../backend/src/auth/api/handler.py
- id: api-routes
  title: backend/src/auth/api/routes
  resource: ../../../backend/src/auth/api/routes
- id: api-keys-service
  title: backend/src/auth/api/domain/services.py
  resource: ../../../backend/src/auth/api/domain/services.py
- id: api-keys-models
  title: backend/src/auth/api/domain/models.py
  resource: ../../../backend/src/auth/api/domain/models.py
- id: api-keys-events
  title: backend/src/auth/api/domain/events.py
  resource: ../../../backend/src/auth/api/domain/events.py
- id: api-keys-repository
  title: backend/src/auth/api/infra/repositories.py
  resource: ../../../backend/src/auth/api/infra/repositories.py
- id: api-keys-requests
  title: backend/src/auth/api/models.py
  resource: ../../../backend/src/auth/api/models.py
- id: api-keys-serializers
  title: backend/src/auth/api/serializers.py
  resource: ../../../backend/src/auth/api/serializers.py
- id: api-key-strategy
  title: backend/src/auth/custom_authorizer/strategies/api_key_strategy.py
  resource: ../../../backend/src/auth/custom_authorizer/strategies/api_key_strategy.py
- id: auth-api-service-stack
  title: infra/stacks/auth_api_service_stack.py
  resource: ../../../infra/stacks/auth_api_service_stack.py
---

# Auth API keys

## Overview

An API key lets a script or an external system call the Media Lake API without a person signing in.
A key belongs to one tenant, carries a list of permissions and optionally narrows the resources,
source addresses and request rate that it may use. A tenant user with the right permission creates
the key and receives the secret once. The service stores only an HMAC-SHA256 hash of the secret.
The caller presents the key in the `Authorization: ApiKey <key>` header, and the custom authorizer
resolves it to a principal of type `api_key`.

Five routes under `/auth/api-keys` run in one function, `AuthApiKeysFn`, from
`backend/src/auth/api`. The authorizer validates keys in `strategies/api_key_strategy.py`.

## Rules and behaviour

### Creating a key

- The tenant and the creating user come from the request context. A body cannot name a tenant.
- The service validates the body in this order: name, expiry, actions, delegation, rate limit.
  Unknown body fields are rejected.
- The secret is `ml_live_` or `ml_test_` followed by 32 random bytes encoded as URL-safe text. The
  prefix is `ml_live_` when the function's `ENVIRONMENT` is `prod` or `production`, and `ml_test_`
  otherwise.
- The service hashes the secret with HMAC-SHA256 and stores the hex digest. The HMAC key is the
  Secrets Manager secret named by `API_KEY_HMAC_SECRET_ARN`, fetched at call time. The authorizer
  uses the same secret, so both sides compute the same digest. When the variable is unset, issuance
  raises a runtime error. The authorizer denies every API-key request when it cannot read the secret.
- `keyPrefix` is the first 12 characters of the secret. It is returned on every read so a person
  can recognise a key.
- A key without a `rateLimit` receives `{"requestsPerMinute": 100}`.
- The response status is 201. The body is the key's metadata plus `apiKey`, the plaintext secret,
  and `meta.warning`: `Store this key securely. It will not be shown again.`
- The service publishes `ApiKeyCreated` after the write. See [events](events.md).

### Delegation ceiling

A caller can create or rotate a key only when each permission in the key's `allowedActions` is
granted by the caller's own permissions, using the same matcher as the authorizer. The platform
carve-out applies, so a tenant `*:*` cannot delegate a `platform.*` scope. A request context without
permissions grants nothing, so the check fails. Rotation applies the check to the old key's actions.

### Reading and listing keys

- `GET /auth/api-keys` queries the tenant's `TenantIndex` partition and never scans the table.
  `pageSize` defaults to 20 and must be an integer from 1 to 100. `cursor` is an opaque
  base64 value. A cursor that cannot be decoded is ignored, which returns the first page.
- `GET /auth/api-keys/{keyId}` reads one key by tenant and key id. A key of another tenant reads as
  absent.
- Responses carry metadata only: `keyId`, `name`, `keyPrefix`, `status`, `expiresAt`,
  `allowedActions`, `allowedResources`, `allowedIps`, `rateLimit`, `createdBy`, `createdAt` and
  `usageCount`, plus `lastUsedAt`, `rotatedTo` and `graceExpiresAt` when set. The hash and the
  tenant id are never returned.
- Nothing updates `usageCount` and `lastUsedAt` after creation. The authorizer holds read-only
  access to the `api-keys` table, and the function writes only on create, revoke and rotate.

### Revoking a key

`DELETE /auth/api-keys/{keyId}` sets `status` to `revoked` and answers 204. Revocation is permanent.
The authorizer rejects the key on its next request, because API Gateway does not cache authorizer
results. The service publishes `ApiKeyRevoked` on every call, so revoking a key that is already
revoked publishes the event again.

### Rotating a key

- `POST /auth/api-keys/{keyId}/rotate` issues a new key with a new secret. The new key inherits the
  name, expiry, actions, resource scopes, IP allowlist and rate limit of the old key. Its
  `createdBy` is the caller.
- The body is optional. `graceHours` is an integer from 0 to 168 and defaults to 24.
- The old key receives `rotatedTo` (the new key id) and `graceExpiresAt` (the rotation time plus the grace
  hours). Its stored `status` stays `active`. The authorizer denies the old key once
  `graceExpiresAt` has passed, so a `graceHours` of 0 ends the old key at once. No background job
  changes the old key's status.
- The service refuses to rotate a key whose stored status is not `active`. It does not check
  `graceExpiresAt` or `expiresAt`, so a key inside or past its grace window, or past its expiry, can
  be rotated again.
- The service publishes `ApiKeyRotated` with the new key id and `rotated_from`.

### Validating a key at request time

The authorizer applies these checks in order and denies on the first failure. A failure of steps 1
to 7 is an HTTP 401 with an `INVALID_API_KEY` error in the log. A request over the key's
`requestsPerMinute` (step 8) is an HTTP 403 with `RATE_LIMITED`; see
[authorizer](authorizer.md#rate-limiting).

1. The `Authorization` header has the scheme `ApiKey`. The `x-api-key` header is not read.
2. The key starts with `ml_live_` or `ml_test_`.
3. The authorizer computes the HMAC digest and queries `HashIndex` for `HASH#{digest}` with a limit
   of one item. A missing table name, a missing secret ARN, a Secrets Manager fault or a DynamoDB
   fault denies the request. The HMAC key is cached in the container for 300 seconds.
4. `status` is `active`.
5. `expiresAt` is in the future. A missing or unparseable value counts as expired.
6. `graceExpiresAt`, when present, has not passed. An unparseable value counts as passed.
7. When `allowedIps` is not empty, the request has a source IP and it matches an entry. An entry is
   an address or a CIDR range. A missing source IP, an unparseable address or no match denies.
8. The request is within the key's `requestsPerMinute`, when metering is enabled. See
   [authorizer](authorizer.md#rate-limiting).

The principal has type `api_key`, the key id as its identifier, the key's tenant and
`allowedActions` as its permissions. The authorizer then applies the key's resource scope. A path
is allowed when `allowedResources` is empty or when any entry matches the request path without its
leading and trailing slashes. `*` matches any characters, including `/`. Every other character
matches literally. A non-empty list is authoritative, so a request that matches no entry is denied
with HTTP 403. The route's permission check follows, with `allowedActions` as the granted set.

## States and transitions

```mermaid
stateDiagram-v2
    [*] --> Active : create, or rotate (new key)
    Active --> Rotating : rotate (old key stamped)
    Rotating --> Superseded : grace window ends
    Active --> Expired : expiresAt passes
    Rotating --> Expired : expiresAt passes
    Active --> Revoked : revoke
    Rotating --> Revoked : revoke
    Superseded --> Revoked : revoke
    Expired --> Revoked : revoke
    Revoked --> [*]
```

The diagram shows the effective states of a key. The stored `status` is `active` or `revoked`;
Rotating, Superseded and Expired are derived by the authorizer from `graceExpiresAt` and `expiresAt`.

| State | Stored `status` | Authorizer result |
|---|---|---|
| Active | `active` | Accepts the key. |
| Rotating | `active`, `graceExpiresAt` in the future | Accepts the key. |
| Superseded | `active`, `graceExpiresAt` passed | Denies the key. |
| Expired | `active`, `expiresAt` passed | Denies the key. |
| Revoked | `revoked` | Denies the key. |

## Interfaces

| Method and path | Permission | Success | Notes |
|---|---|---|---|
| `POST /auth/api-keys` | `auth.apikeys:create` | 201 | Body `CreateApiKeyRequest`. Returns the secret once. |
| `GET /auth/api-keys` | `auth.apikeys:list` | 200 | Query `cursor`, `pageSize`. Returns `data.items` and `data.pagination`. |
| `GET /auth/api-keys/{keyId}` | `auth.apikeys:read` | 200 | Metadata only. |
| `DELETE /auth/api-keys/{keyId}` | `auth.apikeys:delete` | 204 | Permanent. |
| `POST /auth/api-keys/{keyId}/rotate` | `auth.apikeys:update` | 201 | Optional body `RotateApiKeyRequest`. Returns the new secret once. |

`CreateApiKeyRequest` fields, in camelCase on the wire:

| Field | Required | Rule |
|---|---|---|
| `name` | Yes | 3 to 100 characters. |
| `expiresAt` | Yes | ISO-8601 timestamp, later than the request, at most 365 days ahead. A timestamp without an offset is read as UTC. |
| `allowedActions` | Yes | At least one entry. Each entry has a `:`, such as `assets:read`. |
| `allowedResources` | No | Path patterns such as `assets/*`. Empty means no narrowing. |
| `allowedIps` | No | Addresses or CIDR ranges. Empty means no restriction. |
| `rateLimit` | No | `{"requestsPerMinute": n}` with `n` an integer from 1 to 60,000. |

The request and response examples are in [API](api.md). The service publishes the events described
in [events](events.md).

## Errors

| Code | Status | Condition |
|---|---|---|
| `VALIDATION_ERROR` | 400 | `expiresAt` is not an ISO-8601 timestamp, is not in the future, or is more than 365 days ahead. An `allowedActions` entry has no `:`. `rateLimit` lacks `requestsPerMinute` or holds a value outside 1 to 60,000. `pageSize` is not an integer from 1 to 100. A rotation targets a key whose stored status is not `active`. |
| `FORBIDDEN` | 403 | A permission in `allowedActions` is not held by the caller. |
| `NOT_FOUND` | 404 | The key id does not exist in the caller's tenant. |
| Request body error | 400 | Request parsing rejects the body: a missing required field, a field of the wrong type, an unknown field, a `name` outside 3 to 100 characters, an empty `allowedActions`, a `rateLimit` value that is not an integer, or a `graceHours` outside 0 to 168. The message names the field. |

A caller without the route's permission is denied by the authorizer before the function runs.

## Limits

| Limit | Value |
|---|---|
| Name length | 3 to 100 characters |
| Lifetime | At most 365 days from the request |
| Grace window | 0 to 168 hours, 24 by default |
| `requestsPerMinute` | 1 to 60,000, 100 by default |
| Page size | 1 to 100, 20 by default |
| Secret entropy | 32 random bytes |
| HMAC key cache in the authorizer | 300 seconds |

## Related

- [Authorizer](authorizer.md)
- [Authentication strategies](strategies.md)
- [Events](events.md)
- [API](api.md)
- [Overview](overview.md)
