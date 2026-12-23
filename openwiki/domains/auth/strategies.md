---
type: Domain Topic
title: Auth authentication strategies
description: How the custom authorizer identifies a caller as a gateway client, a user, a service or an API key.
status: draft
owners:
- media-platform
sources:
- id: authorizer-handler
  title: backend/src/auth/custom_authorizer/handler.py
  resource: ../../../backend/src/auth/custom_authorizer/handler.py
- id: strategy-base
  title: backend/src/auth/custom_authorizer/strategies/base.py
  resource: ../../../backend/src/auth/custom_authorizer/strategies/base.py
- id: strategy-jwt
  title: backend/src/auth/custom_authorizer/strategies/jwt_strategy.py
  resource: ../../../backend/src/auth/custom_authorizer/strategies/jwt_strategy.py
- id: strategy-gateway
  title: backend/src/auth/custom_authorizer/strategies/gateway_client_strategy.py
  resource: ../../../backend/src/auth/custom_authorizer/strategies/gateway_client_strategy.py
- id: strategy-iam
  title: backend/src/auth/custom_authorizer/strategies/iam_strategy.py
  resource: ../../../backend/src/auth/custom_authorizer/strategies/iam_strategy.py
- id: strategy-api-key
  title: backend/src/auth/custom_authorizer/strategies/api_key_strategy.py
  resource: ../../../backend/src/auth/custom_authorizer/strategies/api_key_strategy.py
- id: strategy-proof-cache
  title: backend/src/auth/custom_authorizer/strategies/proof_cache.py
  resource: ../../../backend/src/auth/custom_authorizer/strategies/proof_cache.py
- id: authorizer-models
  title: backend/src/auth/custom_authorizer/models.py
  resource: ../../../backend/src/auth/custom_authorizer/models.py
- id: api-stack
  title: infra/stacks/api_stack.py
  resource: ../../../infra/stacks/api_stack.py
---

# Auth authentication strategies

## Overview

The custom authorizer turns the `Authorization` header of a request into a principal. It holds four
strategies in a fixed order. The first strategy whose `can_handle` accepts the headers
authenticates the request, and no later strategy runs. A request that no strategy accepts is
rejected as an invalid token.

| Order | Strategy | Accepts a request when | Principal type |
|---|---|---|---|
| 1 | Gateway client | The header is `Bearer <token>` and the token's unverified `client_id` claim is a configured gateway client. | `service` |
| 2 | JWT | The header is `Bearer <token>`. | `user` |
| 3 | IAM | The header starts with `AWS4-HMAC-SHA256`. | `service` |
| 4 | API key | The header is `ApiKey <key>`. | `api_key` |

`Authorization` is the only credential header. The API Gateway authorizer uses it, the HTTP method
and the path as its identity source. For a token-type authorizer event, the handler reads
`authorizationToken` and prefixes `Bearer ` when it is absent.

## Rules and behaviour

### JWT

- The strategy verifies an RS256 signature with the keys of the Cognito user pool, fetched from the
  pool's JWKS endpoint. One client object per container caches the key set for 3,600 seconds.
- A token needs a `kid` header, a valid signature, the pool's issuer, an unexpired `exp` and an
  `iat`. The `aud` claim is not checked, because Cognito access tokens carry none.
- `token_use` must be `access`.
- When `COGNITO_ALLOWED_CLIENT_IDS` is not empty, the `client_id` claim must be in it. An empty
  list disables the check. The deployment sets the list to the web client id.
- `custom:tenant_id` is required. A token without it is rejected, except on a tenantless route,
  where the principal gets an empty tenant.
- `custom:permissions` and `custom:teams` are split on commas and trimmed. They become the
  principal's permissions and teams. `email` becomes the principal's email.
- When metering is enabled, each user is metered at 1,000 requests per minute.

### Gateway client

An agent gateway calls the API with the OAuth token that its own Cognito client obtained. A call
carries the run it belongs to in the `X-ML-Run-Id` header. The strategy binds the call to that run
and takes the tenant, the acting user and the permission cap from the run, never from a header.

- The strategy verifies the token like the JWT strategy, with the gateway client ids as the client
  allowlist, and requires an access token. `AGENTS_GATEWAY_CLIENTS` maps each client id to a name,
  for the gateway and external-gateway clients.
