---
type: Domain Overview
id: domain-auth
title: Auth
description: The Auth service signs users in, authenticates and authorizes every API request, and issues and revokes API keys.
status: draft
owners:
- media-platform
resource_refs:
- stack:AuthStack
- stack:AuthApiServiceStack
sources:
- id: backend-src-auth
  title: backend/src/auth
  resource: ../../../backend/src/auth
- id: authorizer-handler
  title: backend/src/auth/custom_authorizer/handler.py
  resource: ../../../backend/src/auth/custom_authorizer/handler.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
- id: authorizer-permissions
  title: backend/src/auth/custom_authorizer/permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/permissions.py
- id: auth-stack
  title: infra/stacks/auth_stack.py
  resource: ../../../infra/stacks/auth_stack.py
- id: auth-api-service-stack
  title: infra/stacks/auth_api_service_stack.py
  resource: ../../../infra/stacks/auth_api_service_stack.py
- id: authorization-stack
  title: infra/stacks/authorization_stack.py
  resource: ../../../infra/stacks/authorization_stack.py
- id: api-stack
  title: infra/stacks/api_stack.py
  resource: ../../../infra/stacks/api_stack.py
- id: deploy-config-models
  title: infra/config/models/yaml_models.py
  resource: ../../../infra/config/models/yaml_models.py
- id: deploy-config-merged
  title: infra/config/models/merged_models.py
  resource: ../../../infra/config/models/merged_models.py
- id: base-config
  title: infra/base-config.json
  resource: ../../../infra/base-config.json
- id: collection-access-mapper
  title: backend/src/auth/workers/collection_access/projection_mapper.py
  resource: ../../../backend/src/auth/workers/collection_access/projection_mapper.py
---

# Auth

## Purpose

The Auth service decides who is calling Media Lake and whether the call may proceed. It runs the
Cognito user pool that signs people in and the triggers that put the active tenant, teams and
permissions into their tokens. It runs the custom authorizer that API Gateway calls for every protected
route, which authenticates the caller as a user, a service, an agent gateway or an API key, checks
the route's permission, and hands the identity to the receiving service. It also issues, rotates
and revokes API keys, and serves the public password-reset routes.

## Responsibilities

The service owns:

- the Cognito user pool, its app clients, its hosted UI domain, its WAF and its enterprise
  identity providers;
- the pre-token-generation, custom-message and just-in-time provisioning triggers;
- the custom authorizer: the four authentication strategies, the route-to-permission table, the
  Cedar schema and policies in the Verified Permissions policy store, resource-attribute
  resolution, metadata-grant resolution, rate limiting and authorization-decision auditing;
- the permission grammar that the authorizer applies (`resource:action` strings, wildcards and the
  platform carve-out);
- the `api-keys` table and the API-key lifecycle routes;
- the `auth` table rows that the authorizer keeps: service identities, caller proofs, role tags and
  attribute caches;
- the public password-reset routes;
- the `authz-projection` table and its consumer, which store other domains' access facts as
  version-stamped resource rows (only `Collection` today), and the read of those rows that
  decides a caller's access level on a collection.

It does not own:

| Concern | Owner |
|---|---|
| Permission sets, their assignments and the resolved permission rows that the tokens carry | [Permissions](../permissions/overview.md) |
| Users, memberships, roles and the active-tenant pointer | [Users](../users/overview.md) and [Me](../me/overview.md) |
| Tenant records and tenant status | [Tenants](../tenants/overview.md) |
| Team membership rows that become `custom:teams` | [Teams](../teams/overview.md) |
| Agent runs that gateway calls are bound to | [Agents](../agents/overview.md) |
| Storing and searching the authorization-decision events | [Audit](../audit/overview.md) |
| Per-object checks that a service makes inside its own handler | The receiving service |
| Password change for a signed-in user | [Me](../me/overview.md) |

## Key concepts

