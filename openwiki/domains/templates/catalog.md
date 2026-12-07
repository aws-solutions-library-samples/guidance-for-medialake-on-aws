---
type: Domain Topic
title: Templates catalog
description: How the catalog is stored and browsed, how availability and environment gates decide what a tenant sees and can install, and how update availability is answered.
status: draft
owners:
- media-platform
sources:
- id: catalog-routes
  title: backend/src/templates/api/routes/catalog.py
  resource: ../../../backend/src/templates/api/routes/catalog.py
- id: availability-routes
  title: backend/src/templates/api/routes/availability.py
  resource: ../../../backend/src/templates/api/routes/availability.py
- id: update-availability-routes
  title: backend/src/templates/api/routes/update_availability.py
  resource: ../../../backend/src/templates/api/routes/update_availability.py
- id: availability-domain
  title: backend/src/templates/domain/availability.py
  resource: ../../../backend/src/templates/domain/availability.py
- id: catalog-query
  title: backend/src/templates/domain/catalog_query.py
  resource: ../../../backend/src/templates/domain/catalog_query.py
- id: partitions
  title: backend/src/templates/domain/partitions.py
  resource: ../../../backend/src/templates/domain/partitions.py
- id: repositories
  title: backend/src/templates/infra/repositories.py
  resource: ../../../backend/src/templates/infra/repositories.py
- id: search-gateway
  title: backend/src/templates/infra/search_gateway.py
  resource: ../../../backend/src/templates/infra/search_gateway.py
- id: degraded-listing
  title: backend/src/templates/infra/degraded_listing.py
  resource: ../../../backend/src/templates/infra/degraded_listing.py
- id: projector
  title: backend/src/templates/workers/opensearch_projector/handler.py
  resource: ../../../backend/src/templates/workers/opensearch_projector/handler.py
---

# Templates catalog

## Overview

The catalog has three planes. `package` and `resource` hold shipped content. `internal_template`
holds content authored in the deployment. Reads of a plane come from one OpenSearch index,
`ml-templates`, for lists, and from the `templates` table for details. The index is a read model:
the projector rebuilds it from the table and the artifact store.

## Rules and behaviour

### Storage

Every item of the `templates` table has `PK = TENANT#{id}`. The partition is the owner of the
content, and an entry's scope is derived from it.

| Item | Partition | Sort key |
|---|---|---|
| Package root | `TENANT#SYSTEM` | `PACKAGE#{id}#META` |
| Package release | `TENANT#SYSTEM` | `PACKAGE#{id}#RELEASE#{version}` |
| Latest pointer | `TENANT#SYSTEM` | `PACKAGE#{id}#RELEASE#LATEST` |
| Resolved resource reference | `TENANT#SYSTEM` | `PACKAGE#{id}#RELEASE#{version}#RESOURCE#{logicalId}` |
| Dependency edge | `TENANT#SYSTEM` | `PACKAGE#{id}#RELEASE#{version}#EDGE#{from}#{to}` |
| Standalone resource root | `TENANT#SYSTEM` | `RESOURCE#{id}#META` |
| Standalone resource release | `TENANT#SYSTEM` | `RESOURCE#{id}#RELEASE#{version}` |
| Internal template root | `TENANT#{owner}` | `TEMPLATE#{id}#META` |
| Internal template draft | `TENANT#{owner}` | `TEMPLATE#{id}#DRAFT` |
| Internal template version | `TENANT#{owner}` | `TEMPLATE#{id}#VERSION#{paddedSemver}` |

The table has one global secondary index, `GSI4`, which holds availability by region and is
partitioned by tenant. Stream view is `NEW_AND_OLD_IMAGES`. Releases are written with a
condition that refuses to overwrite an existing item. The reserved ids `SYSTEM` and `PLATFORM`
are matched case-insensitively, so a tenant can never be provisioned under either name.
`PLATFORM` content is readable by every tenant in the deployment; its authority differs from
`SYSTEM` only in who may write it.

The artifact store keeps manifests, bodies and checksums in the shared artifacts bucket under the
prefix `templates/`:

