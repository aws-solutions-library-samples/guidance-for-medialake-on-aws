---
type: Domain Topic
title: Pipeline and metadata grants
description: The per-action pipeline grants and metadata grants that a permission set carries, how the service validates
  them, and how it verifies that a metadata namespace exists.
status: draft
owners:
- media-platform
sources:
- id: permissions-services
  title: backend/src/permissions/domain/services.py
  resource: ../../../backend/src/permissions/domain/services.py
- id: permissions-request-models
  title: backend/src/permissions/api/models.py
  resource: ../../../backend/src/permissions/api/models.py
- id: permissions-namespace-lookup
  title: backend/src/permissions/infra/namespace_lookup.py
  resource: ../../../backend/src/permissions/infra/namespace_lookup.py
- id: permissions-create-route
  title: backend/src/permissions/api/routes/create_permission_set.py
  resource: ../../../backend/src/permissions/api/routes/create_permission_set.py
- id: permissions-update-route
  title: backend/src/permissions/api/routes/update_permission_set.py
  resource: ../../../backend/src/permissions/api/routes/update_permission_set.py
- id: shared-pipeline-grants
  title: layers/shared-utilities/python/shared_utilities/pipeline_grants.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/pipeline_grants.py
- id: shared-metadata-grants
  title: layers/shared-utilities/python/shared_utilities/metadata_grants.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/metadata_grants.py
- id: permissions-construct
  title: infra/constructs/domain/permissions_service.py
  resource: ../../../infra/constructs/domain/permissions_service.py
---

# Pipeline and metadata grants

## Overview

A permission string such as `assets:read` is coarse: it opens a route. A permission set can also
carry two kinds of finer grants that narrow what a principal may do inside a route. A pipeline
grant gives actions on selected pipelines. A metadata grant gives actions on selected metadata
namespaces. Both are deny-by-default: an action is allowed only when a grant names it. The
vocabulary, the validation and the matching functions live in the shared-utilities layer, so the
Permissions service and the services that evaluate the grants use one definition.

## Rules and behaviour

### Pipeline grants

A pipeline grant has `actions`, `pipelineIds` and `tags`.

- `actions` is a non-empty list of `view`, `edit`, `deploy`, `test`, `trigger`, `promote`,
  `abort_redrive` and `delete`, or the wildcard `*`.
- `pipelineIds` lists pipeline identifiers, or `*` for every pipeline of the tenant.
- `tags` lists tag values. Each value is non-empty, lower case and trimmed.
- A grant needs at least one pipeline identifier or one tag.

A grant gives its actions on a pipeline when the pipeline's identifier is listed, `*` is listed, or
the pipeline carries a listed tag. No action is implied: `view` is allowed only when a grant names
it. A principal without a matching grant sees no pipelines. The service stores the grants on the
permission set and returns them as `pipelineGrants`. An invalid grant fails with
`VALIDATION_ERROR` on the field `pipelineGrants`. The [Pipelines](../pipelines/overview.md) service
evaluates the grants.

### Metadata grants

A metadata grant has `actions`, `namespaces` and an optional `scopes`.

- `actions` is a non-empty list drawn from `write`, `promote` and `rollback`.
- `namespaces` is a non-empty list of namespace names, each non-empty and without surrounding
  whitespace. The entry `*` covers every namespace of the tenant. An entry that ends in `.*`, such
  as `acme.editorial.*`, is a prefix entry: it covers the root `acme.editorial` and every name
  below it on a dot boundary, and it does not cover `acme.editorialarchive`. A `*` anywhere else
  in an entry, more than one `*`, or a prefix without a root is rejected.
- `scopes`, when present, is a non-empty list drawn from `asset`, `entity`, `relationship` and
  `collection`. When it is absent, the grant covers every scope. The matcher denies the
  `collection` scope whatever the grants say.

A grant authorizes only resources of the tenant that owns the permission set. Metadata writes in
the owning services use these grants together with the caller's `assets.metadata` and
`assets.segments` permissions; see [Assets metadata](../assets/metadata.md).

### Guard on writing metadata grants

Changing `metadataGrants` needs the capability `permissions:manage_metadata_grants`, in addition to
the edge permission of the route. The guard applies in these cases:

- a create whose `metadataGrants` is non-empty;
- an update whose payload contains `metadataGrants`, even as an empty list.

A caller without the capability receives `FORBIDDEN`, whatever else they may hold; the capability
`permissions:update` does not substitute for it. A caller who holds `*:*` satisfies it. The
capability can be granted to other roles, so an administrator can delegate this work. The same
caller can still change the other fields of a set without the capability.

### Limits on a request

The request model rejects a request with more than 500 metadata grants, or a grant with more than
1,000 namespaces, with `BAD_REQUEST`. The service enforces the same two limits and a third, at
most 10,000 distinct namespaces in one permission set, with `VALIDATION_ERROR` on the field
`metadataGrants`. The wildcard `*` does not count as a namespace.

### Existence of a namespace

A grant cannot name a namespace that does not exist, because a grant on a name that is created
later would start to authorize writes that nobody reviewed. After the vocabulary check, the
service verifies each exact namespace entry:

1. It sends `GET` `/schemas/blocks/by-namespace/{namespace}` to the Schema service on the shared
   REST API, with the namespace URL-encoded. The request is signed with SigV4 for `execute-api`.
   The headers `X-Source-Service: permission-service` and `X-Tenant-ID` and the caller proof are
   part of the signature.
2. The call has a timeout of 8 seconds and at most two attempts.
3. A 2xx response means that a block claims the namespace for the tenant, or in the system catalog.
   A 404 response means that it does not.
4. Every other outcome means that the namespace cannot be shown to exist: no base URL configured,
   no credentials, a timeout, a 5xx response or a 403 response. The grant is refused.

The check fails closed. One call is made for each distinct exact namespace. The function has the
IAM permission `execute-api:Invoke` on that one Schema route and no access to the Schema table.
The Schema service authorizes the call under the registry ceiling `schemas:read` for the source
`permission-service`.

A refused entry fails with `VALIDATION_ERROR` on the field `metadataGrants`, and the message names
the position of the grant and the namespace.

A prefix entry has no key to look up. The service accepts it only when at least one existing
namespace lies under the prefix. The API functions that create and update permission sets configure
a lookup for exact names and no lister of namespaces. A prefix entry is therefore accepted only when
the same request also names an exact namespace that exists and lies under the prefix, including the
prefix root itself. Otherwise the request fails with `VALIDATION_ERROR` and a message that the
prefix covers no existing namespace.

## Interfaces

| Interface | Use |
|---|---|
| `POST /permissions`, `PATCH /permissions/{psId}` | Write `pipelineGrants` and `metadataGrants`. |
| `GET /permissions/{psId}` | Read both lists. |
| `GET /permissions/{psId}/effective` | Read `metadataGrants` beside the set's permissions. |
| `PermissionSetCreated`, `PermissionSetUpdated` | `metadata_grants_mutated` is `true` when the request touched metadata grants. See [events](events.md). |

In responses, a metadata grant omits `scopes` when the grant has none.

## Errors

| Status | Code | Condition |
|---|---|---|
| 400 | `VALIDATION_ERROR` | A pipeline grant has an unknown action, no target or a tag that is not lower case (field `pipelineGrants`). A metadata grant has an unknown action or scope, an empty `scopes` list, a malformed wildcard, or more than 10,000 distinct namespaces; a namespace does not exist or cannot be verified; a prefix entry is refused (field `metadataGrants`). |
| 400 | `BAD_REQUEST` | A grant in the body does not match the request model: `metadataGrants` has more than 500 grants, a grant has more than 1,000 namespaces, or the `actions` of a pipeline grant, or the `actions` or `namespaces` of a metadata grant, is empty. |
| 403 | `FORBIDDEN` | The caller lacks `permissions:manage_metadata_grants`. |

## Limits

| Limit | Value |
|---|---|
| Metadata grants per permission set | 500 |
| Namespaces per metadata grant | 1,000 |
| Distinct namespaces per permission set | 10,000 |
| Timeout of one namespace lookup | 8 seconds, two attempts |

## Related

- [Permission sets](permission-sets.md)
- [Resolution](resolution.md)
- [Events](events.md)
- [Overview](overview.md)
- [Assets metadata](../assets/metadata.md)
- [Pipelines](../pipelines/overview.md)
- [Schema](../schema/overview.md)
