---
type: Domain Reference
title: Config events
description: The events the Config service publishes and consumes, their payload fields, who publishes each, and how delivery behaves.
status: draft
owners:
- media-platform
sources:
- id: config-events
  title: backend/src/config/domain/events.py
  resource: ../../../backend/src/config/domain/events.py
- id: config-search-profile-routes
  title: backend/src/config/api/routes/search_profiles.py
  resource: ../../../backend/src/config/api/routes/search_profiles.py
- id: config-provision
  title: backend/src/config/workers/satellite_manager/provision.py
  resource: ../../../backend/src/config/workers/satellite_manager/provision.py
- id: config-decommission
  title: backend/src/config/workers/satellite_manager/decommission.py
  resource: ../../../backend/src/config/workers/satellite_manager/decommission.py
- id: config-project-binding-revision
  title: backend/src/config/workers/project_binding_revision/handler.py
  resource: ../../../backend/src/config/workers/project_binding_revision/handler.py
- id: projection-revision-activated-schema
  title: contracts/events/projection-revision-activated.schema.json
  resource: ../../../contracts/events/projection-revision-activated.schema.json
- id: config-service-stack
  title: infra/stacks/config_service_stack.py
  resource: ../../../infra/stacks/config_service_stack.py
- id: consumers
  title: contracts/consumers.json
  resource: ../../../contracts/consumers.json
---

# Config events

## Overview

The Config service publishes its events with source `media-lake.config`. Each event is a data
class in `backend/src/config/domain/events.py`. No event of this service has a schema in
`contracts/events/`; the data classes define the payloads. The service consumes one event, which
has a schema.

## Delivery

- **Direct publication.** Every event is published after the write it reports, with
  `publish_event` on the application bus. There is no outbox. The routes and workers ignore the
  value `publish_event` returns, so a publication that fails is not reported to the caller.
- **Envelope.** `publish_event` adds `event_id`, `tenant_id` and `correlation_id` to the payload
  fields.
- **Satellite events** originate in the Config API function, the satellite manager and the layer
  and artifact sync workers. The manager and workers hold `events:PutEvents` on the bus.
- **Search profile events** originate in the Config API function, which holds `events:PutEvents`
  on the bus. Each event of the publish family carries the whole profile, so the consumer never
  calls back to Config.

## Emitted events

### Satellite events

| Event | Published when | Payload |
|---|---|---|
| `SatelliteRegistered` | A same-account region is registered. | `satellite_id`, `tenant_id`, `region`, `account_id`, `satellite_type`, `registered_by` |
| `SatelliteRegionProvisioned` | Provisioning finishes and the record becomes `active`. | `satellite_id`, `tenant_id`, `region`, `account_id`, `event_bus_arn`, `artifact_bucket`, `pipeline_io_bucket` |
| `SatelliteProvisioningFailed` | A provisioning step fails. | `satellite_id`, `tenant_id`, `region`, `account_id`, `failed_step`, `error` |
| `SatelliteRegionDecommissioned` | A satellite record becomes `decommissioned`, including when the shared regional foundation stays. | `satellite_id`, `tenant_id`, `region`, `account_id` |
| `SatelliteLayerSyncFailed` | A layer sync to one satellite fails. | `satellite_id`, `tenant_id`, `region`, `account_id`, `layer_name`, `error` |
| `SatelliteArtifactSyncFailed` | An artifact sync to one satellite fails. | `satellite_id`, `tenant_id`, `region`, `account_id`, `error` |

`SatelliteArtifactSyncFailed` is published only by a worker that no stack deploys and no trigger
invokes; see [satellite provisioning](satellite-provisioning.md). A
cross-account `SatelliteRegistered` is never published, because `validate-trust` creates its
satellites without it.

### Search profile events

| Event | Published when | Payload |
|---|---|---|
| `SearchProfilePublished` | A publish ends in `published`. | `tenant_id`, `profile_id`, `revision`, `status`, `profile`, `degradations`, `performed_by` |
| `SearchProfileDegraded` | A publish ends in `published_degraded`. | The same fields. |
| `SearchProfileBlocked` | A publish ends in `blocked`. | The same fields. |
| `SearchProfileArchived` | A profile is archived. | `tenant_id`, `profile_id`, `revision`, `profile`, `performed_by` |
| `SearchProfileDeleted` | A profile is deleted. | `tenant_id`, `profile_id`, `performed_by` |
| `SearchDefaultProfileChanged` | The tenant default moves to another profile. | `tenant_id`, `profile_id`, `performed_by` |

A blocked profile is published as an event so that the Search service knows the profile exists
and cannot run; resolution then falls through to the tenant default. The Search service consumes
these events in its worker `project_search_profiles`, as described in
[search](../search/overview.md).

### Release flag events

| Event | Published when | Payload |
|---|---|---|
| `ReleaseFlagChanged` | `PATCH /config/release-flags` changes a flag's effective value or stored state. One event per changed key; a write that changes nothing publishes none. | `key`, `old_value`, `new_value`, `old_source`, `new_source` (`stored` or `default`), `actor`, `tenant_id` (always `default`) |

The audit service captures it with every other `media-lake.*` event. See
[platform settings](platform-settings.md).

### Defined and not published

`domain/events.py` also defines `TenantCreated`, `TenantUpdated`, `TenantDeactivated`,
`TenantReactivated` and `TenantDeleted`. Nothing in the Config service publishes them. The unused
`TenantMemberAdded`, `TenantMemberRemoved` and `TenantMemberRoleChanged` classes were deleted. The tenant lifecycle
events are published by the Tenants service; see [tenants](../tenants/overview.md).

## Consumed events

| Event | Source | Handler | Contract |
|---|---|---|---|
| `ProjectionRevisionActivated` | `media-lake.search` | `project_binding_revision` | `contracts/events/projection-revision-activated.schema.json` |

A rule on the application bus matches the source and detail type and sends the event to the queue
`config-binding-projection`. The worker reads batches of up to 10 and reports each failed message
separately; a message that keeps failing moves to the queue's dead-letter queue, which has an alarm
on the age of its oldest message. The handler is registered in `contracts/consumers.json` as `config-project-binding-revision`.
See [search profiles](search-profiles.md#binding-projection).

## Related

- [Overview](overview.md)
- [Satellite provisioning](satellite-provisioning.md)
- [Search profiles](search-profiles.md)
- [Architecture](architecture.md)
