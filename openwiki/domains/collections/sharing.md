---
type: Domain Topic
title: Collections sharing and access
description: How the Collections service decides what a caller may do on a collection, how grants, inherited access, tenant-wide grants and ownership transfer work, and how a move changes who can read.
status: draft
owners:
- media-platform
sources:
- id: collections-shared-access
  title: layers/shared-utilities/python/shared_utilities/collection_access.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/collection_access.py
- id: collections-access
  title: backend/src/collections/domain/access.py
  resource: ../../../backend/src/collections/domain/access.py
- id: collections-item-access
  title: backend/src/collections/domain/item_access.py
  resource: ../../../backend/src/collections/domain/item_access.py
- id: collections-grants-service
  title: backend/src/collections/domain/grants_service.py
  resource: ../../../backend/src/collections/domain/grants_service.py
- id: collections-grants-routes
  title: backend/src/collections/api/routes/grants.py
  resource: ../../../backend/src/collections/api/routes/grants.py
- id: collections-presenters
  title: backend/src/collections/api/presenters.py
  resource: ../../../backend/src/collections/api/presenters.py
- id: collections-team-roles
  title: backend/src/collections/infra/team_roles.py
  resource: ../../../backend/src/collections/infra/team_roles.py
- id: collections-directory-client
  title: backend/src/collections/infra/directory_client.py
  resource: ../../../backend/src/collections/infra/directory_client.py
- id: collections-tenant-settings
  title: backend/src/collections/infra/tenant_settings.py
  resource: ../../../backend/src/collections/infra/tenant_settings.py
- id: authorizer-collection-authz
  title: backend/src/auth/custom_authorizer/collection_authz.py
  resource: ../../../backend/src/auth/custom_authorizer/collection_authz.py
- id: access-cases
  title: contracts/auth/collection-access.cases.json
  resource: ../../../contracts/auth/collection-access.cases.json
---

# Collections sharing and access

## Overview

Every collection has one owner and a set of grants. A grant gives a user, a team or the whole
tenant a level on the collection, and by default on every collection below it. One pure function
decides a caller's access from the collection row and the rows of its ancestors. The Collections
service, the custom authorizer and the WebSocket subscription check run that function, and a shared
fixture file keeps the copies in agreement. The service never takes a decision from index data.

## Rules and behaviour

### Levels

The grantable levels, in ascending order, are `viewer`, `contributor`, `editor` and `admin`. A
caller can also hold `owner`, which a grant cannot confer. Each level includes the ones before it.

| Level | What it allows |
|---|---|
| `viewer` | Read the collection, its children, ancestors, grants, rules and items. Favorite it. Read its cover. Run an action whose `requires` is a read permission. |
| `contributor` | Add, remove, restore and reorder items. Create a collection under it. Move a collection into it. |
| `editor` | Rename it, edit its metadata, change its cover, move it, create and change its rules, upgrade its type. |
| `admin` | Share it: add and remove grants, and switch inheritance. |
| `owner` | The same as `admin`. A user owner can also delete, recover and transfer the collection. |

Deleting, recovering and transferring ownership follow a narrower rule than `admin`. They need the
owner, the owner or admin of the owning team, or a tenant admin. A granted `admin` can do none of
them.

### The decision

The decision takes the caller, the collection's row followed by its ancestors, the current time and
the tenant setting for tenant-wide grants.

1. A tenant admin, a caller who holds `collections:admin`, has `admin` and may delete.
2. The owner counts. A user owner has `owner` and may delete. A caller who belongs to the owning
   team gets a level from the caller's role in that team: `owner` and `admin` give `admin` and
   the right to delete, `member` gives `editor`, `viewer` gives `viewer`. A tenant owner confers
   nothing on anyone.
3. The function then collects every active grant that matches the caller, on the collection and on
   each ancestor reached while `inherit` holds. A grant matches a user by id, a team by any team
   the caller belongs to, and the tenant by the tenant-wide grant. The caller's level is the
   highest of the owner level and these grants.
4. The walk stops at the first collection whose `inherit` is false. That collection's own grants
   count and its ancestors' do not. A child can raise access and never lower it.
5. A grant is active when it has no `expiresAt` or the time is in the future. A value that does
   not parse is expired. A tenant-wide grant counts only while the tenant setting is on, and never
   confers more than `editor`.
6. A deleted collection, or one with a deleted ancestor, is found only by a caller who may delete
   it, so that the collection can be recovered. Every other caller gets not found. A purged or
   unknown status is found by nobody.
7. The rows must form a path. A missing ancestor makes the collection not found, except for a
   tenant admin. A row that names another tenant is never visible.

A caller who cannot read a collection gets `COLLECTION_NOT_FOUND`, never `FORBIDDEN`, so the
existence of the collection does not leak. A caller who can read it and lacks a level gets
`FORBIDDEN`.

The service builds the ancestor chain by following `parent_id` among the rows named by the
collection's `path`. It reads every row from the table with a strongly consistent read. A response
carries `myPermission`: the caller's `level`, the ancestor that supplied it (`sourceId`, null for
ownership, a direct grant or the admin role), `inherited`, and `canDelete`. It carries
`shareCount`, the number of grants, and never the grants themselves.

