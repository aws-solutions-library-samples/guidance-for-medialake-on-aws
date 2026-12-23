---
type: Domain Overview
id: domain-me
title: Me
description: The Me service stores what a person chooses about how they use the product, which is
  their settings, favorites, recent assets, search history, saved searches, per-Space preferences
  and the last-used Space.
status: draft
owners:
- media-platform
resource_refs:
- domain-layer:domain-me
sources:
- id: backend-src-me
  title: backend/src/me
  resource: ../../../backend/src/me
- id: me-api-handler
  title: backend/src/me/api/handler.py
  resource: ../../../backend/src/me/api/handler.py
- id: me-api-repository
  title: backend/src/me/api/repository.py
  resource: ../../../backend/src/me/api/repository.py
- id: me-api-models
  title: backend/src/me/api/models.py
  resource: ../../../backend/src/me/api/models.py
- id: me-erase-worker
  title: backend/src/me/workers/erase_user_data/handler.py
  resource: ../../../backend/src/me/workers/erase_user_data/handler.py
- id: users-service-stack
  title: infra/stacks/users_service_stack.py
  resource: ../../../infra/stacks/users_service_stack.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
- id: deploy-config-models
  title: infra/config/models/yaml_models.py
  resource: ../../../infra/config/models/yaml_models.py
---

# Me

## Purpose

The Me service stores what a person chooses about how they use Media Lake: their appearance,
language and time zone, onboarding progress, favorites, recently opened assets, search history,
saved searches, per-Space preferences and the last-used Space. It never stores identity, access or tenant membership. Those belong to the
[Users](../users/overview.md) and [Tenants](../tenants/overview.md) domains.

## Responsibilities

The service owns:

- the settings namespaces `appearance`, `localization` and `onboarding`, and their defaults;
- favorites of assets, collections, workflows, entities and searches;
- the recent-assets list that backs the dashboard widget;
- search history, which expires after 90 days, and named saved searches;
- per-Space preferences: one free-form JSON item per person, Space and key, at most 16 KB each and
  200 per person and Space; the shell keeps the last-used Space in the reserved Space id `shell`,
  under the key `last-space`;
- the erasure of all of the above when a person, a membership or a tenant goes away.

It does not own:

| Concern | Owner |
|---|---|
| Profile, display name, account, password change, tenant list, active tenant, assistant context | [Users](../users/overview.md) |
| Tenant membership and tenant deletion | [Tenants](../tenants/overview.md) |
| Running a search and ranking results | [Search](../search/overview.md) |
| What a favorited, recent or searched item contains | The domain that owns the item, for example [Assets](../assets/overview.md) |
| The audit trail of Me events | [Audit](../audit/overview.md) |

The URL space `/me` is shared with Users. API Gateway routes `/me`, `/me/account`,
`/me/account/change-password`, `/me/tenants`, `/me/active-tenant` and `/me/assistant-context` to the
Users function, and every other path under `/me` to the Me function.

## Key concepts

| Term | Meaning |
|---|---|
| Settings namespace | A named group of settings stored as one attribute with its own revision: `appearance`, `localization` or `onboarding`. |
| Personal namespace | A namespace that follows the person across tenants: `appearance` and `localization`. |
| Tenant namespace | A namespace stored per person and tenant: `onboarding`. |
| Saved namespaces | The namespaces the person has written at least once. The settings response lists them in `savedNamespaces`. |
| Favorite | A person's mark on one item, identified by item type and item identifier. |
| Favorite marker | A second row, written with each favorite, that gives a direct lookup and a duplicate guard. |
| Recent asset | The latest view or edit of an asset by the person, with a snapshot of its name and media type. |
| Search history entry | One executed search, kept for 90 days. |
| Saved search | A named search with its query, optional search profile and filter selections. |
| Sortable identifier | `{reverse epoch milliseconds}_{uuid}`, used as the suffix of the sort key so that newer rows sort first. |

Tenancy is defined in [Tenancy](../../concepts/tenancy.md).

## Architecture