- `templates/packages/{id}/releases/{version}/manifest/published-manifest.json`, plus the
  files `dependency-graph.json` and `checksums.json` under the `metadata` prefix;
- `templates/resources/{id}/releases/{version}/manifest/published-manifest.json`, the body, and the
  file `checksums.json` under the `metadata` prefix;
- `templates/internal/{tenantId}/{templateId}/versions/{version}/body.json`.

An existing artifact key is never overwritten (`TEMPLATE-010`).

### Browse and detail

| Route | Plane | Notes |
|---|---|---|
| `GET /templates/catalog` | `package` and `resource` | One list. `content_type` is a facet. |
| `GET /templates/packages` | `package` | |
| `GET /templates/resources` | `resource` | |
| `GET /templates` | `internal_template` | The caller's own, platform, and shipped scope. |
| `GET /templates/categories` | all | Counts per category. |

Listing routes need `templates:list`. The route table maps `GET /templates/categories` to `templates:read`, and the
handler checks `templates:list`, so a caller needs both. A listing page is built from the index under the
requesting tenant's visibility filter. A page carries `summary` with `facets`, `sort`,
`degraded`, `total` and `unfiltered_total`. `unfiltered_total` is the count the tenant could see
without the query and differs from `total` only when the request has a search text or a facet.

The query string accepts these parameters:

| Parameter | Meaning |
|---|---|
| `q` | Search text, at most 256 characters. |
| `sort` | `name`, `recent`, `category`, `content_type`, `content_type_name`, `kind`, `tags` or `version`. The default, `content_type_name`, lists packages before resources, alphabetical within each. |
| `order` | `asc` or `desc`. When absent, the sort axis's natural direction applies: ascending, except `recent`, which is newest first. |
| `cursor` | The `search_after` cursor of the previous page. A cursor replayed under a different sort or order is refused (`TEMPLATE-031`). |
| `page_size` | 1 to 100. The default is 20. |
| Any facet axis | Comma-separated values. The selectable axes are `content_type`, `kind`, `category`, `tags` and `required_integration`. An unknown axis, or `origin`, which is reserved, is a validation error. |

A listing row for a package or resource carries an `imported` flag and an `imported_entry` badge
for the requesting tenant, read from the tenant's installation records in one batch for the ids
on the page. A row has no `imported` key when the lookup could not be made: an unknown plane, the
degraded listing, or a failed read. Absence means "not answered"; `false` means the tenant has no
installation.

**Degraded listing.** When OpenSearch fails, the listing reads the `templates` table instead.
It keeps the visibility scope: shipped content from `SYSTEM`, and for internal templates the
union of `SYSTEM`, `PLATFORM` and the caller's partition, filtered by the same availability
specification with the `browse` verb. It withdraws free text, facets, facet counts and the total count, orders by
sort key within each kind, and says so in `summary`: `degraded: true`, `withdrawn`, `ordering`
and `omittedPartitions`. The summary has no `total` or `unfiltered_total`, because a union of table reads cannot
count the matches.

Detail routes read the table and recheck visibility:

| Route | Returns |
|---|---|
| `GET /templates/packages/{packageId}` | The root, the tenant's `eligibility`, the `imported` badge, and release summaries, newest first. |
| `GET /templates/packages/{packageId}/releases/{version}` | The release, `dependency_edges`, the variable surface of every referenced resource, the root's targeting and availability state, and `eligibility`. A reference whose release is missing is skipped with a log entry. |
| `GET /templates/packages/{packageId}/dependencies` | The edges of one release: `?version=` or the latest. |
| `GET /templates/resources/{resourceId}` | The root, `eligibility`, the `imported` badge and release summaries. |
| `GET /templates/resources/{resourceId}/releases/{version}` | The release, its variable surface and `eligibility`. |
| `GET /templates/resources/{resourceId}/releases/{version}/body` | The decoded body, `content_type` and `checksum_sha256`. A JSON body returns a structure; a `text/markdown` body returns a string. |

### Availability

