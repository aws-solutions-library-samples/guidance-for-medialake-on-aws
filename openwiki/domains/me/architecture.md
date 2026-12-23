---
type: Domain Reference
title: Me architecture
description: The components of the Me service, what triggers each function, the stores it uses, its
  IAM boundary, and code-derived structural facts.
status: draft
owners:
- media-platform
resource_refs:
- domain-layer:domain-me
sources:
- id: users-service-stack
  title: infra/stacks/users_service_stack.py
  resource: ../../../infra/stacks/users_service_stack.py
- id: me-api-handler
  title: backend/src/me/api/handler.py
  resource: ../../../backend/src/me/api/handler.py
- id: me-erase-worker
  title: backend/src/me/workers/erase_user_data/handler.py
  resource: ../../../backend/src/me/workers/erase_user_data/handler.py
- id: me-domain-events
  title: backend/src/me/domain/events.py
  resource: ../../../backend/src/me/domain/events.py
- id: buffered-subscription
  title: infra/constructs/data/buffered_subscription.py
  resource: ../../../infra/constructs/data/buffered_subscription.py
- id: lambda-profiles
  title: infra/constructs/compute/lambda_profiles.py
  resource: ../../../infra/constructs/compute/lambda_profiles.py
provenance:
  extracted:
  - '20 HTTP route(s) parsed from @app.<verb>() decorators (verb+path).'
  - '5 event class(es) defined in domain/events.py; 4 class(es) confirmed emitted via a direct publish_event(Class(...)) call.'
  - 'Emission mechanisms detected: direct_publish_event_class.'
  - '1 worker directory/directories with handler.py.'
  inferred:
  - The components, triggers and stores of the Me service.
---

# Me architecture

## Components

```mermaid
flowchart LR
    client[API clients] --> gw[API Gateway]
    gw -- /me/{proxy+} --> api[Me API function]
    gw -- identity routes --> usersfn[Users API function]
    api --> table[(me table)]
    api --> bus{{Event bus}}
    bus -- TenantDeletionRequested, MemberRemoved, UserDeleted --> sub[Buffered subscription]
    sub --> queue[[me-erase-user-data queue]]
    queue --> worker[Erasure worker]
    queue -. failures .-> dlq[[Dead-letter queue]]
    worker --> table
    worker -- TenantDataErased --> bus
```

The diagram shows the two functions of the service, the table they share, the bus they publish to,
and the queue that carries deletion events to the erasure worker.

`UsersServiceStack` deploys the service together with the Users service. It creates the `me` table,
the Me API function and the erasure worker, and it routes the identity paths under `/me` to the
Users function.

| Component | Code | Role |
|---|---|---|
| Me API function `me-api` | `backend/src/me/api/` | Serves the preferences routes under `/me`. The function runs Python 3.13 on the API profile of 512 MB and 35 seconds, with SnapStart and no provisioned concurrency. |
| Erasure worker `me-erase-user-data-worker` | `backend/src/me/workers/erase_user_data/` | Deletes preferences on deletion events. The function uses the background profile of 1,024 MB and 5 minutes. |
| `me` table | Created in `UsersServiceStack` | Stores every record of the service. |
| Domain layer `domain-me` | `backend/src/me/domain/` | Holds the event classes, which both functions import. |

The Me API function has the resource `me` with its proxy. It declares no method on the `/me` root,
because the Users function serves `GET` and `PATCH` there. API Gateway selects an explicit resource
over the proxy, so only the paths in `IDENTITY_ROUTES_ON_ME` go to Users.

A middleware on every Me route requires a user principal with a non-empty user identifier. The health
route `/me/health` is exempt, so that platform probes can call it.

## Workers

| Worker | Trigger | Purpose |
|---|---|---|
| `erase_user_data` | Queue `me-erase-user-data`, fed by `TenantDeletionRequested`, `MemberRemoved` and `UserDeleted` | Delete a person's, a member's or a tenant's preferences and acknowledge tenant erasure. |

## Stores

| Store | Contents | Access |
|---|---|---|
| `me` table | Settings, favorites and markers, recent assets, search history, saved searches. | Read and write for the Me API function and the erasure worker. |

The table uses `PK` and `SK`, on-demand billing, point-in-time recovery and TTL on the attribute
`ttl`. It has no secondary index and no stream. See [data model](overview.md#data-model).

## IAM boundary

The Me API function receives read and write access to the `me` table and permission to put events on
the application bus. It has no access to the users table, Cognito or other services. The erasure
worker receives the same two grants.

## Related

- [Overview](overview.md)
- [Events](events.md)
- [API](api.md)

---

Every section from here to the end of the page is derived from the code by
`tools/knowledge/refresh_structural_facts.py` and is not edited by hand.

## Structural facts

<!-- generated:facts:begin -->
## HTTP API (20 routes, verified from decorators)

- **GET** (7): `/me/favorites`, `/me/recent-assets`, `/me/saved-searches`, `/me/search/history`, `/me/settings`, `/me/spaces/<space_id>/prefs`, `/me/spaces/<space_id>/prefs/<key>`
- **POST** (4): `/me/favorites`, `/me/recent-assets`, `/me/saved-searches`, `/me/search/history`
- **PUT** (1): `/me/spaces/<space_id>/prefs/<key>`
- **PATCH** (1): `/me/settings`
- **DELETE** (7): `/me/favorites/<item_type>/<item_id>`, `/me/recent-assets`, `/me/recent-assets/<asset_id>`, `/me/saved-searches/<saved_search_id>`, `/me/search/history`, `/me/search/history/<history_id>`, `/me/spaces/<space_id>/prefs/<key>`

## Events

Defined in `domain/events.py` (5): `SettingsUpdated`, `FavoriteAdded`, `FavoriteRemoved`, `RecentAssetsCleared`, `TenantDataErased`.

Confirmed emitted via direct `publish_event(Class(...))` (4): `FavoriteAdded`, `FavoriteRemoved`, `RecentAssetsCleared`, `SettingsUpdated`.

## Worker directories with handler.py (1)

`erase_user_data`

Trigger type (queue/stream/schedule/rule) is not inferred from the name; check the CDK event source.

## Python domain modules (1)

`events`

## shared_utilities imports (AST)

`(root)`, `events`, `exceptions`, `health_route`, `models`, `request_context`, `space_manifest`, `tenant_keys`
<!-- generated:facts:end -->
