---
type: Domain Topic
title: Collections sharing and access
description: How a collection is owned, shared with users and teams, and checked per caller, including team roles, permission levels, expiry, ownership transfer, the people picker and favorites.
status: draft
owners:
- media-platform
sources:
- id: collections-validation
  title: backend/src/collections/domain/validation.py
  resource: ../../../backend/src/collections/domain/validation.py
- id: collections-services
  title: backend/src/collections/domain/services.py
  resource: ../../../backend/src/collections/domain/services.py
- id: collections-dependencies
  title: backend/src/collections/api/dependencies.py
  resource: ../../../backend/src/collections/api/dependencies.py
- id: collections-manage-members
  title: backend/src/collections/api/routes/manage_members.py
  resource: ../../../backend/src/collections/api/routes/manage_members.py
- id: collections-shareable-principals
  title: backend/src/collections/api/routes/shareable_principals.py
  resource: ../../../backend/src/collections/api/routes/shareable_principals.py
- id: collections-directory-client
  title: backend/src/collections/infra/directory_client.py
  resource: ../../../backend/src/collections/infra/directory_client.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
---

# Collections sharing and access

## Overview

Access to a collection has two layers. The custom authorizer checks the route permission, for
example `collections.items:add`, before the service runs. The service then checks what the caller
may do with the one collection, from who owns it, which team roles the caller holds and which
shares apply. This page describes the second layer.

## Rules and behaviour

### Ownership

A collection belongs to one user or one team. Creation without `ownerTeamId` makes the caller the
owner. Creation with `ownerTeamId` makes the team the owner and requires the caller to hold the
role `owner`, `admin` or `member` in that team, unless the caller is a tenant admin. Otherwise the
call fails with `NOT_TEAM_MEMBER`.

### Caller roles

The service builds the caller from the request context:

- The user id, and whether the caller is a tenant admin.
- A map from team id to role. The role comes from the `custom:team_roles` claim, a comma-separated
  list of `teamId:role` pairs. Every team that the context lists without a claim entry gets the
  role `member`. Roles are `owner`, `admin`, `member` and `viewer`.

### Capabilities

Five capabilities govern a collection. A caller holds a capability when any row of its column
applies.

| Capability | Tenant admin | User owner | Owning team role | Share at least |
|---|---|---|---|---|
| Read | Yes | Yes | Any role | `viewer` |
| Write contents (add, remove, replace, reorder items; place a collection under a parent) | Yes | Yes | `owner`, `admin`, `member` | `contributor` |
| Edit (update fields, rules, parent, cover art; evaluate rules) | Yes | Yes | `owner`, `admin`, `member` | `editor` |
| Share (add, change, remove members) | Yes | Yes | `owner`, `admin` | `admin` |
| Delete, recover and transfer ownership | Yes | Yes | `owner`, `admin` | Never |

A share never grants delete, recovery or transfer. A failed check returns `FORBIDDEN` (403) with
the message "Not permitted to {capability} this collection".

### Shares

- **Grants.** A share is a grant `{permission, shared_by, shared_at, expires_at}` stored in
  `shared_with_users` or `shared_with_teams`, keyed by the principal id.
- **Levels.** `viewer`, `contributor`, `editor` and `admin`, in ascending order. A level includes
  every level below it. An unknown level confers nothing.
- **Which grants apply.** A caller holds the highest level among the grant for their user id and
  the grants for every team they belong to, whatever their role in that team.
- **Expiry.** A grant whose `expires_at` has passed confers nothing. The service parses the
  timestamp. A value that is not a valid timestamp counts as expired.
- **Limit.** A collection holds at most 100 grants, users and teams together.

### Members

A member is the view of one grant. The routes under `/collections/{collectionId}/members` read and
write the sharing maps. Writing a member requires the share capability.

- **Add or change.** `POST` `/collections/{collectionId}/members` and
  `PUT` `/collections/{collectionId}/members/{principalId}` both write the grant. They replace a
  grant that exists for the same principal and type. `principalType` is `user` or `team` and
  defaults to `user`, so a caller who changes the grant of a team through the `PUT` route must send
  `principalType: team`. Without it the call writes a grant for a user with that id.
