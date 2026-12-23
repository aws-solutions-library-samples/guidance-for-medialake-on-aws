---
type: Domain Topic
title: Permission sets
description: How the Permissions service creates, validates, updates, archives and restores permission sets, assigns them
  to users and teams, and protects the system sets.
status: draft
owners:
- media-platform
sources:
- id: permissions-services
  title: backend/src/permissions/domain/services.py
  resource: ../../../backend/src/permissions/domain/services.py
- id: permissions-validation
  title: backend/src/permissions/domain/validation.py
  resource: ../../../backend/src/permissions/domain/validation.py
- id: permissions-models
  title: backend/src/permissions/domain/models.py
  resource: ../../../backend/src/permissions/domain/models.py
- id: permissions-repositories
  title: backend/src/permissions/infra/repositories.py
  resource: ../../../backend/src/permissions/infra/repositories.py
- id: permissions-routes
  title: backend/src/permissions/api/routes
  resource: ../../../backend/src/permissions/api/routes
- id: permissions-request-models
  title: backend/src/permissions/api/models.py
  resource: ../../../backend/src/permissions/api/models.py
- id: permissions-serializers
  title: backend/src/permissions/api/serializers.py
  resource: ../../../backend/src/permissions/api/serializers.py
- id: system-permission-sets
  title: layers/shared-utilities/python/shared_utilities/system_permission_sets.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/system_permission_sets.py
- id: tenant-admins
  title: layers/shared-utilities/python/shared_utilities/tenant_admins.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/tenant_admins.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
---

# Permission sets

## Overview

A permission set is a named record in one tenant. It maps permission strings to `true` and may
carry pipeline grants and metadata grants. This page covers the life of a set, the rules that
validate it, the assignment of a set to users and teams, and the guards that stop a caller from
raising their own authority. Grants are described in [grants](grants.md). How assignments become
resolved permissions is described in [resolution](resolution.md).

## Rules and behaviour

### Permission strings

A permission string has the form `resource:action`. The service accepts a string when:

- the resource is `*`, a resource of the shared registry, or a hierarchy pattern `prefix.*` whose
  prefix is a registered resource, such as `platform.*`, or `spaces.<id>`, the entry permission
  of one Space, where `<id>` is lowercase letters, digits and single hyphens, starting with a
  letter, at most 32 characters (no dot, slash, capital or percent sign); the service holds no
  list of Spaces, so a set that names a Space absent from the build grants nothing; and
- the action is `*` or an action of the shared registry.

A string that fails either test makes the request fail with `BAD_REQUEST`. A set is permit-only: a
permission string maps to `true`, and a capability that is not granted is absent. A value of
`false` is rejected on create and update with `VALIDATION_ERROR` on the field `permissions`, and
the message names every offending string.

### Create

`POST /permissions` validates the permission strings, rejects deny entries, validates the pipeline
grants and, when the request carries a non-empty `metadataGrants`, requires the caller to hold
`permissions:manage_metadata_grants` and verifies the namespaces. The name must not belong to
another active set of the tenant. The comparison is exact and case-sensitive, and the name of an
archived set can be reused.

The service assigns a new identifier, sets `version` to 1 and `status` to `active`, writes the
record conditionally so that an existing key is never overwritten, and publishes
`PermissionSetCreated`. The event carries `metadata_grants_mutated` set to `true` when the create
carried metadata grants. The route answers `201` with the serialized set.

### Read and list

`GET /permissions/{psId}` returns the set, including archived sets, and an `ETag` header equal to
the quoted version. The response also carries `isSystem`, which the service derives from the
identifier and never stores.

`GET /permissions` lists the tenant's sets from the first index. The query parameters are `cursor`,
`pageSize` (default 20, at most 100, clamped above) and `includeArchived` (`true` to include
archived sets). Archived sets are filtered out after the page is read, so a page can hold fewer
than `pageSize` items while `hasMore` is `true`. The cursor encodes the last evaluated key; a
cursor that cannot be decoded is ignored and the list starts from the beginning.

`GET /permissions/{psId}/effective` returns the permissions that the set itself grants: its
`true` entries as a sorted list `effectivePermissions`, their number as `totalPermissions`, and
the set's `metadataGrants`, together with `permissionSetId` and `permissionSetName`. It does not include the permissions of any principal; those are in the
resolved-permissions records described in [resolution](resolution.md).

`GET /permissions/registry` returns the registry that the service validates against:
`schemaVersion`, `actionCategories` (the action names grouped by category, without the wildcard)
and `resourceGroups` (the registered resources grouped by their first segment). The category `space`
holds the one action `open`, and `spaces` is the registered resource it applies to
(`spaces.<id>:open`). The tenant wildcard `*:*` grants every Space's entry permission; the
platform wildcard `platform.*:*` grants none.

