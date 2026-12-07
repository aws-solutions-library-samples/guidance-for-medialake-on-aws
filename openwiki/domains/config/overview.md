---
type: Domain Overview
id: domain-config
title: Config
description: The Config service stores platform and tenant settings, manages satellite regions, and authors the search profiles that the Search service executes.
status: draft
owners:
- media-platform
resource_refs:
- stack:ConfigServiceStack
- domain-layer:domain-config
sources:
- id: backend-src-config
  title: backend/src/config
  resource: ../../../backend/src/config
- id: config-stack
  title: infra/stacks/config_service_stack.py
  resource: ../../../infra/stacks/config_service_stack.py
- id: config-satellite-support
  title: infra/constructs/domain/satellite_support.py
  resource: ../../../infra/constructs/domain/satellite_support.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
- id: config-constants
  title: infra/constants/_services/config.py
  resource: ../../../infra/constants/_services/config.py
- id: consumers
  title: contracts/consumers.json
  resource: ../../../contracts/consumers.json
---

# Config

## Purpose

The Config service holds the settings that shape a Media Lake deployment and its tenants. It
stores the platform's feature defaults and onboarding state, each tenant's theme and onboarding
policy, and the system collection types. It registers and removes **satellite regions**, the
extra regions and customer accounts where connectors and pipelines run. It is also where tenants
author **search profiles**, which the Search service executes.

## Responsibilities

The service owns:

- system settings, the system-setup onboarding state and each tenant's onboarding policy;
- each tenant's theme policy and branding;
- the system collection types the application offers;
- satellite records, cross-account registrations, and the onboarding template;
- the satellite manager that provisions, synchronizes and decommissions a satellite region;
- search profile records, their lifecycle, the publish gate and the tenant default pointer;
- Config's copy of each tenant's activated search field bindings;
- the seed that writes the default tenant's configuration row and the system collection types.

It does not own:

| Concern | Owner |
|---|---|
| Tenant records, membership and tenant lifecycle events | [Tenants](../tenants/overview.md) |
| Permission definitions and sets | [Permissions](../permissions/overview.md) |
| Executing a search, and Search's copy of profiles | [Search](../search/overview.md) |
| The schemas and fields a profile may bind | [Schema](../schema/overview.md) |
| Vector indexes | [Indexes](../indexes/overview.md) |
| Runtime-model locations that use `PLATFORM` satellites | [Models](../models/overview.md) |

## Key concepts

| Term | Meaning |
|---|---|
| Satellite | A region in the primary account or in a customer account, with its own buckets, event bus and forwarding path to the primary bus. |
| Satellite manager | The Lambda function, run by a state machine, that builds and removes a satellite's regional foundation. |
| Registration | The record of one cross-account onboarding: target account, regions, external ID and roles. |
| External ID | A generated value that the customer's trust role requires when the manager assumes it. |
| `PLATFORM` tenant | A reserved owner of satellites that runtime-model locations use. |
| Search profile | A tenant's search experience, authored here and executed by Search. |
| Channel | One index that a profile retrieves from, lexical, vector or provider. |
| Binding | The link from a logical schema field to a physical index field for an operation. |
| Publish gate | The check that turns a profile and the bindings into `published`, `published_degraded` or `blocked`. |
| Theme policy | A tenant's default theme, color mode, hidden themes and branding. |

## Architecture

```mermaid
flowchart LR
    users[Web application and administrators] --> api[Config API]
    api --> table[(config table)]
    api --> sfn[[Satellite manager state machine]]
    sfn --> mgr[Satellite manager]
    mgr --> sat[(Satellite regions)]
    mgr --> table
    api --> bus{{Event bus}}
    mgr --> bus
    bus --> search[Search service]
    search -- ProjectionRevisionActivated --> bus
    bus --> bp[Binding projector]
    bp --> table
    api -. signed requests .-> others[Schema and Indexes APIs]
```

The diagram shows the API and its table, the path from an API call to the satellite manager, and
the events that carry search profiles to the Search service and activated bindings back.

One API function serves every route under `/config`. Background functions run the satellite manager, the layer and artifact sync, the template
generator, the binding projector and the seed. See [architecture](architecture.md).

## Data model

The service keeps every record in one table, `config`, in partitions keyed by tenant.