| Term | Meaning |
|---|---|
| Principal | The authenticated caller: a `user`, a `service` or an `api_key`, with an identifier, a tenant, teams and a permission list. |
| Strategy | One way of authenticating a request. The authorizer has four: gateway client, JWT, IAM and API key. |
| Permission | A `resource:action` string such as `assets:read` or `teams.members:add`. A resource may be `*`, or a prefix ending in `.*` that matches the prefix and every dotted sub-resource. An action may be `*`. |
| Platform carve-out | A global `*` resource never grants a permission whose resource is `platform` or starts with `platform.`. Those scopes must be granted explicitly. |
| Route permission | The permission that the route table requires for a method and path. A route is capability-gated, permission-less, or absent from the table. |
| Permission-less route | A route whose table entry is `None`. The authorizer admits any authenticated caller. The receiving service holds the real check. |
| Tenantless route | One of four routes that a token without a tenant claim may reach: accepting an invitation and the three tenant-picker routes. |
| Declared route | A route that names its Cedar resource entity and action in `ROUTE_AUTH_SPECS` instead of leaving the authorizer to infer them from the path. |
| Fail closed | A decision that defaults to deny and permits only on proof. Every fault in an authorization dependency ends in a deny or an error. |
| Service identity | The `SERVICE#{id}` row in the `auth` table that lists the permissions a calling service may use. |
| Caller proof | A presigned `GetCallerIdentity` request in `X-ML-Caller-Proof` that names the IAM role that signed a service call. |
| Gateway client | A Cognito machine client whose token the agent gateways attach to tool calls. |
| API key | A long-lived tenant credential of the form `ml_live_…` or `ml_test_…`, stored only as an HMAC-SHA256 hash. |
| Grace window | The period after a rotation during which the old API key stays valid. |
| Metadata grants | The merged `metadata_grants` of a principal's permission sets, passed to services as one JSON field. |

## Architecture

```mermaid
flowchart LR
    client["Web app, services, API clients"] --> gw[API Gateway]
    gw -- every request --> az[Custom authorizer]
    az --> authtbl[(auth table)]
    az --> keys[(api-keys table)]
    az --> rate[(rate-limits table)]
    az --> avp[Verified Permissions]
    az --> bus{{Event bus}}
    az -- reads --> other[(Users, permissions, config, agents tables)]
    gw -- allowed requests --> svc[Service functions]
    gw --> mgmt[API key function]
    mgmt --> keys
    mgmt --> hmac[HMAC secret]
    az --> hmac
    browser[Browser sign-in] --> pool[Cognito user pool]
    pool --> pre[Pre-token generation]
    pool --> msg[Custom message]
    pool --> jit[JIT provisioning]
    pre --> other
    jit --> other
    cf[CloudFront] --> gw
    gw --> reset[Password reset function]
    reset --> pool
```

The diagram shows the request path through the authorizer, the stores it reads and writes, the
sign-in path through the Cognito triggers, and the two functions that the service deploys behind
API Gateway.

The authorizer is deployed by `ApiStack`. `AuthStack` deploys the user pool, its clients and its
triggers. `AuthApiServiceStack` deploys the API-key function and the password-reset function.
`AuthorizationStack` deploys the Verified Permissions policy store. See
[architecture](architecture.md) for components and triggers, [authorizer](authorizer.md) for the
decision pipeline and [strategies](strategies.md) for authentication.

## Data model

The service stores credentials, service identities, counters and caches. All of it is in
DynamoDB, plus one Secrets Manager secret.

```mermaid
erDiagram
    API_KEY {
        string partition_key PK "TENANT#tenant#APIKEY#keyId"
        string SK "METADATA"
        string GSI1PK "HASH#keyHash"
        string GSI2PK "TENANT#tenant#APIKEYS"
        string key_hash
        string key_prefix
        string status
        string expires_at
        string rotated_to
        string grace_expires_at
    }
    SERVICE_IDENTITY {
        string partition_key PK "SERVICE#serviceId"
        string SK "IDENTITY"
        string roleArn
        string allowedActions
        boolean requireSignedIdentity
    }
    CALLER_PROOF {
        string partition_key PK "PROOF#sha256"
        string SK "PROOF"
        string role_name
        number ttl
    }
    ROLE_TAGS {
        string partition_key PK "ROLETAGS#role"
        string SK "ROLETAGS"
        number ttl
    }
    ATTRIBUTE_CACHE {
        string partition_key PK "RATTR#key"
        string SK "ATTRIBUTES"
        number ttl
    }
    RATE_COUNTER {
        string partition_key PK "RATE#principal#window#shard"
        string SK "COUNTER"
        number count
        number ttl
    }
    API_KEY ||--o| API_KEY : "rotated_to"
    API_KEY }o--|| RATE_COUNTER : "metered by key id"
    SERVICE_IDENTITY }o--o{ CALLER_PROOF : "bound by role"
```