The registry does not list `spaces.<id>` as a resource, but the create route accepts a set that grants `spaces.<id>:open` (`permissions/domain/validation.py`). Console's Assign screen makes one such set per Space, named `Space access: <id>`, and recognises it by what it grants, not by its name (`frontend/src/features/settings/permissions/spaces/spaceSet.ts`).

### Update

`PATCH /permissions/{psId}` changes any of `name`, `description`, `permissions`, `pipelineGrants`
and `metadataGrants`. A field that is absent stays as it is; a field that is present replaces the
stored value. The rules are:

- A system set can be updated only by a caller who holds `platform.permissions:manage`.
- A payload that contains `metadataGrants`, even an empty list, requires
  `permissions:manage_metadata_grants`. The caller may still change every other field without it.
- A change of `permissions` that removes `*:*` from a set that grants it runs the last-administrator
  rule.
- A new name must not belong to another active set.
- When the request carries `If-Match`, the quoted value must equal the stored version, or the route
  answers `412` with `PRECONDITION_FAILED`. Without the header the update proceeds. In both cases
  the write is conditional on the version that was read, so a concurrent update makes it fail with
  `409` `CONFLICT`.

A successful update increases `version` by one, records `updated_by` and `updated_at`, publishes
`PermissionSetUpdated` with `metadata_grants_mutated` set to whether the payload contained
`metadataGrants`, and returns the new `ETag`. An archived set can be updated.

### Archive

`DELETE /permissions/{psId}` archives the set and answers `204`. The service checks the system-set
guard and the last-administrator rule, then sets `status` to `archived`, records `archived_at` and
a `scheduled_purge_at` 90 days later, increases `version`, and publishes `PermissionSetDeleted`.
Assignments of the set stay in place. The resolve worker skips archived sets, so the principals that
hold the set lose its permissions once they are recomputed. No worker deletes an archived set. Archiving an archived set records new timestamps and increases `version` again.

### Restore

`PUT /permissions/{psId}/restore` fails with `BAD_REQUEST` when the set is not archived. It checks
the system-set guard, sets `status` to `active`, removes `archived_at` and `scheduled_purge_at`,
increases `version`, and publishes `PermissionSetUpdated`; there is no separate restore event. The
route answers `200` with the set read back from the table. Restore does not check whether another
active set has taken the name.

### Assignment

Two routes assign a set: `POST /permissions/{psId}/users` with `userId`, and
`POST /permissions/{psId}/teams` with `teamName`. Each value is 1 to 255 characters. The service
reads the set (it must exist; an archived set is accepted), applies the platform assignment guard,
writes the assignment record, and publishes `PrincipalPermissionSetAssigned`. For a team it also
publishes `TeamPermissionSetAssigned`. The route answers `201` with the set identifier, the
principal and `assignedBy`. Assigning the same pair again overwrites the record. The service does
not check that the user or the team exists.

Two routes unassign: `DELETE /permissions/{psId}/users/{userId}` and
`DELETE /permissions/{psId}/teams/{teamName}`. Each checks that the set exists, applies the
last-administrator rule, deletes the assignment record, and publishes
`PrincipalPermissionSetUnassigned` (and `TeamPermissionSetUnassigned` for a team). Each answers
`204`, including when no such assignment existed.

The following routes read assignments. `GET /permissions/{psId}/users` and
`GET /permissions/{psId}/teams` list the principals of a set from the second index after checking
that the set exists. `GET /permissions/teams/{teamId}/sets` lists the identifiers of the sets
assigned to a team from the team's partition. It is the authoritative list of a team's sets and
does not check that the team exists. The API assigns users and teams only; role assignments are
written by seeding.

### Platform guards

The service uses the shared `permission_granted` matcher for both guards. A tenant wildcard
`*:*` does not satisfy a requirement in the `platform` namespace.

| Guard | Applies to | Requirement |
|---|---|---|
| System-set guard | Update, archive and restore of `system-viewer`, `system-editor`, `tenant-administrators` and `platform-operators` | The caller holds `platform.permissions:manage`. |
| Platform assignment guard | Assignment of any set that has a `true` permission on `platform` or `platform.*` | The caller holds every such permission. The first one they lack is named in the error. |
| Metadata-grants guard | Create or update that carries `metadataGrants` | The caller holds `permissions:manage_metadata_grants`. |

The caller's own permissions come from the request context, never from the request body. The
request models forbid unknown fields, so a body cannot carry a tenant or an assigner.

### Last-administrator rule

A tenant must keep at least one active member who holds `*:*`. A member holds it through a role, a
team or a direct assignment, through an active set that grants `*:*`. Only active memberships and
active teams count. The service asks the shared tenant-admin directory before it unassigns a set,
archives a set, or saves an edit that drops `*:*`, and refuses the change with
`CANNOT_REMOVE_LAST_ADMIN` when the tenant has an administrator now and would have none after the
change. The API function has read-only access to the Users and Teams tables for this check.

### System sets

