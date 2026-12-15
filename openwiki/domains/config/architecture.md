---
type: Domain Reference
title: Config architecture
description: The components of the Config service, what triggers each function, the stores it uses, and code-derived structural facts.
status: draft
owners:
- media-platform
resource_refs:
- stack:ConfigServiceStack
- domain-layer:domain-config
sources:
- id: config-service-stack
  title: infra/stacks/config_service_stack.py
  resource: ../../../infra/stacks/config_service_stack.py
- id: config-satellite-support
  title: infra/constructs/domain/satellite_support.py
  resource: ../../../infra/constructs/domain/satellite_support.py
- id: config-api-handler
  title: backend/src/config/api/handler.py
  resource: ../../../backend/src/config/api/handler.py
- id: config-workers
  title: backend/src/config/workers
  resource: ../../../backend/src/config/workers
- id: config-seed-handler
  title: infra/custom_resources/seed_tenant_resources/handler.py
  resource: ../../../infra/custom_resources/seed_tenant_resources/handler.py
provenance:
  extracted:
  - '35 HTTP route(s) parsed from @app.<verb>() decorators (verb+path).'
  - '22 event class(es) defined in domain/events.py; 10 class(es) confirmed emitted via a direct publish_event(Class(...)) call.'
  - 'Emission mechanisms detected: direct_publish_event_class, boto3_put_events.'
  - 'CDK detail_type patterns in the service stack: EventTypes.PROJECTION_REVISION_ACTIVATED, TenantDeletionRequested.'
  - 'DynamoDB table_name values declared in the service stack: "config".'
  - '9 worker directory/directories with handler.py.'
  inferred:
  - The components, triggers and stores of the Config service.
---

# Config architecture

## Components

```mermaid
flowchart LR
    client[API clients] --> gw[API Gateway]
    gw --> api[Config API function]
    api --> table[(config table)]
    api --> sfn[[Satellite manager state machine]]
    api --> gen[Template generator]
    api -. signed requests .-> schema[Schema API]
    api -. signed requests .-> idx[Indexes API]
    api --> bus{{Event bus}}
    sfn --> mgr[Satellite manager]
    mgr --> table
    mgr --> sat[(Satellite accounts and regions)]
    mgr --> bus
    cb[CodeBuild layer build] -- build succeeded --> ls[Layer sync]
    ls --> sat
    ls --> table
    bus -- ProjectionRevisionActivated --> q[[config-binding-projection]]
    q --> bp[Binding projector]
    bp --> table
    seed[Seed custom resource] --> table
```

The diagram shows the API function and its stores, the state machine that drives the satellite
manager, the layer sync trigger, and the queue that feeds the binding projector.

The service is deployed by `ConfigServiceStack`. One Lambda function, `ConfigApi`, serves every
route under `/config`, behind the shared API Gateway authorizer.

## Functions

| Function | Trigger | Purpose |
|---|---|---|
| `ConfigApi` | API Gateway, `/config`. | Serves the routes in [API](api.md). |
| `config-binding-projector` | SQS queue `config-binding-projection`, batches of 10. | Writes Config's copy of an activated binding revision. |
| `satellite-manager` | The state machine `{prefix}-{env}-satellite-region-manager`. | Provisions, synchronizes and decommissions satellites. |
| `satellite-layer-sync` | EventBridge rule `{prefix}-{env}-satellite-layer-sync-trigger` on a successful CodeBuild build of a satellite-synced layer. | Publishes the new layer in every active satellite. |
| `satellite-artifact-sync` | None. | Copies connector and node artifacts to a satellite. |
| `cf-template-generator` | Synchronous invoke by `ConfigApi`. | Builds the cross-account onboarding template. |
| `tenant-resources-seed` | CloudFormation custom resource. | Seeds the default tenant's configuration row, and reconciles every provisioned tenant when the seed definitions change. |

The satellite manager, layer sync and artifact sync functions run as the one manager role.
Their code lives under `backend/src/config/workers/`, together with three directories that no stack
deploys: `satellite_health_check`, `service_proxy` and `satellite_redrive`. The redrive function
inside a satellite is created by the manager from an inline handler; see
[satellite provisioning](satellite-provisioning.md).

## Stores

| Store | Use |
|---|---|
| `config` table | Every record of this service: system settings, onboarding, theme policy, satellites, registrations, search profiles and binding projections. The table has a stream with new and old images and one global secondary index, `GSI1`, which the Indexes service uses. It also holds tenant rows that the Tenants service owns. |
| Runtime models table | Read-only, through `satellite-attachment-index`, to decide whether a satellite may be decommissioned. |
| Primary `artifacts` bucket | Source of the layer ZIP (`layers/`) and of connector artifacts (`connectors/`). The manager role reads those two prefixes only. |
| SSM parameters | The manager role ARN, the state machine ARN, and the shared authorizer and API endpoint. |