The diagram shows the six record kinds of the service and the two relationships between them: a
rotated key points to its successor, and a rate counter is keyed by the identity it meters.

| Record | Table | Key | Written by | Retention |
|---|---|---|---|---|
| API key | `api-keys` | `PK = TENANT#{tenant}#APIKEY#{keyId}`, `SK = METADATA`. `HashIndex` on `GSI1PK = HASH#{keyHash}`, `GSI1SK = APIKEY`. `TenantIndex` on `GSI2PK = TENANT#{tenant}#APIKEYS`, `GSI2SK = APIKEY#{keyId}`. | The API-key function. | Kept until the table is deleted. A revoked key keeps its row. |
| Service identity | `auth` | `PK = SERVICE#{serviceId}`, `SK = IDENTITY` | Custom resources of `ApiStack`, which write a row when its registry entry is created or changed and delete the row when the entry is removed. | Kept while the entry is in the registry. |
| Caller proof | `auth` | `PK = PROOF#{sha256 of the proof}`, `SK = PROOF` | The authorizer. | Expires with the proof, plus 60 seconds for time-to-live removal. |
| Role tags | `auth` | `PK = ROLETAGS#{role}`, `SK = ROLETAGS` | The authorizer. | Valid 300 seconds, plus 60 seconds for removal. |
| Attribute cache | `auth` | `PK = RATTR#rattr:v1:TENANT#{tenant}:{type}:{id}`, `SK = ATTRIBUTES` | The authorizer. | 3,600 seconds. |
| Decision cache | `auth` | `PK = CACHE#{key}`, `SK = DECISION` | Nothing, unless `ENABLE_L4_DECISION_CACHE=true`. | 3,600 seconds. |
| Resource row | `authz-projection` | `PK = RESOURCE#{tenant}#{type}#{id}`, `SK = ROW`. `TenantIndex` (keys only) on `tenant_id`, `PK`. | The projection consumer, the only writer. Only `type = Collection` exists today. The tenant-erasure worker is the only deleter. | No time-to-live. A purged resource keeps a tombstone row. Deleted with the tenant. |
| Erased marker | `authz-projection` | `PK = TENANT_ERASED#{tenant}`, `SK = MARKER` | The tenant-erasure worker, before its first delete. The projection consumer checks it on every write and writes nothing for a marked tenant. | Kept. It has no `tenant_id`, so it is not in `TenantIndex`. |
| Rate counter | `rate-limits` | `PK = RATE#{strategy}:{principalId}#{window}#S{shard}`, `SK = COUNTER` | The authorizer, when metering is enabled. | 120 seconds. |

An API key record holds the HMAC hash of the secret and the first 12 characters of the secret
(`keyPrefix`). It never holds the secret. The `auth` table and the `rate-limits` table have a
`ttl` attribute that DynamoDB uses to remove rows. The `authz-projection` table has none, keeps
point-in-time recovery and uses the same at-rest encryption as the `auth` table. The `rate-limits` table has no point-in-time
recovery and no deletion protection. The HMAC key is one Secrets Manager secret of 64 characters
that the stack retains when it is deleted.

