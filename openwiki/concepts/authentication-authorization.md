---
type: Platform Concept
title: Authentication and Authorization (Observed)
description: 'The API Gateway custom authorizer tries three strategies in order: JWT, IAM and API key.'
status: stable
generated: { by: "kiro", at: "2026-10-22T04:22:19.911Z" }
verified:
- by: process:validate-okf
  at: '2026-09-03T00:00:00+00:00'
- by: process:okf-quality-audit
  at: '2026-09-06T21:36:00+00:00'
- by: process:okf-quality-audit
  at: '2026-09-07T20:01:32+00:00'
sources:
- id: backend-src-auth-custom-authorizer-handler-py
  title: backend/src/auth/custom_authorizer/handler.py
  resource: ../../backend/src/auth/custom_authorizer/handler.py
- id: backend-src-auth-custom-authorizer-route-permissions-py
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../backend/src/auth/custom_authorizer/route_permissions.py
- id: backend-src-auth-custom-authorizer-strategies
  title: backend/src/auth/custom_authorizer/strategies
  resource: ../../backend/src/auth/custom_authorizer/strategies
- id: backend-src-auth-custom-authorizer-avp-client-py
  title: backend/src/auth/custom_authorizer/avp_client.py
  resource: ../../backend/src/auth/custom_authorizer/avp_client.py
- id: frontend-src-features-auth
  title: frontend/src/features/auth
  resource: ../../frontend/src/features/auth
- id: infra-stacks-auth-stack-py
  title: infra/stacks/auth_stack.py
  resource: ../../infra/stacks/auth_stack.py
- id: infra-stacks-authorization-stack-py
  title: infra/stacks/authorization_stack.py
  resource: ../../infra/stacks/authorization_stack.py
id: concept-authentication-authorization
owners:
- media-platform
resource_refs:
- stack:AuthStack
- stack:AuthorizationStack
relationships:
- type: relates_to
  target: concept-api-runtime
  evidence: extracted
- type: relates_to
  target: concept-tenancy
  evidence: extracted
provenance:
  extracted:
  - The custom authorizer configures JWTStrategy, IAMStrategy and APIKeyStrategy.
  - After authentication, handler.py initializes Decision.DENY and only permits on affirmative route/AVP
    conditions.
  - ROUTE_PERMISSIONS contains 772 verb/path entries; resource attributes and Cedar/AVP clients are separate
    modules.
  - AuthStack and AuthorizationStack are instantiated in infra/app.py; frontend auth provider code exists
    under features/auth.
  inferred: []
---

# Authentication and Authorization (Observed)

## Authentication strategies

The API Gateway custom authorizer tries three strategies in order: JWT, IAM and API key. The
selected strategy produces a principal carrying principal type, tenant and authorization context.
Frontend Cognito/auth-provider behavior lives separately under `frontend/src/features/auth`.

## Service callers

A service call is identified by its signed identity proof (`X-ML-Identity-Proof`, a presigned
`sts:GetCallerIdentity`), not by its SigV4 signature, which API Gateway does not verify on a
custom-authorized method. The IAM strategy redeems the proof, binds the verified role by its
tags (`caller_binding.py`), and treats `X-Source-Service` only as a choice among the bound
service ids. Only services seeded with `allowOnBehalfOf` may act for a user. A service call
without a verified proof is refused.

The service id `entities-identity-review-apply` is bound to every
`EntityServiceStack` role through `ServiceIdentity.BY_STACK` (the `medialake:service-ids` tag,
as every entities id is) and seeded by `ApiStack._seed_service_registry` with the ceiling
`reviews:read` only. The entities `identity_review_apply` worker names it to read a decided
`identity.proposal` review back; the Reviews detail route lets a service principal holding
`reviews:read` read a review of the tenant in its proof without the participant check, and
nothing else (it cannot decide, comment or annotate).

One service id is not per stack: `release-flags-reader`
(`ServiceIdentity.RELEASE_FLAGS_READER`). Every role of a stack that deploys after the API
carries it beside the stack's own ids, and so do the search category roles and the Neptune
roles, so any platform function can read the release flags
(`POST /config/ofrep/v1/evaluate/flags`) whatever service it belongs to. It is seeded with an
empty ceiling, and the authorizer refuses it on every other route before the route table is
read (`route_permissions.release_flags_reader_may_call`), the permission-less routes
included. The stacks that deploy before the API carry no id
(`ServiceIdentity.NO_RELEASE_FLAG_READERS`).

## Coarse route authorization

The authorizer parses the method ARN, resolves a declared route requirement from
`ROUTE_PERMISSIONS`, and defaults to DENY after authentication. The table includes wildcard routes
and explicit `None` entries for sanctioned permission-less paths.

A few service-only routes also accept one other narrow capability at the edge,
`ROUTE_ALTERNATIVE_PERMISSIONS` (`get_alternative_permissions`): the authorizer allows a caller
that holds the route's capability or one of these. Today only `assets.live-sources:write`
(the `live-source-node` service id) opens `PUT /assets/{id}/media-timeline` and
`PUT /assets/{id}/source-renditions`, whose handlers then check that the request names the asset's
own connector. A caller holds `live-source-node` only as a pipeline role tagged
`ResourceType=live-source-pipeline-role` (its pipeline holds a node whose manifest declares that
service identity), which binds it to `pipeline-node` and `live-source-node` in its own tenant
(`caller_binding.py`); it names `X-Source-Service: live-source-node` to act as the second.

## Fine-grained authorization

