---
type: Domain Topic
title: Tenant lifecycle
description: How a tenant is created, configured, deactivated, suspended, reactivated and deleted, and how other services read its status and display identity.
status: draft
owners:
- media-platform
sources:
- id: tenants-manage-tenants
  title: backend/src/tenants/api/routes/manage_tenants.py
  resource: ../../../backend/src/tenants/api/routes/manage_tenants.py
- id: tenants-display
  title: backend/src/tenants/api/routes/get_tenant_display.py
  resource: ../../../backend/src/tenants/api/routes/get_tenant_display.py
- id: tenants-summary
  title: backend/src/tenants/api/routes/get_tenant_summary.py
  resource: ../../../backend/src/tenants/api/routes/get_tenant_summary.py
- id: tenants-domain-validation
  title: backend/src/tenants/domain/validation.py
  resource: ../../../backend/src/tenants/domain/validation.py
- id: tenants-domain-services
  title: backend/src/tenants/domain/services.py
  resource: ../../../backend/src/tenants/domain/services.py
- id: tenants-repository
  title: backend/src/tenants/infra/repository.py
  resource: ../../../backend/src/tenants/infra/repository.py
- id: tenants-api-models
  title: backend/src/tenants/api/models.py
  resource: ../../../backend/src/tenants/api/models.py
- id: tenants-activate-worker
  title: backend/src/tenants/workers/activate_tenant/handler.py
  resource: ../../../backend/src/tenants/workers/activate_tenant/handler.py
- id: pre-token-gen
  title: backend/src/auth/pre_token_gen/handler.py
  resource: ../../../backend/src/auth/pre_token_gen/handler.py
---

# Tenant lifecycle

## Overview

A tenant record has a status of `provisioning`, `active`, `inactive`, `suspended` or `deleted`. Platform actors
create a tenant, edit its name, limits, feature flags and branding, and move it between statuses.
Deleting a tenant erases its record and its delegation postures and asks every other domain to
erase its own data for the tenant.

## Rules and behaviour

**Creation.**

- `POST /tenants` requires a `name` of 2 to 100 characters and a `firstAdmin` with an `email`.
  The first administrator's `givenName` and `familyName` are optional. A request that fails
  validation, including one without `firstAdmin`, is rejected with 400.
- The service generates the tenant identifier as `tnt_` followed by 16 hexadecimal characters.
  A caller cannot supply one.
- The record is written with status `provisioning` and `is_default` false, conditioned on the key not
  existing. `limits`, `featureFlags` and `branding` in the request override the defaults listed
  in the [overview](overview.md#configuration).
- The first administrator is not part of the tenant record. The route publishes `TenantCreated`
  with the administrator's email and names, and the Permissions service seeds the
  tenant's permission sets, creates that user in the identity pool and binds an `admin`
  membership for them when it receives the event. See
  [events](events.md).

- A `provisioning` tenant becomes `active` when the activation worker has recorded all three
  per-tenant content index families (see **Activation** below). Until then the tenant is not
  `active`, so its display record reports `available` false.

**Activation.** The activation worker reads `ContentIndexReconciled` announcements from the
Indexes service through a queue with a dead-letter queue. For an announcement whose `state` is
`active`, it maps the `family` to one step: `assets` to `assets-index`, `entities` to
`entities-index`, `vectors` to `vectors-index`. Other families and other states are ignored.

- The worker adds the step to the `provisioning_done` string set on the tenant record. The add is
  idempotent and conditioned on the record existing.
- When the tenant is `provisioning` and all three steps are recorded, a second conditional write
  moves the tenant to `active`. Exactly one concurrent caller wins that write.
- The winner publishes `TenantActivated` with the three step names in `provisioning_done`. If the
  publish returns nothing, the worker raises `TENANT_ACTIVATED_NOT_PUBLISHED` and the queue
  redelivers the record. The redelivery finds the tenant already `active` and publishes nothing,
  so a failed publish is not retried by this worker.
- A tenant that does not exist, or whose status is not `provisioning`, is left unchanged.

**Configuration changes.**

- `PATCH /tenants/{tenantId}` changes the name only and publishes `TenantUpdated` with
  `updated_fields` set to `name`.
- `PATCH /tenants/{tenantId}/limits`, `/features` and `/branding` merge the supplied fields into
  the stored map and leave the others unchanged. A request with no field is rejected with 400.
  Each route passes the delegation gate for the capability `limits`, `features` or `branding`
  before it writes; see [delegation](delegation.md). Each publishes `TenantUpdated` with the
  names of the changed fields.
- Every update is conditioned on the record existing and answers 404 when it does not.
- The default tenant status changes are refused; its name, limits, features and branding can be
  edited.

**Status changes.** Each route reads the tenant, answers 404 when it is absent, then refuses the
default tenant before it checks the status.

- Deactivate, suspend and reactivate act on `active`, `inactive` and `suspended` tenants. A
  `provisioning` tenant has no route out of that status except activation: the transition table
  allows `provisioning` to `inactive`, but the deactivate route accepts only an `active` tenant.
- Deactivate moves an `active` tenant to `inactive` and publishes `TenantDeactivated`.
- Suspend moves an `active` tenant to `suspended` and publishes `TenantSuspended`.
- Reactivate moves an `inactive` or `suspended` tenant to `active` and publishes
  `TenantReactivated`.
- Each route checks the status against `VALID_STATUS_TRANSITIONS` in `domain/validation.py`
  before it writes.

**Effect of a status on access.** The token pre-generation Lambda reads the tenant `status` and
the membership `status` when it mints a token. For a tenant that is `suspended` or `inactive`
it emits the identity claim only and withholds every permission, so members lose access on their
next token refresh. A missing tenant record, which is what a deleted tenant leaves, also withholds every permission. A failed read fails token issuance. A member
whose membership status is not `active` receives no tenant claims.

**Deletion.** `DELETE /tenants/{tenantId}` runs these checks in order and stops at the first
failure:

1. The tenant exists (404).
2. The tenant is not the default tenant (409 `CANNOT_DELETE_DEFAULT_TENANT`).
3. The tenant is `inactive` (409 `TENANT_NOT_INACTIVE`).
4. The body has `confirm` and `confirmErasure` set to `true` (400
   `DELETE_CONFIRMATION_REQUIRED`).
5. The body's `confirmTenantId` equals the identifier in the path (400
   `DELETE_CONFIRMATION_MISMATCH`).