- A call without `X-ML-Run-Id` is rejected as an invalid token.
- The run lookup is one query on the agents table index `GSI3` with `GSI3PK = RUN#{runId}` and
  `GSI3SK = RUN`, followed by one `GetItem` that adds the agent id, version, session and runtime role
  name. DynamoDB clients use a 2-second connect and read timeout and two attempts.
- A failed lookup, or a run that is not yet in the index, raises a dependency error. API Gateway
  answers HTTP 503 with `Retry-After: 2`, and the caller retries.
- The run must carry its tenant in its key (`TENANT#{tenant}#…`). It must be open, which means a
  status of `starting`, `running`, `awaiting-input`, `awaiting-approval` or `awaiting-authorization`,
  and its `expires_at` must not have passed. Otherwise the call is rejected as an invalid token. A
  token that names a tenant different from the run's is rejected.
- Effective permissions are the intersection of three sets: the gateway ceiling, the acting user's
  resolved permissions and the run's cap. The strategy reads the resolved permissions with consistent
  `BatchGetItem` calls: the tenant's `CONFIG` row, the user's `RESOLVED_PERMISSIONS` row, the user's
  role row and one row for each team in the run's snapshot. A suspended or inactive tenant yields no
  permissions. Unprocessed keys after three passes raise a dependency error.
- A run whose actor is not a user and that has no teams (a pipeline actor) receives the whole ceiling,
  narrowed by the cap.
- The ceiling is `GATEWAY_CEILING`, 30 permissions: `search:read`, `assets:read`, `assets:update`,
  `assets:create`, `pipelines:list`, `pipelines:read`, `pipelines:delete`,
  `pipelines.executions:list`, `pipelines:read_logs`, `entities:list`, `entities:read`,
  `nodes:read`, `models:read`, `models:invoke`, `agents:invoke`, `collections:list`,
  `collections:read`, `collections:create`, `collections.items:list`, `collections.items:add`,
  `collections.items:remove`, `assets.comments:read`, `assets.comments:write`, `prompts:read`,
  `prompts:create`, `prompts:update`, `prompts:publish`, `templates:list`, `templates:read` and
  `reviews:read`.
- The principal is a `service` named after the gateway client, with `on_behalf_of` set to the run's
  user. Its metadata carries `run_id`, `acting_service`, the agent id, version and session, and
  the run kind. The strategy adds `runId`, `tenantId` and the trace id to the authorizer's log
  lines.
- The strategy does not meter requests.

### IAM (service callers)

A platform service calls the API with an `Authorization` header that starts with
`AWS4-HMAC-SHA256` and proves which IAM role it runs as.

- **Identity proof.** `X-ML-Identity-Proof` is a presigned `sts:GetCallerIdentity` request. The
  authorizer redeems it at STS, which names the caller's role. A role of another account is refused,
  and a call without a verified proof is refused in every deployment: there is no mode in which
  `X-Source-Service` alone names a service.
- **Service id.** The role's tags decide which service ids it may act as (`caller_binding.py`). A
  service role names its ids. A per-pipeline or per-connector role is its tenant's `pipeline-node`
  or `connector-worker` and nothing else. `X-Source-Service`, converted from PascalCase to
  kebab-case, only selects among the ids the role is bound to.
- **Caller proof.** A service listed in `CALLER_PROOF_REQUIRED` (`*` for all, the default; `!id` to
  exempt one) must also send `X-ML-Caller-Proof`, a presigned `GetCallerIdentity` request.
  `CallerProofVerifier` (one per API id) verifies it. A verified proof replaces the role ARN and
  account of the request context. The authorizer shares verified proofs between containers in the
  `auth` table, under `PROOF#{sha256}`, storing only the hash. When both proofs are sent they must
  name the same role.
    - A proof that the verifier refuses is rejected. A proof that cannot be verified because a
      dependency failed raises a dependency error (HTTP 503).
    - For a service other than `agents-run-contract`, `agents-api` and `pipeline-node`, the proven
      role must be a platform caller. Its name starts with `SERVICE_CALLER_ROLE_PREFIX`
      (`{prefix}-{env}-`). It is not a pipeline role, unless it is a tenant trigger role (a name
      ending `-tenant-trigger`). Its `MediaLakeServiceCaller` tag is `true`, or lists the service id
      among space-separated ids. A trigger role needs the service id in its tag. A role that fails this
      is refused.
    - Role tags come from the container (300 seconds), then from an `auth` table row
      `ROLETAGS#{role}` (300 seconds), then from IAM `ListRoleTags` with 2-second timeouts and two
      attempts. After an IAM fault the container serves tags up to 3,600 seconds old, and raises a
      dependency error when it has none.
    - A role whose tag names services (not `true`) acts only for its own tenant. Its `TenantId` tag
      must equal the call's tenant, and a role without the tag is rejected.
    - `agents-api` with a proof must be signed by the role named in the SSM parameter that
      `CALLER_PROOF_ROLE_PARAMS` maps to it.