```mermaid
erDiagram
    TENANT ||--o| THEME_POLICY : has
    TENANT ||--o| ONBOARDING_POLICY : has
    TENANT ||--o{ SATELLITE : owns
    TENANT ||--o{ REGISTRATION : owns
    TENANT ||--o{ SEARCH_PROFILE : owns
    TENANT ||--o| DEFAULT_PROFILE_POINTER : has
    TENANT ||--o{ BINDING_PROJECTION : has
    REGISTRATION ||--o{ SATELLITE : "produces, one per region"
    SEARCH_PROFILE {
        string profile_id
        int revision
        string status
    }
    SATELLITE {
        string satellite_id
        string region
        string account_id
        string status
        string type
    }
    REGISTRATION {
        string registration_id
        string target_account_id
        string status
    }
    BINDING_PROJECTION {
        string projection
        int revision
    }
```

The diagram shows the records a tenant owns and the one-to-many link from a registration to its
satellites.

| Record | Partition key | Sort key |
|---|---|---|
| System settings | `TENANT#default#SYSTEM_SETTINGS` | `SETTINGS` |
| Collection type | `TENANT#{tenantId}#SYSTEM` | `COLLTYPE#{id}` |
| System-setup onboarding state | `SYSTEM#ONBOARDING` | `STATE` |
| Tenant onboarding policy | `TENANT#{tenantId}` | `ONBOARDING_POLICY` |
| Theme policy | `TENANT#{tenantId}` | `THEME_POLICY` |
| Satellite | `TENANT#{tenantId}` | `SATELLITE#region#{region}#account#{accountId}` |
| Registration | `TENANT#{tenantId}` | `REGISTRATION#{registrationId}` |
| Search profile | `TENANT#{tenantId}` | `SEARCHPROFILE#{profileId}` |
| Tenant default profile pointer | `TENANT#{tenantId}` | `SEARCHPROFILE#DEFAULT` |
| Binding projection | `TENANT#{tenantId}` | `BINDINGPROJECTION#{projection}#{revision}` |

A tenant's satellites use the tenant's partition, and the `PLATFORM` tenant's satellites use
`TENANT#PLATFORM`. A search profile item also carries `GSI1PK` `TENANT#{tenantId}#SEARCHPROFILE`
and `GSI1SK` `STATUS#{status}#{profileId}`. Business attributes are stored in snake_case.
The table also holds tenant rows owned by the Tenants service and search index rows owned by the
Indexes service. See [platform settings](platform-settings.md), [satellite regions](satellites.md)
and [search profiles](search-profiles.md).

## Interfaces

| Interface | Reference |
|---|---|
| HTTP API, `/config` | [API](api.md) |
| `GET` `/config/health` | A deep health check that calls `describe_table` on the `config` table, without reading items. It needs `platform.observability:read`. The body holds `domain`, `band`, `coldStart`, `checks` (each with `id`, `band`, and `latencyMs` or `error` when set) and `buildVersion` when set. The `band` is `healthy`, or `error` when the table check fails or the table name is unset. A check that takes longer than 3 seconds reports `unknown`. |
| Platform settings routes | [Platform settings](platform-settings.md) |
| Satellite routes | [Satellite regions](satellites.md), [Satellite provisioning](satellite-provisioning.md) |
| Search profile routes | [Search profiles](search-profiles.md), [Search profile validation](search-profile-validation.md) |
| Events | [Events](events.md) |
| Permissions | `backend/src/auth/custom_authorizer/route_permissions.py` |

The routes use these permissions.

| Routes | Permission |
|---|---|
| System settings and collection types, theme policy and satellite reads | `config:read` |
| Tenant onboarding policy, theme policy and satellite writes | `config:update` |
| `GET /config/theme-runtime` | `config.themes:read` |
| Search profile and field catalog reads | `search:read` |
| Search profile writes and default profile | `search:update` |
| `PATCH /config/system` | None at the edge; `platform.config:update` in the handler. |
| System-setup onboarding writes | None at the edge; `platform.onboarding:update` in the handler. |
| `GET /config/onboarding` and `GET /config/onboarding/tenant` | Any authenticated user. |
| `owner=platform` on a satellite route | `platform.locations:manage` |

## Configuration

The service has no block in the deployment configuration file. It reads these settings from the
environment of its functions.