```mermaid
flowchart LR
    client[Web application] --> gw[API Gateway /me]
    gw --> api[Me API function]
    gw --> users[Users API function]
    api --> table[(me table)]
    api --> bus{{Event bus}}
    bus --> audit[Audit]
    bus -- TenantDeletionRequested, MemberRemoved, UserDeleted --> queue[[me-erase-user-data queue]]
    queue --> worker[Erasure worker]
    worker --> table
    worker -- TenantDataErased --> bus
```

The diagram shows the Me API function reading and writing the `me` table, the events that reach the
audit trail, and the erasure worker that consumes deletion events through a queue and acknowledges
tenant erasure on the bus.

The Me API and the erasure worker are deployed by `UsersServiceStack`. Their components, triggers and
IAM boundary are described in [architecture](architecture.md).

## Data model

The service stores one DynamoDB table, `me`, in single-table form with the keys `PK` and `SK`. Every
record belongs to one person. Records that depend on the tenant live in the partition
`TENANT#{tenant}#USER#{user}`. The two personal settings namespaces live in the partition
`USER#{user}`.

```mermaid
erDiagram
    PERSON_SETTINGS ||--o| PERSON_TENANT_SETTINGS : "same person"
    PERSON_TENANT_PARTITION ||--o| PERSON_TENANT_SETTINGS : holds
    PERSON_TENANT_PARTITION ||--o{ FAVORITE : holds
    FAVORITE ||--|| FAVORITE_MARKER : "guarded by"
    PERSON_TENANT_PARTITION ||--o{ RECENT_ASSET : holds
    PERSON_TENANT_PARTITION ||--o{ SEARCH_HISTORY_ENTRY : holds
    PERSON_TENANT_PARTITION ||--o{ SAVED_SEARCH : holds
    PERSON_SETTINGS {
        string partition_key PK "USER#user"
        string SK "SETTINGS"
        map appearance
        map localization
    }
    PERSON_TENANT_SETTINGS {
        string partition_key PK "TENANT#tenant#USER#user"
        string SK "SETTINGS"
        map onboarding
    }
    FAVORITE {
        string SK "FAV#reverse_ms#item_type#item_id"
        string favorite_id
        string item_type
        string item_id
    }
    FAVORITE_MARKER {
        string SK "FAVKEY#item_type#item_id"
        string favorite_sk
    }
    RECENT_ASSET {
        string SK "RECENT#ASSET#asset_id"
        string viewed_at
    }
    SEARCH_HISTORY_ENTRY {
        string SK "SEARCHHIST#sortable_id"
        number ttl
    }
    SAVED_SEARCH {
        string SK "SAVEDSEARCH#sortable_id"
        string name
    }
```

The diagram shows the records of one person: the settings items, and the partition for one tenant that
holds favorites with their markers, recent assets, search history and saved searches.

| Partition key | Sort key | Record |
|---|---|---|
| `USER#{u}` | `SETTINGS` | The `appearance` and `localization` namespaces, each with a `rev_<namespace>` revision. |
| `TENANT#{t}#USER#{u}` | `SETTINGS` | The `onboarding` namespace with its revision. |
| `TENANT#{t}#USER#{u}` | `FAV#{reverse_ms}#{item_type}#{item_id}` | A favorite with `favorite_id` (a UUID), `item_id`, `item_type`, `added_at` and optional `metadata`. |
| `TENANT#{t}#USER#{u}` | `FAVKEY#{item_type}#{item_id}` | The favorite's marker, with the favorite's sort key and the same identity fields. |
| `TENANT#{t}#USER#{u}` | `RECENT#ASSET#{asset_id}` | A recent asset with `action`, `viewed_at`, `name` and `asset_type`. |
| `TENANT#{t}#USER#{u}` | `SEARCHHIST#{sortable_id}` | A search history entry with `query`, `executed_at`, optional `profile_id`, `result_count` and `filters`, and a `ttl`. |
| `TENANT#{t}#USER#{u}` | `SAVEDSEARCH#{sortable_id}` | A saved search with `name`, `query`, `created_at`, optional `profile_id` and `filters`. |
| `TENANT#{t}#USER#{u}` | `SPACEPREF#{space_id}#{key}` | One preference: `value_json` (the value as compact JSON text) and `updated_at`. Neither the Space id nor the key holds a `#`, so the prefix `SPACEPREF#{space_id}#` names one Space exactly. |