The system sets have fixed identifiers. The seeding writes them for every tenant, except
`platform-operators`, which exists only in the `default` tenant.

| Identifier | Name | Permissions | Pipeline grants | Metadata grants |
|---|---|---|---|---|
| `system-viewer` | Viewer | Read and list capabilities on content, search, entities, reviews, prompts and pipelines; comments and notifications for the member; own dashboards; the entry permission `spaces.library:open` | `view` on every pipeline | None |
| `system-editor` | Editor | The Viewer capabilities plus authoring of content, schemas, integrations, reviews, templates, prompts, agents and skills; the entry permissions `spaces.library:open`, `spaces.agents:open` and `spaces.console:open` | `view`, `edit`, `test`, `trigger` on every pipeline | `write`, `promote`, `rollback` on every namespace |
| `tenant-administrators` | Admin | `*:*` | Every action on every pipeline | `write`, `promote`, `rollback` on every namespace |
| `platform-operators` | Platform operator | `platform.*:*` and `spaces.console:open` | None | None |

A membership role grants a baseline: `viewer` maps to `system-viewer`, `editor` to
`system-editor` and `admin` to `tenant-administrators`. The role `none` maps to nothing. A team or a
direct assignment adds to the role. `*:*` does not reach the platform namespace, so the
administrator of the `default` tenant is not a platform operator. A platform operator is a user
who holds `platform-operators` through a direct assignment. See [provisioning](provisioning.md).

## States and transitions

```mermaid
stateDiagram-v2
    [*] --> active: create
    active --> active: update
    active --> archived: archive
    archived --> active: restore
    archived --> archived: update
```

The diagram shows that a set is created active, can be archived and restored any number of times,
and can be updated in either state.

| From | Event | To | Effect |
|---|---|---|---|
| none | `POST /permissions` | `active` | `version` is 1; `PermissionSetCreated`. |
| `active` | `PATCH /permissions/{psId}` | `active` | `version` increases; `PermissionSetUpdated`. |
| `active` | `DELETE /permissions/{psId}` | `archived` | `archived_at` and `scheduled_purge_at` are set; `PermissionSetDeleted`. |
| `archived` | `PUT /permissions/{psId}/restore` | `active` | Both timestamps are removed; `PermissionSetUpdated`. |

## Interfaces

| Route | Permission at the edge |
|---|---|
| `GET /permissions`, `POST /permissions` | `permissions:list`, `permissions:create` |
| `GET /permissions/{psId}`, `PATCH /permissions/{psId}`, `DELETE /permissions/{psId}` | `permissions:read`, `permissions:update`, `permissions:delete` |
| `PUT /permissions/{psId}/restore` | `permissions:restore` |
| `GET /permissions/{psId}/effective`, `GET /permissions/registry` | `permissions:read` |
| `GET` and `POST` on `/permissions/{psId}/users` and `/permissions/{psId}/teams` | `permissions:read`, `permissions.assignments:add` |
| `DELETE /permissions/{psId}/users/{userId}`, `DELETE /permissions/{psId}/teams/{teamName}` | `permissions.assignments:remove` |
| `GET /permissions/teams/{teamId}/sets` | `permissions:read` |
| `GET /permissions/tenant-admins` | `permissions:list` |

The request and response shapes are in [API](api.md). The events are in [events](events.md).

## Errors

| Status | Code | Condition |
|---|---|---|
| 400 | `VALIDATION_ERROR` | The name belongs to another active set (field `name`); a permission value is `false` (field `permissions`); a pipeline grant is invalid (field `pipelineGrants`); a metadata grant is invalid, too numerous, or names a namespace that does not exist (field `metadataGrants`); `pageSize` is not a positive integer. |
| 400 | `BAD_REQUEST` | The body does not match the request model; a permission string names an unknown resource or action; the set to restore is not archived. |
| 403 | `FORBIDDEN` | The caller lacks `platform.permissions:manage` for a system set, a platform permission that the set grants, or `permissions:manage_metadata_grants`. |
| 404 | `NOT_FOUND` | The permission set does not exist in the caller's tenant. |
| 409 | `CANNOT_REMOVE_LAST_ADMIN` | The change would leave the tenant without an active holder of `*:*`. |
| 409 | `CONFLICT` | A conditional write lost to a concurrent update of the same set. |
| 412 | `PRECONDITION_FAILED` | `If-Match` does not equal the stored version. |

## Limits

| Limit | Value |
|---|---|
| Name | 1 to 255 characters |
| Description | At most 2,000 characters |
| Page size | 20 by default; at most 100 |
| `userId` and `teamName` | 1 to 255 characters |
| Recorded purge time of an archived set | 90 days after archiving |

## Related

- [Grants](grants.md)
- [Resolution](resolution.md)
- [Provisioning](provisioning.md)
- [Events](events.md)
- [API](api.md)
- [Overview](overview.md)