| Variable | Used by | Meaning |
|---|---|---|
| `CONFIG_TABLE_NAME` | Every function | The `config` table. |
| `MODELS_RUNTIME_TABLE_NAME` | API, manager | The runtime models table, for the decommission guard. |
| `SATELLITE_MANAGER_STATE_MACHINE_ARN` | API | The state machine that the satellite routes start. |
| `CF_TEMPLATE_GENERATOR_ARN` | API | The function that builds onboarding templates. |
| `PLATFORM_API_BASE_URL` | API | The platform API base URL for the Schema and Indexes calls. |
| `PRIMARY_REGION`, `MEDIA_LAKE_ACCOUNT_ID`, `RESOURCE_PREFIX` | API, workers | Naming and trust anchors. |
| `PRIMARY_ARTIFACT_BUCKET` | Manager, sync workers | The layer-artifacts bucket. |
| `SATELLITE_ROLE_BOUNDARY_ARN`, `SATELLITE_FORWARDING_ROLE_ARN` | Manager | The boundary policy and the same-account forwarding role. |
| `SATELLITE_LAYER_BUILD_PROJECTS` | Layer sync | A map from CodeBuild project name to layer name. |

## Dependencies

| Calls | For |
|---|---|
| Schema API | The compiled artifact and list of schema blocks, for the field catalog. |
| Indexes API | The tenant's active vector indexes, for the channel picker. |
| Step Functions, Lambda | Starting the manager and invoking the template generator. |
| STS | Assuming the customer trust role, and each satellite's provisioning role. |
| S3, EventBridge, SQS, IAM, Lambda in a satellite | Building and removing the regional foundation. |
| CodeBuild events | Triggering the layer sync. |
| Runtime models table | Reading attachments to a satellite. |

| Called by | For |
|---|---|
| The web application | Settings, theme, onboarding, regions and profiles. |
| Search | Profile events, and the `ProjectionRevisionActivated` events it publishes for Config. |
| Models | `PLATFORM` satellites and the `MODEL_RUNTIME` action of the manager. |

## Security and tenancy

- Every tenant record lives in the tenant's own partition, and a route reads and writes the
  caller's tenant. The exceptions are system settings and collection types, which always use the
  `default` tenant's records, and satellite routes with `owner=platform`.
- Writes to deployment-wide records need a platform scope that a tenant administrator's `*:*`
  does not satisfy.
- A cross-account satellite is reached through a trust role that requires a generated external
  ID. The manager's role may assume roles in other accounts and has explicit denies for assuming
  any role in its own account and for reading, changing or invoking functions in the primary
  region.
- The only IAM role the manager creates in the primary account is the redrive role, under a
  permissions boundary that the stack owns.
- A satellite response includes the role ARNs and external ID of a cross-account satellite.
- The Config API function has read and write access to the Users table and the variable
  `USERS_TABLE_NAME`, and no code in the service uses either.
- Profile events carry the whole profile, so consumers hold no credentials for Config.

## Limits

| Limit | Value | Reference |
|---|---|---|
| Satellite display name, description | 255 and 1,000 characters | [Satellite regions](satellites.md) |
| Theme default id | 1 to 128 characters | [Platform settings](platform-settings.md) |
| Satellite manager execution | 1 hour | [Satellite provisioning](satellite-provisioning.md) |
| Fusion depth ceiling | 1,000 | [Search profile validation](search-profile-validation.md) |
| Moment span ceiling | 600 seconds | [Search profile validation](search-profile-validation.md) |
| Keyword clauses per channel | 1,024 | [Search profile validation](search-profile-validation.md) |
| Vector index pages read for the picker | 5 pages of 100 | [Search profiles](search-profiles.md) |

## Operations

- The queue `config-binding-projection` has a dead-letter queue. An alarm fires when its oldest message is older than 360 seconds, and a second alarm fires when the escalator records a failed message from it.
- The manager publishes the metrics `SatelliteProvisioned`, `SatelliteProvisioningFailed`,
  `SatelliteDecommissioned` and `SatelliteDecommissioningFailed`. The layer and artifact sync
  workers publish `SatelliteLayerSyncSuccess`, `SatelliteLayerSyncFailed`,
  `SatelliteArtifactSyncSuccess` and `SatelliteArtifactSyncFailed`, and
  `SatelliteInventoryReadFailed` when the satellite scan fails.
- A failed provisioning or decommission step leaves the record in `failed`, with the step in the
  event. Registering the region again replaces a `failed` or `decommissioned` record.
- The manager records the same-account redrive role, function, queue and rule for the teardown
  sweep under tenant `platform` and service `config`.
- The state machine logs every event and has tracing on.

## Related

- [Platform settings](platform-settings.md)
- [Satellite regions](satellites.md)
- [Satellite provisioning](satellite-provisioning.md)
- [Search profiles](search-profiles.md)
- [Search profile validation](search-profile-validation.md)
- [Events](events.md)
- [Architecture](architecture.md)
- [API](api.md)
- [Satellite regions concept](../../concepts/satellite-regions.md)