AVP/Cedar integration, resource-attribute resolution and route-specific checks are separate layers.
A positive coarse route capability is not necessarily the final resource authorization decision.
For example, some routes enforce tenant-admin, ownership or state checks in-handler.

### Collection access

A collection is the one resource whose access level the authorizer computes itself. It reads the
collection's row and the rows of its ancestors from Auth's `authz-projection` table (one `GetItem`
and one `BatchGetItem`), and decides the caller's level with the shared pure function in
`shared_utilities.collection_access`, which handles inheritance down the path, grant expiry, the
tenant-wide grant (only while the tenant setting `collections.tenant_wide_grants_enabled` is on),
deleted ancestors and the owner's level by team role. Cedar receives only `access_level`
(and `route_scoped` on a route that names no collection instance), and a Cedar forbid denies any
action on a collection instance whose level is `none` or absent. A caller is a collections tenant
admin when their permissions grant `collections:admin` by the platform grammar (`*:*`,
`collections:*` and `*:admin` included), the same predicate the Collections service uses. A
missing row is not found, with one exception: when a row on the path (the collection or an
ancestor) has not arrived yet (a create answers about a second before it does, so a parent and a
child created together both lack one), the authorizer makes one strongly consistent `GetItem` on
the Collections table for each missing row, at most 5 per decision, and runs the same decision
over all the rows. A tenant with an erasure marker gets no fallback, a collection or ancestor that
is missing or deleted in the Collections table too is denied as before, so is a path with more
than 5 missing rows, the decision is never cached and each use emits the
`CollectionAccessProjectionFallback` metric (see
[the fallback](../domains/auth/authorizer.md#collection-access-fallback)). The decision cache
key holds the id, `version` and `path_version` of every row used, so a revoke is visible at the next
request once the row projects. The WebSocket subscribe check and the access-revocation function use the same reader and
function. See [Auth authorizer](../domains/auth/authorizer.md#collection-access) and
[Collections sharing](../domains/collections/sharing.md).

## Service callers on CUSTOM methods

A SigV4 call reaches the IAM strategy when its `Authorization` header starts with
`AWS4-HMAC-SHA256`. The strategy identifies the caller by its verified identity proof, and the
service seeded with `requireSignedIdentity` (always true) must present one. A tenant-scoped role
(pipeline node, trigger, connector Worker) takes its tenant from the role, and an `X-Tenant-ID`
that names another tenant is refused. A platform service acts across tenants and names the tenant
in `X-Tenant-ID`. The route is granted only if the service's ceiling (`SERVICE#{id}`, seeded by
`ApiStack._seed_service_registry`) holds the route's capability.

- **`agents-run-contract`** (both AgentCore runtimes) is the one identity whose tenant does not
  come from `X-Tenant-ID`: the strategy accepts it only on `POST agents/runs/{runId}/context` and
  `.../events`, looks the run up (agents table GSI3) and uses the run's tenant, refusing an `X-Tenant-ID`
  that differs. A lookup fault or miss raises `DependencyError` (503 with Retry-After).
- `agents.runs` and `agents.tasks` are service-only capabilities: only the `agents-run-contract`
  and `pipeline-node` ceilings hold them, and no seeded role does.
- The teams and agents service routes (`/teams/{proxy+}`, `/agents/{proxy+}`) use this path;
  see the teams and agents domain concepts.

## Gateway tool calls (agents and MCP clients)

Tool calls through the AgentCore Gateway (the interface agent, and external MCP clients) reach the
API as SigV4 from the Gateway role, so the IAM strategy resolves the `agents-runtime` service and
reads the user from the headers the Gateway REQUEST interceptor writes from the validated Cognito
token (`X-Tenant-ID`, `X-User-ID`, `X-User-Groups`, `X-User-Permissions`).

- **Effective permissions = service ceiling ∩ the user's `custom:permissions`.** Empty user
  permissions mean none, the same as the JWT strategy gives that user in the browser. So an agent
  or MCP client may read and write exactly what its user may, and never more than the ceiling
  seeded on `SERVICE#agents-runtime`.
- **The interceptor writes every propagated header on every call**, `""` when the token lacks the
  claim. The Gateway forwards a client-sent allowlisted header that the interceptor does not
  return, so omitting one would let the caller choose it.
- **An actor header outside the SigV4 signature is refused**; unsigned permissions or teams count
  as none.
- **External MCP clients** (Claude Desktop, Claude Code, Amazon Quick) sign in through the interim
  OAuth front (`backend/src/mcp_oauth_front`, `McpAccessStack`, served at `/oauth/*` and
  `/.well-known/oauth-*` on the UI domain). The front identifies the client by family (CIMD
  URL for Claude, registered DCR for Quick) and maps it to a per-family Cognito app client, so the
  token that reaches the Gateway is a normal Cognito token for a known client; the interceptor
  propagates the family as `X-MCP-Client`. A refused refresh (`refresh_rejected`) alarms per
  family: with rotation on, a replayed refresh token is the only way to produce a run of them,
  and Cognito does not revoke the family on reuse.


- `assets/domain/resolve_authz.py::authorize_resolution` returns `True`: resolve and download
  access is decided at the API edge (`assets:read` / `assets:download`) and by the tenant-scoped
  asset lookup, not per representation.
- A route absent from the declared registry should be treated as a deployment/runtime risk and
  tested against the authorizer matcher.
- This concept does not infer policy semantics from legacy authorization prose; inspect Cedar/AVP
  code and generated policy artifacts for a specific action/resource decision.

## Related

* relates to [API Runtime Contract (Observed)](api-runtime.md)
* relates to [Tenant Scoping and Shared System Partitions](tenancy.md)
