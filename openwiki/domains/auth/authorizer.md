---
type: Domain Topic
title: Auth authorizer
description: How the custom authorizer turns an authenticated principal into an allow or deny decision, an authorizer context and an audit record.
status: draft
owners:
- media-platform
sources:
- id: authorizer-handler
  title: backend/src/auth/custom_authorizer/handler.py
  resource: ../../../backend/src/auth/custom_authorizer/handler.py
- id: authorizer-route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
- id: authorizer-permissions
  title: backend/src/auth/custom_authorizer/permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/permissions.py
- id: authorizer-avp-client
  title: backend/src/auth/custom_authorizer/avp_client.py
  resource: ../../../backend/src/auth/custom_authorizer/avp_client.py
- id: authorizer-resource-attributes
  title: backend/src/auth/custom_authorizer/resource_attributes.py
  resource: ../../../backend/src/auth/custom_authorizer/resource_attributes.py
- id: authorizer-grants-resolver
  title: backend/src/auth/custom_authorizer/grants_resolver.py
  resource: ../../../backend/src/auth/custom_authorizer/grants_resolver.py
- id: authorizer-policy-generator
  title: backend/src/auth/custom_authorizer/policy_generator.py
  resource: ../../../backend/src/auth/custom_authorizer/policy_generator.py
- id: authorizer-models
  title: backend/src/auth/custom_authorizer/models.py
  resource: ../../../backend/src/auth/custom_authorizer/models.py
- id: authorizer-rate-limiter
  title: backend/src/auth/custom_authorizer/rate_limiter.py
  resource: ../../../backend/src/auth/custom_authorizer/rate_limiter.py
- id: authorizer-severity-policy
  title: backend/src/auth/custom_authorizer/severity_policy.py
  resource: ../../../backend/src/auth/custom_authorizer/severity_policy.py
- id: authorizer-audit-emitter
  title: backend/src/auth/custom_authorizer/audit_emitter.py
  resource: ../../../backend/src/auth/custom_authorizer/audit_emitter.py
- id: authorizer-resilience
  title: backend/src/auth/custom_authorizer/resilience.py
  resource: ../../../backend/src/auth/custom_authorizer/resilience.py
- id: authorizer-cache
  title: backend/src/auth/custom_authorizer/cache
  resource: ../../../backend/src/auth/custom_authorizer/cache
- id: authorization-stack
  title: infra/stacks/authorization_stack.py
  resource: ../../../infra/stacks/authorization_stack.py
- id: api-stack
  title: infra/stacks/api_stack.py
  resource: ../../../infra/stacks/api_stack.py
---

# Auth authorizer

## Overview

The custom authorizer is the REQUEST authorizer of the shared REST API. API Gateway invokes it once
for every request, with the headers, the method and the path. The authorizer authenticates the
caller (see [strategies](strategies.md)), decides whether the principal may use the route, and
answers with an IAM policy and a context that the receiving function reads. It publishes an audit
event for the decision.

```mermaid
sequenceDiagram
    participant C as Caller
    participant G as API Gateway
    participant A as Authorizer
    participant S as DynamoDB and Secrets Manager
    participant V as Verified Permissions
    participant B as Event bus
    C->>G: Request with Authorization header
    G->>A: Method ARN and headers
    A->>S: Credential and identity lookups
    A->>A: Route permission check
    A->>S: Resource attributes, member role, grants
    A->>V: IsAuthorized
    A-->>B: AuthorizationDecision
    A-->>G: Policy and context
    G->>C: Service response, or 401, 403 or 503
```

The diagram shows one request: the authorizer authenticates against the stores, checks the route,
resolves the resource and the grants, asks Cedar, audits the decision and returns the policy to
API Gateway.

API Gateway does not cache authorizer results (`authorizer_result_ttl_in_seconds` is `0`), and
`ApiStack` refuses to synthesize with any other value. Every request therefore runs every check,
including revocation, IP allowlists and resource scopes.

## Rules and behaviour

### Decision order

The authorizer runs these steps for each request and stops at the first failure.

1. Parse the event and lower-case the header names.
2. Decide whether the route admits a token without a tenant (`is_tenantless_route`).
3. Authenticate with the first strategy that accepts the headers.
4. Start from a Deny decision. A permit needs an affirmative reason.
5. For an API-key principal, apply the key's resource scope.
6. Look up the route's required permission and check it.
7. When Cedar is enabled, ask Verified Permissions.
8. On a permit, read the member role and the metadata grants.
9. Build the policy and the context, audit the decision and return.