A `Collection` resource row holds `entity_type`, `tenant_id`, `resource_id`, `version`, `path_version`,
`status` (`active`, `deleted` or `purged`), `owner_kind`, `owner_id`, `parent_id`, `path` (ancestor ids,
root first), `inherit`, `grants` (the maps `users`, `teams` and `tenant`, each grantee id mapped to a
`level` and an optional `expires_at`), `last_event_id` and `updated_at`. The consumer replaces a row
only when the event's `version` is higher, or equal with a higher `path_version`. A purged row is
final: nothing replaces it, and it holds no owner, grants or path. The authorizer and the WebSocket
service hold `GetItem` and `BatchGetItem` on the table and read a collection's row and its
ancestors' rows to decide the caller's level (see [authorizer](authorizer.md#collection-access)).
`TenantIndex` is read by one function only, the tenant-erasure worker (see
[events](events.md#tenant-erasure)).

Other services read these records: the authorizer reads the `api-keys` table on every API-key
request, and the API-key function is the only writer. The service reads the Users, Permissions,
Teams, config (tenants), Assets, Pipelines, Uploads aliases and Agents tables, and the
`authz-projection` table for collections. It has no access to the Collections table. Its
only write to them is the membership row that the provisioning trigger creates in the Users table.

## Interfaces

| Interface | Reference |
|---|---|
| HTTP API, `/auth/api-keys` | [API](api.md) and [API keys](api-keys.md) |
| HTTP API, `/password-reset` | [Sign-in](sign-in.md#public-password-reset) |
| Events | [Events](events.md) |
| Error codes | The Errors section of each topic page, and the shared catalog in [error classes](../../concepts/error-classes.md) |
| Permissions | `backend/src/auth/custom_authorizer/route_permissions.py` |

The API-key routes require these permissions: `auth.apikeys:create`, `auth.apikeys:list`,
`auth.apikeys:read`, `auth.apikeys:delete` and `auth.apikeys:update` (rotation). The route table
also maps `GET` `/auth/idps`, `POST` `/auth/idps` and `DELETE` `/auth/idps/*` to `auth.idps:list`,
`auth.idps:create` and `auth.idps:delete`; no route of this service serves those paths.

The authorizer answers a request in one of four ways. It returns an Allow policy with the caller's
context, a Deny policy (HTTP 403), an `Unauthorized` error (HTTP 401), or an
`AuthorizerDependencyFailure` error that API Gateway turns into HTTP 503 with `Retry-After: 2`.
See [authorizer](authorizer.md#errors).

## Configuration

Deploy-time settings in the deployment configuration:

| Key | Default | Effect |
|---|---|---|
| `api.rate_limiting_enabled` | `false` | Turns on per-principal request metering in the authorizer. |
| `api.caller_proof_required` | `["*"]` | Service ids that must send a caller proof. `*` names every service and `!id` exempts one. |
| `cognito.mfa` | `optional` | Pool MFA mode: `off`, `optional` or `required`. Only TOTP is available as a second factor. |
| `cognito.waf.enabled` | `true` | Attaches a WebACL to the user pool. |
| `cognito.waf.rate_limit_per_5min` | `2000` | Per-source-IP request limit per five minutes on the user pool. |
| `cognito.waf.logging.enabled` | `true` | Writes user-pool WAF logs to a log group. |
| `cognito.waf.logging.retention_days` | `30` | Retention of that log group. |
| `cloudfront.waf.password_reset_rate_limit_per_5min` | `20` | Per-source-IP limit on the password-reset routes at CloudFront. |
| `cognito.federation.idps[]` | none | SAML or OIDC providers: `idp_id`, `type`, `tenant_id`, `metadata_url` or `issuer`, `client_id` and `client_secret_ssm`, `attribute_mapping`, `jit_provisioning` (default `true`). |
| `infrastructure.lambda.provisioned_concurrency` | `authorizer` category is `5` | Pre-warmed authorizer instances on the `live` alias. `0` removes the alias. Without a loaded configuration the code default is `40` (`ApiGateway.AUTHORIZER_PROVISIONED_CONCURRENCY`). |
| `infrastructure.lambda.reserved_concurrency` | none | Reserved concurrency of the authorizer, from its `authorizer` category. |

`cognito.federation.idps[]` also accepts `group_mapping` and `default_teams`. The just-in-time
provisioning function receives only `tenant_id` and `jit_provisioning` of each provider.

The authorizer reads these environment variables:

| Variable | Meaning |
|---|---|
| `COGNITO_USER_POOL_ID`, `COGNITO_REGION` | Issuer of accepted tokens. |
| `COGNITO_ALLOWED_CLIENT_IDS` | The web client id. A token with another `client_id` is refused. |
| `AUTH_TABLE_NAME`, `API_KEYS_TABLE_NAME`, `RATE_LIMIT_TABLE_NAME` | The three tables of the service. The rate-limit table name is set only when metering is enabled. |
| `API_KEY_HMAC_SECRET_ARN` | The secret that keys the API-key hash. |
| `RATE_LIMITING_ENABLED` | `true` or `false`, from `api.rate_limiting_enabled`. |
| `ASSETS_TABLE_NAME`, `PIPELINES_TABLE_NAME`, `UPLOAD_ALIASES_TABLE` | Tables that resource-attribute resolution reads. |
| `AUTHZ_PROJECTION_TABLE_NAME` | The `authz-projection` table that a collection's access level is computed from. Unset, every collection route with an id is denied. |
| `PERMISSIONS_TABLE_NAME`, `USERS_TABLE_NAME`, `TENANTS_TABLE_NAME`, `AGENTS_TABLE_NAME` | Tables for grants, member roles, tenant status (and the tenant setting `collections.tenant_wide_grants_enabled`, read from the config row's `feature_flags`) and agent runs. |
| `AGENTS_GATEWAY_CLIENTS` | Gateway client ids with their names. |
| `CALLER_PROOF_REQUIRED`, `CALLER_PROOF_ROLE_PARAMS`, `PIPELINE_NODE_ROLE_PREFIX`, `SERVICE_CALLER_ROLE_PREFIX` | Caller-proof policy. |
| `ENABLE_AVP_AUTHORIZATION`, `AVP_POLICY_STORE_ID` | Cedar evaluation. The deployment sets `true`. |
| `EVENT_BUS_NAME`, `EVENT_BUS_ARN` | The bus that receives authorization-decision events. |
| `AUDIT_MIN_SEVERITY`, `AUDIT_SEVERITY_OVERRIDES` | Optional emission floor (default `info`) and verb-to-severity map. The deployment does not set them. |
| `ENABLE_L4_DECISION_CACHE` | Optional. `true` turns on the DynamoDB decision cache. The deployment does not set it. |

## Dependencies

| Calls | For |
|---|---|
| Cognito | Token verification keys (JWKS), user-pool password policy, `ForgotPassword`, `ConfirmForgotPassword`, `AdminUpdateUserAttributes`. |
| Verified Permissions | Cedar decisions, when `ENABLE_AVP_AUTHORIZATION` is `true`. |
| DynamoDB | The tables listed under Data model. |
| Secrets Manager | The API-key HMAC secret and the CloudFront origin-verification secret. |
| IAM, STS, SSM Parameter Store | Role tags, caller-proof verification and the role-name parameters of bound services. |
| EventBridge | `ApiKey*` events and `AuthorizationDecision` events. |

| Called by | For |
|---|---|
| API Gateway | One authorizer call for every request on the shared REST API. |
| Cognito | The three triggers, during sign-in, token refresh and message delivery. |
| Every service function | The authorizer context: `userId`, `tenantId`, `permissions`, `teams`, `memberRole`, `metadataGrants` and the fields listed in [authorizer](authorizer.md#rules-and-behaviour). |
| Internal services | Service identities and caller proofs, on signed calls. |

## Security and tenancy

- The authorizer takes the tenant from the verified token, from the API-key record, from the
  service call's `X-Tenant-ID` header, from the agent run or from the pipeline role's tag. A caller
  cannot choose a tenant by body or query. The tenant ids `system` and `platform` are refused on
  service calls in any letter case.
- A token without a tenant claim is rejected, except on the four tenantless routes. The authorizer
  marks the context `tenantlessRoute=true` only for a tenantless token on one of those routes, and
  `api_middleware` honours an empty tenant only on that flag.
- API keys are stored as HMAC-SHA256 hashes keyed by a Secrets Manager secret. The plaintext is
  returned once, at creation or rotation, and never logged or published.
- A key can only hold permissions that its creator holds, with the platform carve-out applied.
- Authorizer results are not cached by API Gateway (result time-to-live is `0`), so revocation, IP
  allowlists, resource scopes and permission changes apply on the next request.
- The authorizer holds read access to the `api-keys` table and write access only to the `auth`
  table and, when metering is on, `UpdateItem` on the `rate-limits` table. Its read access to
  other services' tables is `GetItem`, `Query` or `BatchGetItem` on the named tables. It also
  holds `GetItem` and `BatchGetItem` on the `authz-projection` table, and no write. Only the
  projection consumer can write that table, and only the tenant-erasure worker can delete from it.
- Pre-token generation holds read access only. The just-in-time provisioning function is the only
  trigger that writes (membership rows and `custom:idp_source`).
- The client's protected attributes `custom:tenant_id`, `custom:role`, `custom:permissions` and
  `custom:teams` are readable and not writable by the web client, so a signed-in user cannot set
  them.
- The password-reset function answers every email alike and accepts requests only through
  CloudFront. See [sign-in](sign-in.md#public-password-reset).
- Sign-in matches the email address regardless of letter case. Cognito fixes this when the pool is
  created, so changing it replaces the pool and every user.
- See [tenancy](../../concepts/tenancy.md) for tenant-scoped keys and shared system partitions.

## Limits

| Limit | Value | Reference |
|---|---|---|
| API key name length | 3 to 100 characters | [API keys](api-keys.md) |
| API key lifetime | At most 365 days from creation | [API keys](api-keys.md) |
| Rotation grace window | 0 to 168 hours, 24 by default | [API keys](api-keys.md) |
| API key `requestsPerMinute` | 1 to 60,000, 100 by default | [API keys](api-keys.md) |
| API key list page size | 1 to 100, 20 by default | [API keys](api-keys.md) |
| Metering window | 60 seconds, fixed | [Authorizer](authorizer.md) |
| Metering ceilings | 1,000 per minute for a user, 500,000 per minute for a service, per-key for an API key | [Authorizer](authorizer.md) |
| Authorizer memory and timeout | 512 MB, 35 seconds | [Architecture](architecture.md) |
| `custom:permissions` and `custom:teams` | 2,048 bytes each | [Sign-in](sign-in.md) |
| `metadataGrants` context field | 4 KiB | [Authorizer](authorizer.md) |
| In-memory decision cache | 1,000 entries, 300 seconds | [Authorizer](authorizer.md) |
| Resource-attribute cache | 1,000 entries and 300 seconds in memory, 3,600 seconds in DynamoDB | [Authorizer](authorizer.md) |
| Access and ID token lifetime | 1 hour | [Sign-in](sign-in.md) |
| Web client refresh token lifetime | 30 days | [Sign-in](sign-in.md) |
| Password-reset throttle | 5 requests per second (burst 10) on `request`, 10 (burst 20) on `confirm` | [Sign-in](sign-in.md) |
| Password-reset limit per source IP | 20 per 5 minutes at CloudFront | [Sign-in](sign-in.md) |

## Operations

- The authorizer writes a structured `Audit event` log line for every decision and publishes an
  `AuthorizationDecision` event. See [events](events.md).
- The custom metric `UnprovenServiceCall` (namespace `MediaLake/Authorizer`, dimension
  `ServiceId`) counts calls from a service exempted in `CALLER_PROOF_REQUIRED` that sent no usable caller proof.
- The password-reset function publishes the counts `PasswordResetRequested`,
  `PasswordResetNotSent`, `PasswordResetThrottled`, `PasswordResetInvalidCode`,
  `PasswordResetCompleted` and `PasswordResetOriginRejected`.
- A failed deploy of the authorizer rolls back the whole `ApiStack`, because every request passes
  through it.
- API Gateway answers `AuthorizerDependencyFailure` with HTTP 503 and `Retry-After: 2`. A rise in
  503 responses points to a failed run lookup, a failed caller-proof verification or a failed
  role-tag lookup.
- General operating procedures are in the operations runbook (`openwiki/runbooks/runbook-operations.md`).

## Related

- [API keys](api-keys.md)
- [Authentication strategies](strategies.md)
- [Authorizer](authorizer.md)
- [Sign-in and password reset](sign-in.md)
- [Events](events.md)
- [Architecture](architecture.md)
- [API](api.md)
- [Authentication and authorization](../../concepts/authentication-authorization.md)
- [Tenancy](../../concepts/tenancy.md)
- [API runtime](../../concepts/api-runtime.md)
- [Permissions](../permissions/overview.md)
- [Audit](../audit/overview.md)
