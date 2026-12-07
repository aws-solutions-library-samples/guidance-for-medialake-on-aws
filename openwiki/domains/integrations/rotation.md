---
type: Domain Topic
title: Integration rotation and token refresh
description: How credentials rotate, how the rotation schedule and reminders work, and how the token refresh
  worker renews OAuth access tokens.
status: draft
owners:
- media-platform
sources:
- id: integrations-services
  title: backend/src/integrations/domain/services.py
  resource: ../../../backend/src/integrations/domain/services.py
- id: integrations-models
  title: backend/src/integrations/domain/models.py
  resource: ../../../backend/src/integrations/domain/models.py
- id: integrations-secrets-gateway
  title: backend/src/integrations/infra/secrets_gateway.py
  resource: ../../../backend/src/integrations/infra/secrets_gateway.py
- id: integrations-rotate-route
  title: backend/src/integrations/api/routes/rotate_credentials.py
  resource: ../../../backend/src/integrations/api/routes/rotate_credentials.py
- id: integrations-reminder-worker
  title: backend/src/integrations/workers/rotation_reminder/handler.py
  resource: ../../../backend/src/integrations/workers/rotation_reminder/handler.py
- id: integrations-refresh-worker
  title: backend/src/integrations/workers/token_refresh/handler.py
  resource: ../../../backend/src/integrations/workers/token_refresh/handler.py
- id: integrations-construct
  title: infra/constructs/domain/integration_service.py
  resource: ../../../infra/constructs/domain/integration_service.py
---

# Integration rotation and token refresh

## Overview

Rotation replaces the credential values in an integration's secret. The secret keeps its ARN, and
Secrets Manager moves the previous value to the `AWSPREVIOUS` stage, so consumers that hold the ARN
keep working. The service also keeps an optional rotation schedule, publishes reminders when a
rotation is due, and refreshes OAuth access tokens in the background.

## Rules and behaviour

### Rotate

`POST /integrations/{integrationId}/rotate` takes `credentials`, the complete new credential
object. A credential change in `PATCH /integrations/{integrationId}` follows the same path after
the version check passes. The service:

1. Loads the record. A missing or deleted integration returns `404 INTEGRATION_NOT_FOUND`. A
   revoked integration returns `409 INTEGRATION_NOT_ACTIVE`. Both checks run before any write.