The Space id and the key of a preference arrive in the path still percent-encoded (API Gateway keeps the escapes and Powertools does not decode them); the routes decode each once, then check it (`_from_path` in `backend/src/me/api/routes/space_preferences.py`).

`reverse_ms` is `9999999999999` minus the epoch time in milliseconds, so an ascending query returns the
newest row first. The history and saved-search identifiers returned by the API are the
sortable identifiers, which are also the sort-key suffix. Business attributes use snake_case.
Structural keys use upper case.

Retention and deletion:

- Search history rows carry a `ttl` of 90 days in epoch seconds, and the table has TTL enabled on
  the `ttl` attribute. DynamoDB removes expired rows later than their expiry, so the list route
  filters out rows whose `ttl` has passed.
- Favorites, recent assets (apart from the cap), saved searches and settings have no expiry.
- The erasure worker deletes a person's rows when a person, a membership or a tenant is removed. See
  [events](events.md). It deletes the whole partition, so Space preferences go with it.
- Table settings come from the shared table construct: on-demand billing, point-in-time recovery
  and AWS-managed encryption. The removal policy comes from the stack's configuration.

Other services do not read the table. The Me API is the only reader and writer besides the erasure
worker. The frontend keeps a local copy of appearance, language and time zone for signed-out pages
and treats the stored settings as authoritative after sign-in; see [settings](settings.md).

Space preferences are served by `GET /me/spaces/{spaceId}/prefs` (list by key prefix, paginated) and
`GET`, `PUT` and `DELETE /me/spaces/{spaceId}/prefs/{key}`. A write over 16 KB answers 413, a 201st
new key in a Space answers 409, a missing item answers 404, and a bad Space id, key or prefix
answers 400. The four routes need no permission beyond being signed in as a user. The 200-item limit
is checked by a prefix count before the write, so two simultaneous first writes can end a few items
over it.

The Agents Space (`extensions/spaces/agents/`) keeps one such item per chat, with the key `tabs:<sessionId>`, holding that chat's results-tab layout in a compact form; a test (`agentsTabRulesChecks.test.ts`) pins the largest item the tab caps allow under the 16 KB limit. Deleting a chat in the Agents Space deletes its item (`useDeleteSpacePreference`); a failed delete leaves an orphan that is never read again.

## Interfaces

| Interface | Reference |
|---|---|
| HTTP API, `/me` preferences routes | [API](api.md) |
| Events published and consumed | [Events](events.md) |
| Behaviour of settings | [Settings](settings.md) |
| Behaviour of favorites, recent assets, search history and saved searches | [Lists](lists.md) |
| Permissions | `backend/src/auth/custom_authorizer/route_permissions.py` |

Error codes that every route can return are defined in `layers/shared-utilities/python/shared_utilities/exceptions.py`.
The codes specific to the service are `DUPLICATE_FAVORITE` and the validation messages documented on
[settings](settings.md) and [lists](lists.md).

Every Me route has no capability requirement at the API edge, so the authorizer allows it for any
authenticated caller. When Cedar authorization is enabled, the authorizer asks Cedar whether the
caller may act on the caller's own `MediaLake::UserProfile`, with the action `read` for GET and `update`
for every other method. The Me function rejects, with `403 FORBIDDEN`, any caller that is not a
user principal, because every repository call keys on the user identifier. The one exception is
`GET` `/me/health`, which requires the `platform.observability:read` permission.

## Configuration

The service has no deploy-time configuration block in `infra/config/models/yaml_models.py`. It is
deployed whenever `UsersServiceStackProps.deploy_me_api` is true, which is the default.

