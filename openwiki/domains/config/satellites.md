---
type: Domain Topic
title: Config satellite regions
description: How the Config API registers, lists, updates, syncs, onboards and decommissions satellite regions, the records it stores for them, and their lifecycle states.
status: draft
owners:
- media-platform
sources:
- id: config-satellite-models
  title: backend/src/config/domain/satellite_models.py
  resource: ../../../backend/src/config/domain/satellite_models.py
- id: config-satellite-repository
  title: backend/src/config/infra/satellite_repository.py
  resource: ../../../backend/src/config/infra/satellite_repository.py
- id: config-satellite-owner
  title: backend/src/config/api/satellite_owner.py
  resource: ../../../backend/src/config/api/satellite_owner.py
- id: config-register-satellite
  title: backend/src/config/api/routes/register_satellite.py
  resource: ../../../backend/src/config/api/routes/register_satellite.py
- id: config-decommission-satellite
  title: backend/src/config/api/routes/decommission_satellite.py
  resource: ../../../backend/src/config/api/routes/decommission_satellite.py
- id: config-sync-satellite
  title: backend/src/config/api/routes/sync_satellite.py
  resource: ../../../backend/src/config/api/routes/sync_satellite.py
- id: config-validate-trust
  title: backend/src/config/api/routes/validate_trust.py
  resource: ../../../backend/src/config/api/routes/validate_trust.py
- id: config-generate-template
  title: backend/src/config/api/routes/generate_template.py
  resource: ../../../backend/src/config/api/routes/generate_template.py
- id: config-satellite-health-route
  title: backend/src/config/api/routes/satellite_health.py
  resource: ../../../backend/src/config/api/routes/satellite_health.py
- id: config-model-location-guard
  title: backend/src/config/infra/model_location_guard.py
  resource: ../../../backend/src/config/infra/model_location_guard.py
- id: config-version-checker
  title: backend/src/config/domain/version_checker.py
  resource: ../../../backend/src/config/domain/version_checker.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
---

# Config satellite regions

## Overview

A **satellite** is an AWS region, in the primary account or in a customer account, where Media
Lake runs connector and pipeline work away from the primary region. The Config API owns the
satellite records and starts the work that builds and removes the regional infrastructure. The
workers that do that work are described in [satellite provisioning](satellite-provisioning.md).

The API distinguishes three satellite types:

| Type | Meaning |
|---|---|
| `same-account` | A region of the primary account. |
| `cross-account-same-region` | A customer account, in the primary region. |
| `cross-account-cross-region` | A customer account, in another region. |

A **registration** records one cross-account onboarding: the target account, the regions, the
generated external ID and the roles the customer created. One registration produces one satellite
per region.

## Rules and behaviour

### Owner selection

Every satellite route acts for the caller's tenant. The query parameter `owner` selects the
reserved `PLATFORM` tenant instead: `owner=platform` needs the permission
`platform.locations:manage`, `owner=tenant` or no value selects the caller's tenant, and any
other value returns `400`. Runtime-model locations use `PLATFORM` satellites; see
[Models](../models/overview.md).

### Registering a same-account region

`POST /config/settings/regions` takes `region`, an optional `accountId` (empty or twelve digits)
and an optional `displayName`. With no `accountId` the service uses the account of the running
Lambda function. The satellite is always created as type `same-account`, whatever account the
request names.

1. The service rejects an existing record for the same tenant, region and account unless its
   status is `decommissioned` or `failed`. The rejection is `409` with `CONFLICT`.
2. It writes the record with status `provisioning` and a new id of the form `sat-…`. The write is
   conditional, so a concurrent registration also gets `409`. A `decommissioned` or `failed`
   record is replaced whole under the new id.
3. It starts a `PROVISION` execution of the satellite manager state machine, named
   `provision-{satelliteId}`.
4. It publishes `SatelliteRegistered` and returns `202` with `satelliteId`, `region`,
   `accountId` and `status`.

If the state machine cannot be started, the route logs the failure and still returns `202`. The
record then stays in `provisioning`.

### Cross-account onboarding

1. `POST /config/settings/regions/generate-template` takes `targetAccountId` (twelve digits),
   `regions` (at least one) and optional `enabledServices` (default `connectors` and `pipelines`)
   and `displayName`. It rejects a registration for the same account whose status is `active`,
   `pending` or `validating` with `409`. It creates an external ID of the form
   `ml-ext-{tenantId}-{12 hex digits}`, invokes the template generator synchronously, stores the
   registration with status `pending` and returns `202` with the template text, the Media Lake
   principal and a trust policy snippet. A generator failure returns `502`
   `TEMPLATE_GENERATION_FAILED`.
2. The customer deploys the template in the target account.
3. `POST /config/settings/regions/validate-trust` takes `registrationId`, `trustRoleArn` and
   `executionRoleArn`. The service assumes the trust role with the stored external ID for 900
   seconds. If that fails the route returns `403` `CROSS_ACCOUNT_TRUST_FAILED`. On success it sets
   the registration to `validating`, creates one `provisioning` satellite per region, and starts
   one `PROVISION` execution for each. A region equal to the primary region gets type
   `cross-account-same-region`, any other region `cross-account-cross-region`. A region whose
   satellite already exists is skipped. The route returns `202` with the satellites it created.