2. Validates the new credentials against the stored authentication method, provider and URL rules,
   as described in [credentials](credentials.md#validation).
3. Takes the rotation lock by setting the status to `rotating` with a version condition. A failure
   to take the lock returns `409 ROTATION_IN_PROGRESS`.
4. Writes the new value to the secret as `AWSCURRENT`.
5. Sets the status back to `active`, stores the new `secretVersion` and recomputes the schedule.
6. Publishes `CredentialRotated`, writes a `credential_rotated` audit row and clears the instance's
   cached resolutions for the integration.

The response carries `integrationId`, `secretVersion`, `rotatedAt`, `nextRotationAt` and
`versionStage`.

If step 4 or 5 fails, the service restores the status the integration had before the attempt and
re-raises the error. A status of `rotating` at the start, left by an attempt that stopped while it
held the lock, is restored as `active`. A rotation of a record with the status `pending`, `inactive`, `expired` or `failed` is not refused and leaves the status `active`. A rotation of a record that already has the status
`rotating` is not refused: the version condition of step 3 passes when no other write changed the
record.

A rotation lock failure is reported as `ROTATION_IN_PROGRESS` for any error, including a version
mismatch caused by a concurrent update.

The `rotating` status resolves, because the ARN does not change and `AWSCURRENT` always holds a
whole value. The reveal route refuses it.

### Rotation schedule

An integration may carry a `rotationConfig`:

| Field | Default | Meaning |
|---|---|---|
| `enabled` | `false` | Whether the schedule is active. |
| `intervalDays` | 90 | Days between rotations, from 1 to 365. |
| `reminderDaysBefore` | 14, 7, 3, 1 | Reminder thresholds in days, at most 10 values. |
| `rotationType` | `manual` | Stored and returned. No code reads it. |
| `autoRotate` | `false` | Stored and returned. No code reads it, and the service never rotates a credential by itself. |
| `lastRotatedAt`, `nextRotationAt` | Computed | Owned by the server. A value sent by a client is replaced. |

A rotation of an integration that has no `rotationConfig` stores a disabled schedule with `lastRotatedAt` set.

The request accepts camelCase and snake_case keys. The record stores snake_case keys.

The service computes `nextRotationAt` as `lastRotatedAt` plus `intervalDays`, when the schedule is
enabled. On create, and on an update before any rotation, the base is the creation time of the
integration. A rotation sets `lastRotatedAt` to the rotation time and moves `nextRotationAt` an
interval later. A disabled schedule has no `nextRotationAt`.

### Rotation reminders

The reminder worker runs once a day. It scans the list index `GSI1` across all tenants for records
with the status `active`, keeps those whose schedule is enabled, and evaluates each one against the
current time.

- Days until rotation is the whole number of days between `nextRotationAt` and the time of the run.
- A record whose `nextRotationAt` is missing or unreadable is skipped.
- A rotation that is past due produces one reminder with `daysUntilRotation` of `0`.
- Otherwise the worker finds the thresholds in `reminderDaysBefore` that are at least the days
  remaining, and sends one reminder for the smallest of them.
- A record with no matching threshold is skipped.

A due record produces one `RotationReminderDue` event on every daily run, so a past-due integration
produces a reminder each day until it is rotated. The worker does not remember earlier reminders.

### Token refresh

The token refresh worker consumes the `integration-token-refresh` queue, one message at a time. A
message names `tenant_id` and `integration_id`, in the body or under `detail`. The worker:

1. Reads the record. A missing record, or a record whose status is not `active`, is skipped.
2. Skips the record when its `oauth_state.tokenExpiresAt` is missing, unreadable, or more than five
   minutes in the future.
3. Takes a lock by writing `refresh_lock_until`, 30 seconds ahead, with a condition that no
   unexpired lock exists. A held lock skips the message.
4. Reads the secret and checks that `tokenUrl`, `clientId`, `clientSecret` and `refreshToken` are
   present. A missing field fails the refresh.
5. Validates `tokenUrl` again with the address checks of [credentials](credentials.md#validation).
6. Posts a `refresh_token` grant to the token endpoint with a 10-second timeout, and refuses to
   follow any redirect, because a redirect could carry the client credentials to an address that the
   check did not see.
7. Writes the new `accessToken`, and a new `refreshToken` when the response has one, to the secret
   as `AWSCURRENT`.
8. Updates `secret_version`, `oauth_state.tokenExpiresAt` and `oauth_state.tokenRefreshedAt` on the
   record, and publishes `CredentialRotated` with the actor `system:token-refresh-worker`.
9. Removes the lock.

A refresh writes no audit row and does not clear the resolution cache of any function instance.

The worker sets `tokenExpiresAt` to one hour after the refresh and does not read the lifetime from
the token response.

When the token endpoint answers 400 or 401 with `invalid_grant`, the refresh token has expired. The
worker keeps the existing secret, sets `oauth_state.authorizationStatus` to `expired`, and counts
the message as degraded. Any other failure is logged and counted as failed, and the message is
deleted. Only an error outside the refresh itself, for example an unreadable message, is returned to
the queue as a failed batch item.

## Interfaces

| Interface | Detail |
|---|---|
| `POST /integrations/{integrationId}/rotate` | Rotate credentials. Requires `integrations:rotate`. |
| `PATCH /integrations/{integrationId}` | Rotates when the body carries `credentials`. Requires `integrations:update`. |
| `integration-token-refresh` queue | Input of the token refresh worker. The queue has a dead-letter queue with a depth alarm and a 6-minute visibility timeout. |
| Daily schedule | Starts the reminder worker. |
| `CredentialRotated`, `RotationReminderDue` | Published events. See [events](events.md). |

The API function holds permission to send to the token refresh queue and receives its address as
`TOKEN_REFRESH_QUEUE_URL`. No route or worker in this package sends a message to the queue, so the
worker runs only when another producer sends one. No code in this package writes `oauth_state`
or `oauth_config` either, so a record has `oauth_state` only if a producer outside the service
writes it.

## Errors

| Code | Status | Condition |
|---|---|---|
| `INTEGRATION_NOT_FOUND` | 404 | The integration is missing or deleted. |
| `INTEGRATION_NOT_ACTIVE` | 409 | The integration is revoked and cannot be re-keyed. |
| `ROTATION_IN_PROGRESS` | 409 | The rotation lock could not be taken. |
| `VALIDATION_ERROR` | 400 | The credentials fail the schema, provider or URL checks. |

Other failures propagate as `500`, for example a version conflict on the final record update or a secret that is missing during rotation.

## Limits

| Limit | Value |
|---|---|
| Rotation interval | 1 to 365 days, 90 by default |
| Reminder thresholds | At most 10 |
| Reminder schedule | Once a day |
| Token refresh window | Five minutes before expiry |
| Token refresh lock | 30 seconds |
| Token endpoint timeout | 10 seconds |
| Token refresh batch size | 1 message |
| Token refresh worker | 1,024 MB, 5 minutes |

## Related

- [Overview](overview.md)
- [Credentials](credentials.md)
- [Events](events.md)