| Setting | Value | Source |
|---|---|---|
| `ME_TABLE_NAME` | The `me` table name, set on the API function and the erasure worker. | `infra/stacks/users_service_stack.py` |
| `deploy_me_api` | `true` by default; `false` omits the Me API function. | `UsersServiceStackProps` |
| Theme default | `slate`, mode `dark`. | `backend/src/me/api/models.py` |
| Language default | `en`; the accepted values are `en` and `fr`. | `backend/src/me/api/models.py` |

The defaults for every settings key are listed on [settings](settings.md). The default theme must
equal the frontend's default theme identifier, because the frontend applies whatever the service
returns.

## Dependencies

| Calls | For |
|---|---|
| DynamoDB `me` table | All records. |
| EventBridge application bus | Publishing the events listed in [events](events.md). |

| Called by | For |
|---|---|
| The web application | Every route in [API](api.md). |
| EventBridge, through a queue | Deletion events for the erasure worker. |
| The audit domain | Reads every `media-lake.` event, including those of this service. |

The Me function holds no access to the users table, Cognito or any other service.

## Security and tenancy

- Every route derives the person and the tenant from the request context. No route accepts a user
  identifier or a tenant identifier from the request, so a caller reaches only the caller's own
  partition. A request without a tenant fails with `401 UNAUTHORIZED`.
- Pagination cursors are bound to the caller's partition. A cursor that does not decode or that
  names another partition is rejected with `400 VALIDATION_ERROR` and the field `cursor`. A
  favorites cursor must also name a favorite row.
- The function role holds read and write access to the `me` table and permission to publish events,
  and nothing else. The erasure worker holds the same two grants.
- The API logs requests with `log_event=False`, so the bearer token and the request body do not
  reach the log.
- Settings, favorites and searches can contain personal data, for example query text. Query text is
  stored as typed. History expires after 90 days.
- Personal settings are per person and span tenants. Everything else is per person and tenant, so a
  person who joins a second tenant starts with no favorites, recents, searches or onboarding
  progress there.

## Limits

| Limit | Value |
|---|---|
| Recent assets kept per person and tenant | 50 |
| Recent assets returned per request | 1 to 50, default 20 |
| Favorites per page | 1 to 100, default 50 |
| Item identifiers in one favorite lookup | 100 distinct, non-blank |
| Search history per page | 1 to 100, default 25 |
| Saved searches per page | 1 to 100, default 50 |
| Search history retention | 90 days |
| Query text length | 500 characters |
| Saved search name length | 1 to 120 characters |
| Serialized filter selections of one search | 8 KiB |
| Attempts for one settings write | 5 |
| Entries in one onboarding map in a patch | 100 |

Favorites, search history entries within 90 days and saved searches have no per-person count cap.
Further limits for each area are on [settings](settings.md) and [lists](lists.md).

## Operations

- Every preferences route emits a CloudWatch count metric named for the operation, for example `GetSettings`,
  `AddFavorite` or `ClearSearchHistory`, through Powertools metrics.
- The erasure worker emits `TenantPreferencesErased`, `PreferencesErased` and
  `MalformedRecordsDropped`.
- The erasure queue has a dead-letter queue, a depth alarm named
  `{prefix}-{env}-me-erase-user-data-dlq-depth`, an escalated alarm named
  `{prefix}-{env}-me-erase-user-data-dlq-escalated`, and a backlog alarm named
  `{prefix}-{env}-me-erase-user-data-backlog-age`. The backlog alarm fires when the oldest message is
  older than 300 seconds for three consecutive periods.
- `GET` `/me/health` runs a `describe_table` probe against the `me` table and reports the result in the
  platform health format.
- A failed event publication is counted by the shared `PublishFailed` metric in the
  `MediaLake/Events` namespace. The Me API publishes without an outbox, so a refused event is not
  retried.

## Related

- [Settings](settings.md)
- [Lists](lists.md)
- [Events](events.md)
- [API](api.md)
- [Architecture](architecture.md)
- [Users](../users/overview.md)
- [Tenants](../tenants/overview.md)
- [Tenancy](../../concepts/tenancy.md)
- [Domain layering](../../concepts/domain-layering.md)
- [API runtime](../../concepts/api-runtime.md)