### Route permissions

`ROUTE_PERMISSIONS` in `route_permissions.py` maps `(method, path pattern)` to a permission, or to
`None` for a route that needs only an authenticated caller. The path has no leading slash and no
stage.
`*` matches exactly one path segment.

- A literal entry matches first. Otherwise the authorizer compares the path with every pattern of
  the same method and segment count, and takes the pattern with the fewest `*` segments, then the
  one whose leftmost segments are literal.
- A path that matches no entry is denied with HTTP 403 and `Unmapped route`, even when Cedar is on.
- A permission-less entry (`None`) admits any authenticated caller. These entries are the
  self-service `/me` and notification routes, the onboarding and system configuration routes listed
  as `None`, the media access and signing routes, and the invitation-accept route. The receiving service holds the real check.
- A capability entry requires the principal's permissions to grant the permission. This applies to
  users, services and API keys alike. A service with no configured permissions is denied.

### Permission matching

`permission_granted(granted, required)` is the single matcher. A granted scope `resource:action`
satisfies `required` when:

- its action equals the required action or is `*`; and
- its resource is `*`, equals the required resource, or ends in `.*` with the required resource
  equal to the prefix or starting with `prefix.`.

A granted resource of `*` never satisfies a required resource that is `platform` or starts with
`platform.`. Platform scopes need an explicit grant such as `platform.*:*`. The permission catalog
in `permissions.py` is a byte-identical copy of the shared-utilities catalog, because the
authorizer is a standalone bundle that cannot load the shared layer.

### Tenantless routes

`TENANTLESS_ROUTES` lists four routes: `POST invitations/accept`, `GET me/tenants`,
`GET me/active-tenant` and `PUT me/active-tenant`. Each is also a permission-less route. The
authorizer passes `allow_missing_tenant` to the strategy before authentication. On these routes
only, a JWT without `custom:tenant_id` is admitted with an empty tenant. The authorizer sets the
context field `tenantlessRoute` to `true` only when the principal's tenant is empty on such a route.

### Cedar evaluation

When `ENABLE_AVP_AUTHORIZATION` is `true` (the deployed value), the authorizer asks Verified
Permissions after the route check. The policy store validates in `STRICT` mode.

- **Action and resource.** For a self-profile route (every `/me` route, notification routes without
  a permission, and the tenantless routes) the resource is `MediaLake::UserProfile` with the
  principal's id, and the action is `read` for GET and `update` for every other method. For a
  declared route the entity, the instance id and the action come from `ROUTE_AUTH_SPECS`. The two
  declared routes are the presigned-URL routes for upload connectors and upload aliases, which
  use the `upload` action. For every other route the resource type is the first path segment and
  the id is the rest of the path, or `*`. The action follows the method: GET `read`, POST
  `create`, PUT and PATCH `update`, DELETE `delete`, anything else `execute`.
- **Entity types.** A map converts route nouns to schema types, for example `assets` to
  `MediaLake::Asset`, `entity-views` to `MediaLake::EntityView` and `uploadalias` to
  `MediaLake::UploadAlias`. An unmapped noun becomes `MediaLake::` plus its PascalCased
  alphanumeric parts. The principal entity is `MediaLake::` plus the capitalised principal type.
- **Principal.** Attributes `tenant_id` and `platform_operator` (true when the permissions include
  `platform.*:*`). The principal's teams are its parent `MediaLake::Group` entities, each with the
  tenant.