### Team roles

The request context lists a caller's teams without their roles. The service asks the Teams
service for the caller's role in each team, up to 25 teams, with a signed call to the team admin
check route, and caches each answer for the request. A team admin is `admin` and any other team
member is `member`. A team that cannot be resolved, a call that fails and a role the access rule
does not know all give `member`, so a failed lookup never raises a level.

### The tenant-wide setting

The tenant setting `collections.tenant_wide_grants_enabled` defaults to on. It is read from the
tenant's settings through the Tenants API (`GET /tenants/{id}/settings`, a signed call) and cached
for 60 seconds per tenant. The authorizer and the WebSocket check read the same flag from the
tenant's configuration row, with the same default, failure value and cache time. A read that fails counts as off. While it is off, a new
tenant-wide grant is refused and existing ones stop counting. Their rows remain and the grants
list shows them as inactive.

### Grants

| Route | Behaviour |
|---|---|
| `GET /collections/{id}/grants` | Needs `viewer`. Lists the direct grants, then the grants inherited from ancestors that the caller can read, each with the ancestor's id and name. The walk stops where inheritance stops. The response also carries `inherit`, the owner, `tenantWideAllowed`, `grantCount`, the grant `limit` and the row `version`. A row shows `active: false` for an expired grant or an off tenant-wide grant. |
| `PUT /collections/{id}/grants/{granteeKind}/{granteeId}` | Needs the share level. Sets or changes the grant of a `user`, `team` or `tenant` grantee with a `level` and an optional `expiresAt`. |
| `DELETE /collections/{id}/grants/{granteeKind}/{granteeId}` | Needs the share level. Removes the grant, or fails with `GRANT_NOT_FOUND`. |
| `PUT /collections/{id}/inheritance` | Needs the share level. Sets `inherit`. |

A grant is written as a single key of one of the three maps, and for a user or a team the same
transaction writes the grantee row that the `by-grantee` index serves. The tenant-wide grantee is
the tenant itself: the path carries `tenant` or the tenant id. A tenant-wide grant of `admin` fails
with `TENANT_WIDE_LEVEL_TOO_HIGH`. A new grant while 100 grants are in effect fails with `GRANT_LIMIT_EXCEEDED`, while changing an existing grant never does. An expired grant does not count toward the 100 (and `grantCount` in the list counts only grants in effect), but it stays on the row until removed, so a collection also refuses a new grant when it holds 200 grants of any kind. A new user or team grant is checked against the tenant's own directory and fails with `GRANTEE_NOT_FOUND` (400) when the id is not a member. An id of another tenant gets the same answer, so nothing about other tenants is revealed. When the directory cannot answer, the grant is accepted, because a grant to a non-member gives nobody access.
`expiresAt` must be an ISO 8601 time in the future (`INVALID_EXPIRY`) and is stored in UTC.

Sharing a deleted collection fails with `COLLECTION_DELETED`.

### Ownership

`PUT /collections/{id}/owner` takes an `owner` (`kind` and `id`) and an optional `expectedVersion`.
It needs the owner, the owning team's owner or admin, or a tenant admin. A collection can pass
from a user to a user or a team, from a team to a user, and from the tenant to a user or a team.
Anything else fails with `OWNER_TRANSFER_NOT_ALLOWED`. A team target needs the caller's own
membership of that team or the tenant admin role (`NOT_TEAM_MEMBER`). A transfer to the current
owner returns the collection unchanged. Existing grants stay as they are.

A user who is removed or deleted, or a team that is deleted, hands its collections to another
owner or to the tenant. [Lifecycle](lifecycle.md) describes that, and the admin view that
reassigns an orphaned collection.

### People picker

`GET /collections/shareable-principals` lists users and teams that a collection can be shared
with. The service reads the Users and Teams services on its own identity, so a person who may
share but may not administer users still sees a list. Each entry holds an id and a display name,
and a user also holds an email. Each kind is limited to 500 entries, and `truncated` says that the
directory held more. `search` keeps entries whose name or email contains the text, ignoring case.
A directory that cannot be reached gives an empty list.

### Move preview

`GET /collections/{id}/move-preview?parentId=` shows who gains and loses access if the collection
moves under `parentId` (omit it for the root). It makes the move's own checks and writes nothing.
The service compares the access of every user and team that an ancestor grant names, on the old
path and on the new one, and of the tenant-wide grant. The response holds `gained` and `lost`,
each with a complete `count` and the first 20 entries ordered by kind and id, with `before` and `after` levels and
a name when the directory knows one. `tenantWide` shows the before and after level of everyone in
the tenant, or null when it does not change. The collection's own grants do not change, and the
descendants change in step with it, so they are not listed.

### Access outside the service

The relay publishes `CollectionAccessChanged` for every change of status, owner, parent, path,
`inherit` or a grant's level or expiry. The Auth service projects each event into its own table,
keeping only the newer row. The authorizer reads the collection's row and its ancestors' rows from
that table, never the Collections table, and passes the level to the policy engine. Its decision
cache key includes the version and path version of every row used, so a revocation shows as soon as
the new version is projected. A missing row, an unreadable table and an open circuit breaker all
deny.