The route then deletes every delegation posture of the tenant, deletes the tenant record
(conditioned on it existing), publishes `TenantDeletionRequested` and then `TenantDeleted`, and
returns the tenant identifier with status `deleted`. A false result from the record deletion
answers 404 and publishes nothing. The route does not inspect the result of either publish. Each
other domain erases its own data when it receives `TenantDeletionRequested`; the Tenants service
does not wait for them or verify the erasure.

**Listing and reading.**

- `GET /tenants` scans the Config table for records of entity type `TENANT`, follows every page
  of the scan and returns all matches as one page with `hasMore` false. The `status` query
  parameter filters by status when it is one of the four status values; any other value is
  ignored. A failed read raises an error instead of returning an empty list.
- `GET /tenants/{tenantId}` returns the full record.
- `GET /tenants/{tenantId}/summary` returns the identifier, name, status, `userCount` and
  `teamCount`. The route checks `platform.tenants:read` in the handler, so a platform operator
  need not be a member of the tenant. `userCount` counts every membership of the tenant in any
  status, through the members index. `teamCount` counts the tenant's active teams; a failed count
  of teams reads as 0.

**Display identity.** The display routes return `tenantId`, `name`, `isDefault`, `available` and
`branding`, and nothing else. `available` is true when the status is `active`, so a switcher can
grey out a tenant without learning why. The payload is built field by field, so an attribute
added to the record is not served by accident.

- `GET /tenants/{tenantId}/display` answers 404 for an unknown tenant.
- `GET /tenants/displays?ids=` takes a comma-separated list of tenant identifiers, removes
  duplicates, and returns the display records of the tenants that exist. It omits an unknown
  identifier instead of failing. An empty list returns an empty `items` array.

## States and transitions

```mermaid
stateDiagram-v2
    [*] --> provisioning: POST /tenants
    provisioning --> active: activation worker
    active --> inactive: deactivate
    active --> suspended: suspend
    inactive --> active: reactivate
    suspended --> active: reactivate
    inactive --> [*]: delete
```

The diagram shows the routes that move a tenant between statuses. A deleted tenant has no record,
so the `deleted` status appears only in the delete response.

| From | Route | To | Event |
|---|---|---|---|
| none | `POST /tenants` | `provisioning` | `TenantCreated` |
| `provisioning` | activation worker | `active` | `TenantActivated` |
| `active` | deactivate | `inactive` | `TenantDeactivated` |
| `active` | suspend | `suspended` | `TenantSuspended` |
| `inactive`, `suspended` | reactivate | `active` | `TenantReactivated` |
| `inactive` | `DELETE /tenants/{tenantId}` | record removed | `TenantDeletionRequested`, `TenantDeleted` |

## Interfaces

The routes are in [API](api.md). The events are in [events](events.md). Edge permissions are
listed in the [overview](overview.md#interfaces).

## Errors

| Code | Status | Condition |
|---|---|---|
| `TENANT_ACTIVATED_NOT_PUBLISHED` | 500 | The activation worker could not publish `TenantActivated`. The record is redelivered. |
| `CANNOT_DELETE_DEFAULT_TENANT` | 409 | Delete, deactivate, suspend or reactivate of the default tenant. The code is the same for all four. |
| `INVALID_TENANT_STATE_TRANSITION` | 409 | The tenant status does not allow the requested change. |
| `TENANT_NOT_INACTIVE` | 409 | Delete of a tenant that is not `inactive`. |
| `DELETE_CONFIRMATION_REQUIRED` | 400 | `confirm` or `confirmErasure` is not `true`. |
| `DELETE_CONFIRMATION_MISMATCH` | 400 | `confirmTenantId` differs from the path identifier. |
| `DELEGATION_DENIED` | 403 | A caller who is not a platform actor changes a reserved or forced capability. Not reachable through the current edge mapping. |
| `NOT_FOUND` | 404 | The tenant does not exist. |
| `BAD_REQUEST` | 400 | A request body that fails validation, an update with no field, or more than 50 identifiers in `ids`. |

## Limits

| Limit | Value |
|---|---|
| Name length | 2 to 100 characters |
| `limits.maxUsers` | 1 to 10,000 |
| `limits.maxStorageGb` | 1 to 100,000 |
| `limits.maxAssets` | 1 to 10,000,000 |
| `limits.maxCollections` | 1 to 100,000 |
| `branding.appName` | 1 to 100 characters |
| `branding.primaryColor` | `#RRGGBB` |
| Tenant identifiers per display batch | 50 |

The service stores the limit values. It does not enforce them.

## Related

- [Overview](overview.md)
- [Delegation](delegation.md)
- [Events](events.md)
- [Tenant scoping](../../concepts/tenancy.md)
