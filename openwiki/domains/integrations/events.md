---
type: Domain Reference
title: Integrations events
description: The events the Integrations service publishes, which code emits each one, and how they are delivered.
status: draft
owners:
- media-platform
sources:
- id: integrations-events
  title: backend/src/integrations/domain/events.py
  resource: ../../../backend/src/integrations/domain/events.py
- id: integrations-services
  title: backend/src/integrations/domain/services.py
  resource: ../../../backend/src/integrations/domain/services.py
- id: integrations-sfn-routes
  title: backend/src/integrations/api/routes/sfn_targets.py
  resource: ../../../backend/src/integrations/api/routes/sfn_targets.py
- id: integrations-reminder-worker
  title: backend/src/integrations/workers/rotation_reminder/handler.py
  resource: ../../../backend/src/integrations/workers/rotation_reminder/handler.py
- id: integrations-refresh-worker
  title: backend/src/integrations/workers/token_refresh/handler.py
  resource: ../../../backend/src/integrations/workers/token_refresh/handler.py
- id: shared-events
  title: layers/shared-utilities/python/shared_utilities/events.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/events.py
- id: shared-event-groups
  title: layers/shared-utilities/python/shared_utilities/event_groups.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/event_groups.py
- id: consumers
  title: contracts/consumers.json
  resource: ../../../contracts/consumers.json
---

# Integrations events

## Overview

The Integrations service publishes events with the source `media-lake.integrations`. Only
`IntegrationAuthorizationLost` has a schema in `contracts/events/`; the other events are defined by
the classes in `backend/src/integrations/domain/events.py` and the worker code. The connectors
service consumes `IntegrationAuthorizationLost`, and a `CredentialRotated` whose `reason` is
`oauth_sign_in` (registered in `contracts/consumers.json`, see
[connector health](../connectors/health.md#integration-authorization)). It then publishes
`IntegrationReconnectRequired` with the connectors that use the integration, and the notifications
service tells the tenant's administrators to reconnect. The integrations service subscribes to no events: no event-pattern rule targets its functions or its queue. Only schedules start a function: the daily reminder and the 5-minute token refresh schedule. The Audit service records every event whose source starts
with `media-lake.`, which includes these.

The event bus groups events of this source by the payload field `integration_id`. The events that carry `integrationId` instead, those published by the two workers, are each their own group.

## Emitted events

| Event | Published when | Published by |
|---|---|---|
| `IntegrationCreated` | An integration is created. | The API function. |
| `IntegrationUpdated` | An integration is updated. | The API function. |
| `IntegrationDeleted` | An integration is soft-deleted. | The API function. |
| `CredentialRotated` | A secret gets a new value, through rotation or an update that carries credentials. | The API function. |
| `CredentialRotated` | The token refresh worker renews an access token. | The token refresh worker. |
| `RotationReminderDue` | A rotation is due within a reminder threshold, or is past due. | The rotation reminder worker. |
| `IntegrationAuthorizationLost` | A provider refuses an integration's refresh token for good (`invalid_grant`), or its new tokens could not be stored (`token_storage_failed`). | The token refresh worker. |
| `SfnTargetRegistryMutated` | A state machine target is registered, ensured or deactivated. | The API function. |

### Payloads

Every event also carries the platform envelope: `event_id`, `timestamp`, `tenant_id`, and
`correlation_id` and `performed_by` when the request context has them.

| Event | Fields |
|---|---|
| `IntegrationCreated` | `integration_id`, `integration_name`, `type`, `auth_method`, `occurred_at` |
| `IntegrationUpdated` | `integration_id`, `integration_name`, `changed_fields`, `occurred_at` |
| `IntegrationDeleted` | `integration_id`, `integration_name`, `occurred_at` |
| `CredentialRotated` (API function) | `integration_id`, `previous_version`, `new_version`, `occurred_at`, `reason` (`oauth_sign_in` after a sign-in, otherwise empty) |
| `CredentialRotated` (token refresh worker) | `tenantId`, `integrationId`, `previousVersion`, `newVersion`, `performedBy`, `occurredAt` |
| `IntegrationAuthorizationLost` | `tenant_id`, `integration_id`, `integration_name`, `provider`, `reason` (`invalid_grant` or `token_storage_failed`), `account_login` when known, `occurred_at`. Schema: `contracts/events/integration-authorization-lost.schema.json`. No secret. |
| `RotationReminderDue` | `tenantId`, `integrationId`, `integrationName`, `daysUntilRotation`, `nextRotationAt`, `performedBy`, `occurredAt` |
| `SfnTargetRegistryMutated` | `action` (`register`, `ensure` or `deactivate`), `tenant_id`, `user_id`, `target_id`, `name`, `account_id`, `timestamp` |

The two workers build their payloads by hand and write the field names in camelCase. The API
function publishes the dataclasses, whose field names are snake_case. A consumer of
`CredentialRotated` therefore sees different field names depending on which function published it.

`changed_fields` lists the names of the fields that an update touched, such as `display_name`,
`tags`, `rotation_config` and `credentials`.

### Defined but not published

`events.py` also defines `CredentialAccessed`. No code publishes it. Credential access is recorded
only as an audit row, not as an event. The service computes no health transitions; the unused
`HealthStatusChanged` class was deleted.

## Delivery

- **Publish after the write.** The API function publishes each event after the change succeeds,
  without an outbox. A failed publish is swallowed, so the change stands and the event is lost.
- **Workers.** The workers publish through the shared dictionary publisher, which adds the
  envelope, counts a rejected entry in a metric and never raises into the worker.
- **Target audit events.** The route that publishes `SfnTargetRegistryMutated` passes a dictionary
  to the shared dataclass publisher, which accepts dataclass instances only. The call raises, the
  route logs `Failed to emit SFN target audit event`, and the request succeeds without an event.
- **No ordering or replay.** Events from different functions are independent. Nothing republishes
  an event that was lost.

## Related

- [Overview](overview.md)
- [Credentials](credentials.md)
- [Rotation](rotation.md)
- [External state machine targets](sfn-targets.md)
- [Architecture](architecture.md)
- [Event-driven architecture](../../concepts/event-driven-architecture.md)