4. `POST /config/settings/regions/update-template` takes `registrationId`, `regions` and optional
   `enabledServices`. It regenerates the template for the stored account and external ID, then
   replaces the registration's regions, services and template fields. It returns `200`. An unknown
   registration returns `404`.

After validation succeeds the service never changes the registration's status again. It stays
`validating`, so `generate-template` keeps returning `409` for that account.

`GET /config/settings/regions/registrations/{accountId}` returns the registration for a target
account, or `404`. The onboarding template version is `1.1.0`, and the template, both template
routes and the version checker all use that value.

### Reading and updating

- `GET /config/settings/regions` returns a list whose first entry is the primary region
  (`type: primary`, `status: active`) followed by every satellite of the owner.
- `GET /config/settings/regions/{satelliteId}` returns the record. The response includes the role
  ARNs and the external ID of a cross-account satellite. The `model_runtime` extension is never
  returned.
- `PATCH /config/settings/regions/{satelliteId}` changes `displayName` (at most 255 characters)
  and `description` (at most 1,000). At least one must be present.

### Health

`GET /config/settings/regions/{satelliteId}/health` reports the recorded `status`, a health
`band` and a `lifecycle`. It makes no probe. `active` maps to the `healthy` band, `degraded` to
`degraded`, `failed` to `error`, and every other status to `unknown`.
`GET /config/settings/regions/health` rolls up the satellites whose status is `active` or
`degraded`: it returns `totalActive`, the worst band, the count per band and the per-satellite
entries.

### Sync

`POST /config/settings/regions/{satelliteId}/sync` takes an optional `syncType` of `layers`,
`artifacts` or `all`. It starts a `SYNC` execution named `sync-{satelliteId}-{syncType}` and
returns `202` with `satelliteId`, `syncType` and `status: syncing`. A `SYNC` execution of the manager converges the same-account
redrive role and forwarding rule only; it does not copy layers or artifacts. See
[satellite provisioning](satellite-provisioning.md#sync).

### Decommissioning

`DELETE /config/settings/regions/{satelliteId}` accepts `force=true`, `1` or `yes`.

1. A satellite that hosts a runtime-model location is refused with `409`
   `MODEL_LOCATION_ATTACHED`, with or without `force`. The guard blocks while the record has a
   `model_runtime` extension, or while the runtime table's `satellite-attachment-index` lists an
   attachment on the satellite that is not `released`. It also blocks when the runtime table
   cannot be read.
2. The service sets the status to `decommissioning`, conditional on no `model_runtime`
   extension, and starts a `DECOMMISSION` execution named
   `decommission-{satelliteId}-{8 hex digits}`.
3. It returns `202` with `status: decommissioning`.

The manager removes the regional infrastructure; see
[satellite provisioning](satellite-provisioning.md#decommissioning).

## States and transitions

```mermaid
stateDiagram-v2
    [*] --> provisioning : register, validate-trust
    provisioning --> active : provisioning succeeds
    provisioning --> failed : a step fails
    active --> degraded : health check fails
    degraded --> active : health check passes
    active --> decommissioning : DELETE
    degraded --> decommissioning : DELETE
    decommissioning --> decommissioned : teardown succeeds
    decommissioning --> failed : a step fails
    decommissioning --> active : a model location attaches
    decommissioned --> provisioning : register again
    failed --> provisioning : register again
```

The diagram shows the statuses a satellite record takes and the event that moves it between them.
The enumeration also holds `pending` and `validating`, which no route or worker writes to a
satellite record.

## Interfaces

| Route | Permission |
|---|---|
| `GET /config/settings/regions`, `GET` of one region, its health, the aggregate health and a registration | `config:read` |
| `POST /config/settings/regions`, `PATCH` and `DELETE` of one region, `POST` of `sync`, `generate-template`, `update-template` and `validate-trust` | `config:update` |

## Errors

| Status | Code | Condition |
|---|---|---|
| 400 | Validation error | A region that does not match `^[a-z]{2}-[a-z]+-\d+$`, an account id that is not twelve digits, an unknown `owner`, or a body with no updatable field. |
| 403 | Forbidden | `owner=platform` without `platform.locations:manage`. The message is `platform.locations:manage is required for PLATFORM satellites`. |
| 403 | `CROSS_ACCOUNT_TRUST_FAILED` | The trust role cannot be assumed with the stored external ID. |
| 404 | Not found | An unknown satellite or registration. |
| 409 | `CONFLICT` | A live satellite or registration exists for the region and account, or the account. |
| 409 | `MODEL_LOCATION_ATTACHED` | A runtime-model location blocks decommissioning. `details.locations` lists them. |
| 500 | `CONFIGURATION_ERROR` | A stored registration has no external ID. |
| 502 | `TEMPLATE_GENERATION_FAILED` | The template generator failed. |

## Limits

| Limit | Value |
|---|---|
| Display name | 255 characters. |
| Description | 1,000 characters. |
| Trust validation session | 900 seconds. |
| Time a cross-account template link stays valid | 7 days, and only when a template bucket is configured. No stack sets one, so `templateUrl` and `expiresAt` are empty. |

## Related

- [Overview](overview.md)
- [Satellite provisioning](satellite-provisioning.md)
- [Events](events.md)
- [API](api.md)
- [Satellite regions](../../concepts/satellite-regions.md)