- **Service identity.** The strategy reads `SERVICE#{id}` / `IDENTITY` from the `auth` table. A
  service without a row is recognised with no permissions and is denied on every capability-gated
  route. A missing table name or a read fault rejects the call. `requireSignedIdentity` is always
  `true` on a seeded row.
- **Tenant.** The call must carry `X-Tenant-ID`. The ids `system` and `platform` are refused in any
  letter case. Three services differ:
    - `agents-run-contract` may call only `POST agents/runs/{runId}/context` and
      `POST agents/runs/{runId}/events`. Its tenant is the run's, found by the same run lookup as a
      gateway call. A declared `X-Tenant-ID` that names another tenant is refused, and a proof must
      name the runtime role of the run's pinned deployment.
    - `pipeline-node` with a proof takes its tenant from the `IntegrationTenantId` tag of its
      pipeline role. A role that is not a pipeline role, has no tag or names a reserved tenant is
      refused, and so is an `X-Tenant-ID` for a different tenant.
    - `agents-api` with a proof also needs the role binding above.
- **Acting for a user.** `X-On-Behalf-Of-User`, and optionally `X-On-Behalf-Of-Permissions`, name an
  actor. Both headers and `x-tenant-id` must be inside the SigV4 `SignedHeaders`, or the call is
  refused. Only a service whose registry row sets `allowOnBehalfOf` may name an actor. `ApiStack`
  sets it for the services in `ServiceIdentity.ON_BEHALF_OF_SERVICES`: `templates-service`,
  `collections-service` (to start a type's pipeline action as the caller) and `search-service` (to ask
  Collections whether the searching user may read a collection), `models-api` (to compile a prompt
  for a Prompt Run or the playground as the person) and `pipelines-api` (to write a node's prompt
  binding as the person editing the pipeline). The effective permissions are the service's `allowedActions` that the actor's permissions
  grant, so an automated call never exceeds the user's own authority. These two headers carry the actor's id
  and permissions only. Without the teams and admin headers of **Actor context** below, a collection
  that the actor reaches only through a team grant, or only as tenant admin, is not readable on such a call. A service whose row sets
  `requiresOnBehalfOf` to `true` is refused without an actor.
- **Actor context.** An on-behalf-of call may also relay the actor's `X-On-Behalf-Of-Teams`
  (comma-separated team ids, at most 50, each 1 to 128 characters of letters, digits and `_.:-`)
  and `X-On-Behalf-Of-Admin` (`true`). The calling service authenticated the user itself and is
  trusted to relay that user's context truthfully, so only a service that may name an actor is
  honored. Each header must be inside `SignedHeaders`. A malformed value, an unsigned header, or
  either header without `X-On-Behalf-Of-User` refuses the call. The teams become the principal's
  teams, so the downstream request context lists them. The admin flag adds `collections:admin` to
  the effective permissions only when the service's own `allowedActions` hold it, so a relayed
  claim never lets a service do more than its ceiling.