- **Resource.** Attributes `tenant_id` (the resolved tenant, else the principal's), and when
  resolved `owner`, `owner_team`, `shared_with_users`, `shared_with_teams`, `upload_access`,
  `upload_allowed_users` and `upload_allowed_teams`. A `UserProfile` also carries `user_id`.
- **Policies.** The store holds eight policies: `TenantIsolationPolicyV2` (the only forbid: the
  principal and resource tenants differ), `OwnerFullAccessPolicyV2`, `OwnerTeamFullAccessPolicy`,
  `SharedResourceAccessPolicy`, `SelfAccessPolicyV2`, `PlatformOperatorFullAccessPolicy`,
  `TenantMemberGeneralAccessPolicy` (same-tenant members, except for `upload`) and
  `UploadTargetAccessPolicy` (the `upload` action by the target's `open`, `restricted` or
  `closed` mode).
- **Result.** A deny, an AVP error, an unset `AVP_POLICY_STORE_ID` or an unexpected exception is a
  Deny. The route's permission check has already run, so Cedar narrows a decision and never
  widens it.

### Resource attributes

Before Cedar, a resolver reads the real tenant and owner of the resource from its table.

- **Types.** `assets` and `asset` (`ASSETS_TABLE_NAME`, key `TENANT#{t}#ASSET#{id}` / `META#CORE`,
  no owner), `pipelines` and `pipeline` (key `TENANT#{t}` / `PIPELINE#{id}`, owner `owner_id`) and
  `collections` and `collection` (key `TENANT#{t}#COLLECTION#{id}` / `META#CORE`, owner `owner_id`,
  team owner and the two sharing lists). Declared upload entities read the `ALLOWLIST` row of the
  target (`TENANT#{t}#UPLOAD_TARGET#{CONNECTOR|ALIAS}#{id}`). A target with no row is `open`.
- **No fetch.** A route with no id (`*`), a route noun without a spec, or a first segment that
  is a literal sub-collection such as `executions` or `resolve`, skips the read and goes to Cedar.
- **Fail closed.** A timeout, an open circuit breaker, a missing row, any other read error, a row
  without a tenant, an unset table variable or an unknown upload mode denies the request with HTTP
  403 and a reason. The resolver never falls back to the claim tenant.
- **Read.** A consistent `GetItem` with a 0.3-second connect timeout, a 0.8-second read timeout and
  no retries. A circuit breaker opens after 5 failures, rests 15 seconds and then admits 5 trial
  calls.
- **Cache.** A successful result is cached in memory (1,000 entries, 300 seconds) and in the `auth`
  table under `RATTR#…` (3,600 seconds). A changed owner takes up to an hour to show when the row
  is cached in DynamoDB, and the Cedar decision cache key includes the resolved tenant and owner.

### Decision cache

The Cedar client keeps an in-memory cache of 1,000 decisions for 300 seconds. The key is
`auth:v2:{tenant}:{principalType}:{principalId}:{action}:{resourceType}:{resourceId}`, plus a
fingerprint of the resolved tenant and owner only. A change to `owner_team`, `shared_with_*` or the
upload allow-lists does not change the key, so a cached decision can stay stale for up to 300
seconds after the attribute cache holds the new values. A decision with errors is not cached. The DynamoDB
decision cache is off unless `ENABLE_L4_DECISION_CACHE` is `true`.

### Member role and metadata grants

On a permit the authorizer reads the member's role for a user and for the human behind a gateway
call: `GetItem` on the Users table, key `USER#{id}` / `MEMBERSHIP#TENANT#{tenant}`, active status
only, and a role of `viewer`, `editor` or `admin`. Any failure gives no role.

It then reads the principal's metadata grants fresh on every request, with no cache. It collects the
permission-set assignments of the user, each team and the role from the Permissions table, reads
each active permission set's `metadata_grants`, normalises and de-duplicates them, and serializes
them as compact JSON into the `metadataGrants` context field. A read failure gives `[]`. A value
over 4 KiB becomes an empty string, which tells the receiving service to read the permissions store
itself.

### Policy and context

An Allow carries the policy `Allow` on `arn:…:{apiId}/{stage}/*/*`, so API Gateway applies it to
every route of the API. A Deny names the one method ARN. A deny from `ForbiddenError` returns a
Deny policy with the principal id `unauthorized` and the reason as its context. A deny for a
metering limit carries the authenticated principal's id, or `rate-limited` when no principal was
established.

### Rate limiting

Metering is off unless `api.rate_limiting_enabled` is `true`. While off, the authorizer neither
receives the counter table name nor holds write access to it.

- A fixed 60-second window counts requests per `{strategy}:{principalId}`. A limit of zero or below
  is unlimited.
- Counters live in the `rate-limits` table. A limit above 30,000 per minute is split across
  `ceil(limit / 30,000)` shards whose quotas sum to the limit. Each increment is a conditional
  `ADD`, and a request tries at most 3 shards from a random start. A fixed window can admit up to
  twice the limit across a window boundary.
- A counter fault allows the request (fail open) and logs an error. Metering protects capacity and
  is not an authorization decision.
- The limits are 1,000 per minute for a user, 500,000 per minute for a service and the key's
  `requestsPerMinute` for an API key. Gateway calls are not metered.
- Counter rows expire after 120 seconds.

### Auditing

The authorizer writes the log line `Audit event` for every decision. It then publishes an
`AuthorizationDecision` event when the decision's severity reaches the floor. Severity is `warning`
for every deny and for a permit whose action verb is `delete`, `manage`, `create` or `update`, and
`info` otherwise. The verb is derived from the HTTP method (`read`, `create`, `update`,
`delete`, `execute`), not from the route's permission. `AUDIT_SEVERITY_OVERRIDES` maps a verb to `info`, `warning` or `critical`, and
may raise a deny but never lowers it below `warning`. `AUDIT_MIN_SEVERITY` (default `info`) sets
the floor. The publish never changes the decision. See [events](events.md).

### Deployment

The authorizer runs on the API Lambda profile (512 MB, 35 seconds) with its dependencies in a layer.
A function alias `live` points at a version published during deploy, and API Gateway invokes the
alias, so the pre-warmed instances serve requests. The version comes from a custom resource and not
from the CDK's current-version object, so an upgrade over unchanged code publishes nothing. The
asset hash is computed from the source. A failed deploy of the authorizer rolls back the whole
`ApiStack`.

## Interfaces

The context that an Allow returns to every service function. Every value is a string; an absent
value is the empty string.

| Field | Content |
|---|---|
| `userId` | The user, or the actor of a service call or a gateway call. |
| `principalId`, `principalType`, `authStrategy` | The principal's id, type (`user`, `service`, `api_key`) and strategy (`jwt`, `iam`, `api_key`, `gateway`). |
| `tenantId` | The principal's tenant. Empty on an admitted tenantless route. |
| `email` | The token's email, for users. |
| `teams` | Comma-separated team ids. |
| `memberRole` | The member's role in the tenant. |
| `permissions` | Comma-separated permissions. |
| `metadataGrants` | Serialized metadata grants. |
| `correlationId` | A UUID per authorizer call. |
| `runId`, `actingService`, `agentId`, `agentVersion`, `agentSessionId`, `runKind` | Gateway calls only. |
| `tenantlessRoute` | `true` on an admitted tenantless request. |

## Errors

| Outcome | Condition |
|---|---|
| HTTP 401 | Authentication fails: `InvalidTokenError`, `InvalidAPIKeyError`, `InvalidSignatureError`, or any unexpected exception. The audit event records `AUTHENTICATION_FAILURE`. |
| HTTP 403, Deny policy | `Unmapped route`; `Missing required permission: {permission}`; `API key is not allowed to access this resource`; a failed resource-attribute read; an AVP deny or AVP error. |
| HTTP 403, Deny policy | A principal over its metering limit. The audit reason starts with `RATE_LIMITED`. An authorizer can only answer 401 or 403, so a throttled caller sees 403. |
| HTTP 503 with `Retry-After: 2` | A dependency error: a failed or missing run lookup, unread permission rows, an unverifiable caller proof or unreadable role tags. The handler raises `AuthorizerDependencyFailure`, which API Gateway reports as an authorizer failure. |

## Limits

| Limit | Value |
|---|---|
| Authorizer memory and timeout | 512 MB, 35 seconds |
| Result cache at API Gateway | 0 seconds |
| Decision cache | 1,000 entries, 300 seconds |
| Attribute cache | 1,000 entries and 300 seconds in memory, 3,600 seconds in DynamoDB |
| Attribute read timeouts | 0.3 seconds connect, 0.8 seconds read, no retries |
| Circuit breaker | 5 failures to open, 15 seconds to rest, 5 trial calls |
| `metadataGrants` field | 4 KiB |
| Metering window | 60 seconds |
| Shard size | 30,000 requests per minute |
| Shards tried per request | 3 |
| Provisioned concurrency | 5 in the shipped configuration, 40 when no configuration loads |

## Related

- [Authentication strategies](strategies.md)
- [API keys](api-keys.md)
- [Events](events.md)
- [Architecture](architecture.md)
- [Permissions](../permissions/overview.md)
- [Authentication and authorization](../../concepts/authentication-authorization.md)
- [Tenancy](../../concepts/tenancy.md)
- [Overview](overview.md)