### Pipeline callers

A pipeline node calls Collections as one of three callers. The authorizer decides which (see
[strategies](../auth/strategies.md)) and the request context carries it as `actor_kind`. It is read
only on a service principal with no user id.

| Caller | Decided as | Creates |
|---|---|---|
| A person (the run's starter, or a run-as user) | That person, with their own teams and grants. | A collection that person owns. |
| A run-as team | A `member` of exactly that team (`RUN_AS_TEAM_ROLE`): `editor` on what the team owns, plus the team's grants. It cannot delete or share through team ownership. | A collection the team owns. |
| The pipeline itself | `SERVICE_PUBLIC_LEVEL` (`editor`) and, while `SERVICE_PUBLIC_CAN_DELETE` holds, delete, on a collection shared with everyone. Every other collection is not found. | A collection the tenant owns, with a tenant-wide `editor` grant. |

A collection is shared with everyone when it, or an ancestor it inherits from, holds an active
tenant-wide grant and the tenant setting is on. The level of that grant does not limit the pipeline
itself: a `viewer` share still gives it `editor` and delete. Both constants live in
`collection_access.py`, so this policy changes in one place.

While tenant-wide sharing is off, the pipeline itself reaches nothing, and its create is refused
with `TENANT_WIDE_DISABLED`.

None of the three is a tenant admin, whatever permissions the call carries. A run-as team call that
does not name exactly one team is given an empty id, which every use case refuses.

The authorizer and the WebSocket check cannot see a caller's team role, so they treat every team
of the caller as `member`. A member of an owning team is an `editor` there, and delete or share
through team ownership is not recognised at the edge. The edge never computes a level higher than
the service does.

### Notifications

A user or team grant that is new, or changed in level or expiry, produces `CollectionGranted`
with the collection's name and the grantee. A tenant-wide grant notifies nobody. A removed grant
produces `CollectionGrantRevoked`, for the audit trail, with the reason `manual`, or `member_removed`, `user_deleted` or `team_deleted` when the
lifecycle worker removed it. An expired grant is not removed: access ignores it and it stays in
the list until someone removes it, so expiry emits no event.
See [events](events.md).

## Interfaces

| Route | Permission | Collection level |
|---|---|---|
| `GET /collections/{id}/grants` | `collections.grants:list` | `viewer` |
| `PUT /collections/{id}/grants/{granteeKind}/{granteeId}` | `collections.grants:add` | `admin` |
| `DELETE /collections/{id}/grants/{granteeKind}/{granteeId}` | `collections.grants:remove` | `admin` |
| `PUT /collections/{id}/inheritance` | `collections.grants:add` | `admin` |
| `PUT /collections/{id}/owner` | `collections:update` | Owner, owning team's owner or admin, or tenant admin |
| `GET /collections/{id}/move-preview` | `collections:update` | `editor` |
| `GET /collections/shareable-principals` | `collections.grants:add` | None |

The routes are in [API](api.md). The access fixtures are in `contracts/auth/collection-access.cases.json`.

## Errors

| Code | Status | Condition |
|---|---|---|
| `COLLECTION_NOT_FOUND` | 404 | The collection does not exist or the caller cannot read it. |
| `FORBIDDEN` | 403 | The caller can read the collection and lacks the level. |
| `COLLECTION_DELETED` | 409 | The collection is deleted. |
| `GRANT_NOT_FOUND` | 404 | The grantee holds no grant. |
| `GRANT_LIMIT_EXCEEDED` | 400 | The collection has 100 grants in effect, or 200 grants counting expired ones. |
| `GRANTEE_NOT_FOUND` | 400 | The user or team of a new grant is not in this tenant's directory. |
| `TENANT_WIDE_DISABLED` | 400 | The tenant setting is off. |
| `TENANT_WIDE_LEVEL_TOO_HIGH` | 400 | A tenant-wide grant above `editor`. |
| `INVALID_EXPIRY` | 400 | `expiresAt` is not a timestamp, or is not in the future. |
| `OWNER_TRANSFER_NOT_ALLOWED` | 400 | The owner kinds do not allow the transfer. |
| `NOT_TEAM_MEMBER` | 403 | The caller does not belong to the target team. |
| `VERSION_CONFLICT` | 409 | `expectedVersion` is stale, or the collection kept changing during a switch. |
| `VALIDATION_ERROR` | 400 | A grantee kind, id or level is not valid. |

## Limits

| Limit | Value |
|---|---|
| Grants per collection | 100 |
| Tenant-wide grant level | `editor` |
| People picker entries per kind | 500 |
| Names listed per side of a move preview | 20 |
| Teams resolved per request | 25 |
| Tenant setting cache | 60 seconds |
| Grantee id length | 128 characters |

## Related

- [Overview](overview.md)
- [Hierarchy](hierarchy.md)
- [Lifecycle](lifecycle.md)
- [Events](events.md)
- [Glossary](../../GLOSSARY.md)