- **Owner.** Sharing with the collection's owner user or owning team fails with `VALIDATION_ERROR`,
  because the owner already has full access.
- **Expiry value.** `expiresAt` is stored as sent, up to 64 characters. The service does not
  parse it at write time, so a value that is not a timestamp creates a grant that is already
  expired.
- **Remove.** `DELETE` `/collections/{collectionId}/members/{principalId}` removes the grant. The
  service looks in the user map first, then in the team map, and removes the first match. A
  caller may always remove the grant of their own user id without holding the share capability.
  The route returns `removed: false` when no grant exists.
- **List.** `GET` `/collections/{collectionId}/members` needs read access to the collection and
  returns the grants sorted by principal type and id.
- **Events.** Add and change emit `CollectionShared`. Remove emits `ShareRevoked`.

### What a caller sees

A collection response omits the sharing maps. It adds `share_count`, `is_shared`, `is_favorite`,
`my_permission` and a `permissions` block with `can_edit`, `can_delete` and `can_share`.

`my_permission` is `admin` for a tenant admin and `owner` for the user owner. For a team-owned
collection, the owning team's `owner` and `admin` roles give `admin`, `member` gives `editor` and
`viewer` gives `viewer`. Otherwise it is the highest level among the caller's shares, or `none`.
The value does not account for expiry, so a lapsed share still appears in `my_permission` and in
`share_count` while the capability checks refuse it.

### Ownership transfer

`PUT` `/collections/{collectionId}/team` moves a collection to a team. The caller needs the delete
capability and the role `owner`, `admin` or `member` in the target team, unless the caller is a
tenant admin. The service sets `owner_team_id`, clears `owner_id` and emits
`CollectionOwnershipTransferred`. It does not check that the target team exists when the caller
is a tenant admin. Existing grants stay in place.

### The people picker

`GET` `/collections/shareable-principals` returns the users and teams a collection can be shared
with. It needs `collections.members:add`, not the administrative `users:list` and `teams:list`.
The service reads the directory on its own identity.

- It calls `GET` `/v1/users` with a page size of 60 and `GET` `/v1/teams` with a page size of 100,
  follows up to 4 pages per kind, and returns at most 500 of each.
- Each request is signed with SigV4, carries the tenant and the source service name, and times out
  after 5 seconds.
- A user is `{id, name, email}`. The name is the given and family name, or the first of
  `displayName`, `name`, `username` and `email` that is set. A team is `{id, name}`.
- The response is `{users, teams, truncated}`. `truncated` is true when either list holds more
  than the service returned.
- A failed read returns an empty list for that kind. When no platform API base URL is set, both
  lists are empty. Neither case is an error.

### Favorites

`POST` `/collections/{collectionId}/favorite` needs read access and records a favorite for the
caller. `DELETE` removes it without checking the collection. Both emit an event.
`GET` `/collections/favorites` returns the caller's favorites, newest first, that the caller can
still read. Its cursor is an offset into the list. Each response marks the page's favorites with a
single read.

## Interfaces

| Route | Permission |
|---|---|
| `GET` `/collections/{collectionId}/members` | `collections.members:list` |
| `POST` `/collections/{collectionId}/members` | `collections.members:add` |
| `PUT` `/collections/{collectionId}/members/{principalId}` | `collections.members:add` |
| `DELETE` `/collections/{collectionId}/members/{principalId}` | `collections.members:remove` |
| `GET` `/collections/shareable-principals` | `collections.members:add` |
| `PUT` `/collections/{collectionId}/team` | `collections:update` |
| `POST` `/collections/{collectionId}/favorite` | `collections:read` |
| `DELETE` `/collections/{collectionId}/favorite` | `collections:read` |
| `GET` `/collections/favorites` | `collections:list` |

The routes are in [API](api.md). The events are in [events](events.md).

## Limits

| Limit | Value |
|---|---|
| Grants per collection | 100 |
| Principals per kind in the picker | 500 |
| Directory pages per kind | 4 |
| Directory request timeout | 5 seconds |
| `expiresAt` length | 64 characters |

## Related

- [Overview](overview.md)
- [Listing and search](listing.md)
- [Authentication and authorization](../auth/overview.md)
- [Teams](../teams/overview.md)
- [Users](../users/overview.md)