## Related

- [Overview](overview.md)
- [Satellite provisioning](satellite-provisioning.md)
- [Events](events.md)
- [API](api.md)

---

Every section from here to the end of the page is derived from the code by
`tools/knowledge/refresh_structural_facts.py` and is not edited by hand.

## Structural facts

<!-- generated:facts:begin -->
## HTTP API (35 routes, verified from decorators)

- **GET** (16): `/config/onboarding`, `/config/onboarding/tenant`, `/config/settings/regions`, `/config/settings/regions/<satellite_id>`, `/config/settings/regions/<satellite_id>/health`, `/config/settings/regions/health`, `/config/settings/regions/registrations/<account_id>`, `/config/settings/search/default-profile`, `/config/settings/search/fields`, `/config/settings/search/profiles`, `/config/settings/search/profiles/<profile_id>`, `/config/settings/search/profiles/<profile_id>/dependencies`, `/config/settings/search/vector-indexes`, `/config/system`, `/config/theme-policy`, `/config/theme-runtime`
- **POST** (10): `/config/onboarding/reset`, `/config/settings/regions`, `/config/settings/regions/<satellite_id>/sync`, `/config/settings/regions/generate-template`, `/config/settings/regions/update-template`, `/config/settings/regions/validate-trust`, `/config/settings/search/profiles`, `/config/settings/search/profiles/<profile_id>/archive`, `/config/settings/search/profiles/<profile_id>/publish`, `/config/settings/search/profiles/<profile_id>/validate`
- **PUT** (4): `/config/onboarding/tenant`, `/config/settings/search/default-profile`, `/config/settings/search/profiles/<profile_id>`, `/config/theme-policy`
- **PATCH** (3): `/config/onboarding`, `/config/settings/regions/<satellite_id>`, `/config/system`
- **DELETE** (2): `/config/settings/regions/<satellite_id>`, `/config/settings/search/profiles/<profile_id>`

## Events

Defined in `domain/events.py` (22): `TenantCreated`, `TenantUpdated`, `TenantDeactivated`, `TenantReactivated`, `TenantDeleted`, `TenantMemberAdded`, `TenantMemberRemoved`, `TenantMemberRoleChanged`, `SatelliteRegistered`, `SatelliteRegionProvisioned`, `SatelliteProvisioningFailed`, `SatelliteRegionDecommissioned`, `SatelliteLayerSyncFailed`, `SatelliteDegraded`, `SatelliteArtifactSyncFailed`, `SearchProfilePublished`, `SearchProfileDegraded`, `SearchProfileBlocked`, `SearchProfileArchived`, `SearchProfileDeleted`, `SearchDefaultProfileChanged`, `TenantDataErased`.

Confirmed emitted via direct `publish_event(Class(...))` (10): `SatelliteArtifactSyncFailed`, `SatelliteDegraded`, `SatelliteLayerSyncFailed`, `SatelliteProvisioningFailed`, `SatelliteRegionDecommissioned`, `SatelliteRegionProvisioned`, `SatelliteRegistered`, `SearchDefaultProfileChanged`, `SearchProfileArchived`, `SearchProfileDeleted`.

Also emitted via factory/helper call(s): `event_class()`.

> Emission also uses indirection (boto3_put_events), so the confirmed-direct list is a **lower bound**; the full emitted set was not exhaustively traced.

## Consumed events (registry)

`contracts/consumers.json` registers this domain as consuming: `projection-revision-activated`, `tenant-deletion-requested`. Corroborate with the domain CDK rule before treating as live.

## CDK EventBridge detail-type patterns

`EventTypes.PROJECTION_REVISION_ACTIVATED`, `TenantDeletionRequested`

Literal/symbolic patterns from the service stack; symbolic constants are not rewritten as guessed wire values.

## Worker directories with handler.py (9)

`cf_template_generator`, `project_binding_revision`, `satellite_artifact_sync`, `satellite_health_check`, `satellite_layer_sync`, `satellite_manager`, `satellite_redrive`, `service_proxy`, `tenant_erasure`

Trigger type (queue/stream/schedule/rule) is not inferred from the name; check the CDK event source.

## Python domain modules (7)

`events`, `models`, `proxy_resolver`, `satellite_models`, `search_binding`, `search_profile`, `version_checker`

## DynamoDB tables (declared in service stack)

`"config"`

## shared_utilities imports (AST)

`(root)`, `config_utils`, `dynamo_utils`, `events`, `exceptions`, `health`, `health_route`, `id_utils`, `models`, `request_context`, `runtime_registry`, `sdk_retry`, `service_signing`, `service_urls`
<!-- generated:facts:end -->