- **Pipeline actor.** A `pipeline-node` call from a verified pipeline role to a path under
  `collections` is decided as one actor (`pipeline_actor.py`). No other route resolves one. A
  call with no identity proof is refused before any actor is read. A node never names its actor:
  `X-On-Behalf-Of-User` from a pipeline role stays refused.
    - **The person who started the run.** The node sends `X-ML-Execution-Id`. The authorizer reads
      that run's row from the Pipelines executions table (`EXECUTIONS_TABLE_NAME`, one consistent
      read) and takes `started_by_user_id` from it. A run of another pipeline than the role's
      `PipelineId` tag, a run that has ended, and a malformed id are refused. A run with no row, or
      no starter, has nobody behind it.
    - **The run-as.** With nobody behind the run, the authorizer reads `run_as_kind` and
      `run_as_id` from the pipeline's own row (`PIPELINES_TABLE_NAME`, one consistent read on
      every call, never cached), so a set or cleared run-as applies on the next call. One
      attribute without the other, an unknown kind, or a pipeline with no row is refused.
    - **The pipeline itself**, when neither applies.
    - A person's membership role, teams and permissions are read at decision time. The teams come
      from Teams' per-member row (`TEAMS_TABLE_NAME`). A person who is not an active member has no
      permissions, so every capability check denies; the call is never decided as the pipeline
      itself. A run-as team's permissions are those granted to the team.
    - The effective permissions are the `pipeline-node` `allowedActions` that the actor's
      permissions grant. The pipeline itself keeps the whole ceiling. The ceiling does not hold
      `collections:admin`, and the admin flag is never relayed, so a pipeline is not a Collections
      tenant admin even when it acts for one.
    - A lookup that fails raises a dependency error (HTTP 503). It never falls through to another
      actor.
    - The actor's kind (`user`, `team` or `service`) reaches the backend as the authorizer context
      field `actorKind`. See [sharing](../collections/sharing.md) for what each may do.
- **Metering.** Each service id is metered at 500,000 requests per minute, as a backstop against a
  runaway loop. The row's `rateLimit` is carried in the principal's metadata and does not meter.
- **Registry.** `ApiStack` seeds the `SERVICE#` rows that give each internal service its
  permissions, and each row's `rateLimit` of 1,000 per minute. A row is written when its entry is
  created or changed.

### API key

The authorizer resolves `Authorization: ApiKey <key>` against the `api-keys` table, then applies
expiry, grace window, IP allowlist and metering. The key's `allowedActions` become the principal's
permissions. The handler then applies the key's resource scope. See [API keys](api-keys.md).

## Interfaces

| Input | Strategy | Use |
|---|---|---|
| `Authorization: Bearer <access token>` | Gateway client, JWT | A user, or a gateway call. |
| `X-ML-Run-Id` | Gateway client | The agent run of a gateway call. |
| `Authorization: AWS4-HMAC-SHA256 …` | IAM | A service call. |
| `X-Source-Service` | IAM | The calling service id. |
| `X-Tenant-ID` | IAM | The tenant of a service call. |
| `X-ML-Caller-Proof` | IAM | The proof of the signing role. |
| `X-On-Behalf-Of-User`, `X-On-Behalf-Of-Permissions` | IAM | The acting user and its permissions. |
| `X-On-Behalf-Of-Teams`, `X-On-Behalf-Of-Admin` | IAM | The acting user's team ids and tenant-admin flag. |
| `Authorization: ApiKey <key>` | API key | A tenant API key. |

The principal that a strategy returns feeds the pipeline in [authorizer](authorizer.md).

## Errors

| Error | Result | Raised when |
|---|---|---|
| `InvalidTokenError` (`INVALID_TOKEN`) | HTTP 401 | No strategy matched, a token fails verification, a tenant claim is missing, a gateway call has no run or an unusable run. |
| `InvalidAPIKeyError` (`INVALID_API_KEY`) | HTTP 401 | A key fails any check in [API keys](api-keys.md). |
| `InvalidSignatureError` (`INVALID_SIGNATURE`) | HTTP 401 | A service call has no resolvable identity, a missing or refused proof or tenant, an unconfigured identity store, or a failed binding. |
| Dependency error | HTTP 503, `Retry-After: 2` | A run lookup fails or misses, permission rows are not read, a caller proof cannot be verified, or role tags cannot be read. |
| `RateLimitError` (`RATE_LIMITED`) | HTTP 403 | A principal exceeds its limit. See [authorizer](authorizer.md#rate-limiting). |

## Limits

| Limit | Value |
|---|---|
| JWKS cache lifetime | 3,600 seconds |
| User metering | 1,000 requests per minute |
| Service metering | 500,000 requests per minute |
| Gateway ceiling | 30 permissions |
| Role-tag cache | 300 seconds, with stale reads up to 3,600 seconds on an IAM fault |
| Run-lookup DynamoDB client and role-tag IAM client | 2-second connect and read timeout, two attempts |
| Permission-row read passes | 3 |

## Related

- [Authorizer](authorizer.md)
- [API keys](api-keys.md)
- [Sign-in](sign-in.md)
- [Authentication and authorization](../../concepts/authentication-authorization.md)
- [Agents](../agents/overview.md)
- [Overview](overview.md)
