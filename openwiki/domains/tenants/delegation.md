---
type: Domain Topic
title: Capability delegation
description: How the platform controls which tenant settings a tenant administrator may change, and how the gate enforces that control.
status: draft
owners:
- media-platform
sources:
- id: tenants-delegation-domain
  title: backend/src/tenants/domain/delegation.py
  resource: ../../../backend/src/tenants/domain/delegation.py
- id: tenants-delegation-gate
  title: backend/src/tenants/api/services/delegation_gate.py
  resource: ../../../backend/src/tenants/api/services/delegation_gate.py
- id: tenants-manage-delegation
  title: backend/src/tenants/api/routes/manage_delegation.py
  resource: ../../../backend/src/tenants/api/routes/manage_delegation.py
- id: tenants-manage-tenants
  title: backend/src/tenants/api/routes/manage_tenants.py
  resource: ../../../backend/src/tenants/api/routes/manage_tenants.py
- id: tenants-repository
  title: backend/src/tenants/infra/repository.py
  resource: ../../../backend/src/tenants/infra/repository.py
- id: seed-registry
  title: layers/shared-utilities/python/shared_utilities/system_config_seeds.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/system_config_seeds.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
---

# Capability delegation

## Overview

Each tenant-configurable capability carries a delegation posture that a platform actor controls.
The posture says whether a tenant administrator may change the capability. The tenant
configuration routes check the posture before they write.

## Rules and behaviour

**Postures.**

| Posture | Meaning |
|---|---|
| `delegated` | A tenant administrator may change the capability. |
| `reserved` | The platform controls the capability. A change by a tenant administrator is denied. |
| `forced` | Allowed only for the capability `features`. A change by a tenant administrator is denied, and the record carries a `forcedValue`. |

**Capabilities and defaults.** A posture record exists only when a platform actor has set one or
the provisioning worker has seeded one. Without a record, the default applies. A capability
that the model does not know defaults to `reserved`.

| Default | Capabilities |
|---|---|
| `delegated` | `branding`, `features`, `onboarding_experience`, `limits`, `collection_types`, `connectors` |
| `reserved`, and a platform actor may delegate it | `bucket_infrastructure`, `default_tenant_setting`, `system_setup_walkthrough`, `regions_satellites`, `capability_registry`, `schemas`, `prompts`, `templates`, `node_presets` |
| `reserved`, never delegatable | `tenant_lifecycle`, `delegation_control` |

The service rejects any posture other than `reserved` on a never-delegatable capability, so a
tenant administrator can never gain control of the tenant lifecycle or of the delegation control
itself.

**Setting a posture.** `PUT /tenants/{tenantId}/delegation/{capability}` takes a `posture` and an
optional `forcedValue`. It rejects, with 400 `VALIDATION_ERROR`:

- an unknown capability;
- a posture other than `reserved` on a never-delegatable capability;
- `forced` on any capability except `features`;
- `forced` without a `forcedValue`.

A valid request overwrites the record for that capability in the Config table, with the caller's
user identifier (or `platform`) and the time. The route does not check that the tenant exists, so
a request for an unknown tenant writes a posture record and answers 200. The route publishes no event and answers with the
capability, posture and `forcedValue`.

**Reading postures.** `GET /tenants/{tenantId}/delegation` returns one item for every known
capability, sorted by name. Each item has `capability`, `posture`, `forcedValue` and `source`,
which is `override` when a record exists and `default` otherwise. The route does not check that
the tenant exists.

**The gate.** `PATCH /tenants/{tenantId}/limits`, `/features` and `/branding` call
`enforce_capability_change` for the capability `limits`, `features` or `branding` before they
write.

1. A caller who holds `platform.tenants:update`, `platform.*:*` or `platform:*` is a platform
   actor and is never gated.
2. For any other caller, the gate reads the posture record, or the default when there is none.
3. A `reserved` or `forced` posture denies the change with 403 `DELEGATION_DENIED`. A `delegated`
   posture allows it.

The edge maps these three routes to `platform.tenants:update`, which a tenant administrator's
`*:*` does not satisfy. A caller reaches the gate only after passing that check. Every holder of
that permission is a platform actor, so the gate denies nothing through these routes under the
current edge mapping. It takes effect only if the edge permission for these routes is relaxed.

**Seeding.** The permissions provisioning worker writes a posture for each new tenant through the
seed registry: `delegated` for `features`, `limits`, `branding` and `collection_types`, and
`reserved` for `schemas`, `prompts`, `templates` and `node_presets`. The worker writes the same
record shape as this service's repository, because a domain's code cannot import another's.
Deleting a tenant deletes all of its posture records.

## Interfaces

The routes are in [API](api.md). The edge permissions are `platform.tenants:read` for the list and
`platform.tenants:update` for setting a posture, so a tenant administrator holds neither.

## Errors

| Code | Status | Condition |
|---|---|---|
| `VALIDATION_ERROR` | 400 | The posture is not valid for the capability. |
| `BAD_REQUEST` | 400 | The `posture` is not one of `delegated`, `reserved` or `forced`. |
| `DELEGATION_DENIED` | 403 | A caller who is not a platform actor changes a `reserved` or `forced` capability. Not reachable through the current edge mapping. |

## Related

- [Overview](overview.md)
- [Lifecycle](lifecycle.md)
- [Permissions](../permissions/overview.md)