One specification decides visibility and importability. Two evaluators implement it from the same
gate list: a point-read evaluator and a compiler that produces the OpenSearch filter. A gate
without both implementations fails at import time. The verbs are `browse`, `detail` and `import`.

Gates run in this order:

| Gate | Effect when it fails | Rule |
|---|---|---|
| `publication_state` | Not found | The entry must be `published`. |
| `availability_state` | Not found | `browse` admits `active` and `region_blocked`. `detail` and `import` also admit `hidden`. `disabled` is admitted by no verb. |
| `tenant_targeting` | Not found | `all_tenants` admits everyone. `allow_tenants` admits listed tenants. `deny_tenants` refuses listed tenants. An unknown mode fails closed. |
| `region` | Blocked | `region_blocked` state blocks. A non-empty `allowed_regions` must contain the deployment region; an unknown region blocks. |
| `required_capabilities` | Blocked | Every capability must be in `PLATFORM_CAPABILITIES`. An undeclared deployment set blocks only entries that require something. |
| `required_integrations` | Blocked | The integration inventory is never known at this layer, so an entry that requires one reads as unverifiable. |
| `min_platform_version` | Blocked | The deployment's `PLATFORM_VERSION` must be at least the entry's value, compared component by component. |

The exclusion gates run before the environment gates, so an excluded tenant is never told that an
entry exists but its region is wrong. A `hidden` entry is absent from browse and found by direct
reference.

An entry also has an `importability_state` of `importable`, `warning_only` or `blocked`. `blocked`
refuses an import unconditionally. `warning_only` lets an import proceed after a failing
environment gate and records the gap as a job warning. `importable` enforces the gates. The
`eligibility` block on a detail read has `importable`, `proceeds`, `outcome`, `gate` and `reason`,
evaluated with the `import` verb.

Targeting is the only catalog state written at runtime. `PUT /templates/packages/{packageId}/availability`
and `PUT /templates/resources/{resourceId}/availability` set `tenantAvailability` (`mode` and
`tenantIds`), write it with a narrow update, reproject the browse document synchronously, and audit
the before and after state. `GET /templates/availability` exports every non-default decision so
that a re-seed can reapply them. All three need `templates:admin`.

### Update availability

`POST /templates/update-availability` answers, for 1 to 100 runtime references of
`destination` and `runtimeResourceId`, whether a newer version of the source entry is visible to
the tenant. It needs `templates:read`. Duplicate references are answered once. Each answer is a row:

| `status` | Meaning |
|---|---|
| `current` | The tenant has the newest version it may see. |
| `update_available` | A newer published, non-deprecated version is visible. The row carries `newest_visible_version` and `source_job_id`. |
| `no_lineage` | No lineage record exists for the resource. |
| `source_unavailable` | The source does not resolve for the tenant. The row carries `source_state` and no version facts. |

Visibility is the `browse` verb, so a hidden entry never produces an update nudge. `source_state`
is `deprecated` when the entry is deprecated, and `unavailable` for every other reason. Each row also
carries the shared fields `state`, `current_version`, `latest_version` and, for `update_available`, a
`remedy` of kind `template_update`.

## Interfaces

See [API](api.md) for the routes. The projector reads the table stream and writes the index; it
ignores non-root records. The browse document of an entity is built by one function that both the
projector and the synchronous publish and availability paths call, so they produce the same
document.

## Errors

| Code | Status | Cause |
|---|---|---|
| `TEMPLATE-001` | 404 | The package, resource or template does not exist or is not visible. |
| `TEMPLATE-002` | 404 | The release or version does not exist, or the release has no stored body. |
| `TEMPLATE-003` | 403 | The caller lacks the permission. |
| `TEMPLATE-031` | 422 | A cursor does not match the sort and order of the request. |

## Limits

| Limit | Value |
|---|---|
| Page size | 20 by default, 100 at most |
| Search text | 256 characters |
| References per `update-availability` call | 1 to 100 |

## Related

- [Publishing](publishing.md)
- [Imports](imports.md)
- [Overview](overview.md)
