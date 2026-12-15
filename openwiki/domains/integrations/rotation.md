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

A scheduler function runs every 5 minutes. It queries the sparse index `GSI4` (`GSI4PK` is
`OAUTH_REFRESH`, `GSI4SK` is the token's expiry in UTC), which holds only integrations that are
signed in and have a refresh token, and sends one message per integration whose token expires within
10 minutes to the `integration-token-refresh` queue. It never scans the table. A message is only a
pointer, so a duplicate does nothing. Only this service refreshes a token; a consumer reads the
secret.

The token refresh worker consumes the queue, one message at a time. A message names `tenant_id` and
`integration_id`, in the body or under `detail`. The worker:

1. Reads the record. A missing record, or a record whose status is not `active`, is skipped.
2. Skips the record when its `oauth_state.tokenExpiresAt` is missing, unreadable, or more than ten
   minutes in the future.
3. Takes a lock by writing `refresh_lock_until`, 30 seconds ahead, with a condition that no
   unexpired lock exists. A held lock skips the message.
4. Reads the secret and checks that `tokenUrl`, `clientId`, `clientSecret` and `refreshToken` are
   present. A missing field fails the refresh.
5. Validates `tokenUrl` again with the address checks of [credentials](credentials.md#validation).
6. Posts a `refresh_token` grant to the token endpoint with a 10-second timeout, and refuses to
   follow any redirect, because a redirect could carry the client credentials to an address that the
   check did not see.
7. Writes the new `accessToken`, the real expiry as `tokenExpiresAt` (from `expires_in`), and the
   new `refreshToken` when the response has one, to the secret as `AWSCURRENT`. Box's refresh token
   works once, so the rotated one is always stored. A response without a usable `expires_in` is
   stored with a one-hour expiry and a warning, because the provider has already spent the old
   refresh token.
8. Updates `secret_version`, `oauth_state.tokenExpiresAt`, `oauth_state.tokenRefreshedAt`,
   `oauth_state.authorizationStatus` (`authorized`) and the `GSI4SK` expiry on the record, and
   publishes `CredentialRotated` with the actor `system:token-refresh-worker`.
9. Removes the lock.

A refresh writes no audit row and does not clear the resolution cache of any function instance.

When the token endpoint answers 400 or 401 with `invalid_grant`, the provider has refused the
refresh token for good. The worker sets `oauth_state.authorizationStatus` to `lost` and
`oauth_state.lostAt` (and `lostReason`), removes the integration from the refresh schedule,
publishes `IntegrationAuthorizationLost`, and counts the message as degraded. The integration shows
"reconnect" until a [sign-in](oauth-sign-in.md) succeeds. Any other failure is logged and counted as
failed, the message is deleted, and the next scheduler run queues the integration again. Only an
error outside the refresh itself, for example an unreadable message, is returned to the queue as a
failed batch item.

### Order with a sign-in, and storing the new tokens

The worker and a [sign-in](oauth-sign-in.md) both write the secret, and Box refresh tokens work
once, so both take one lock per integration (`infra/refresh_lock.py`: a conditional write of
`refresh_lock_until` and `refresh_lock_owner` on the record, 30-second expiry, released only by its
owner). After the worker wins the lock it reads the record again and refreshes only if the token is
still due; a sign-in that finished first leaves a fresh token, so the message is skipped as `not_due`.
A held lock skips the message as `lock_held`, and the next scheduler run queues it again.

Once the provider has answered, the old refresh token is spent, so storing the new secret version
comes before any record write. The write is tried three times (0.5 and 1 second apart). If all
fail, the worker marks the authorization lost with `lostReason` `token_storage_failed`, leaves the
schedule and publishes `IntegrationAuthorizationLost` with that reason; the user signs in again.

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
| Token refresh window | Ten minutes before expiry |
| Token refresh schedule | Every 5 minutes |
| Token refresh lock | 30 seconds |
| Token endpoint timeout | 10 seconds |
| Token refresh batch size | 1 message |
| Token refresh worker | 1,024 MB, 5 minutes |

## Related

- [Overview](overview.md)
- [Credentials](credentials.md)
- [OAuth sign-in](oauth-sign-in.md)
- [Events](events.md)
