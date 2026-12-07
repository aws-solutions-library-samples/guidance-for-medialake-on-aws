---
type: Domain Topic
title: Platform Ops DLQ inbox
description: How operators list, group, replay and discard failed messages, the states a failed message moves through, and the rules that refuse an action.
status: draft
owners:
- media-platform
sources:
- id: dlq-routes
  title: backend/src/platform_ops/api/routes/dlq.py
  resource: ../../../backend/src/platform_ops/api/routes/dlq.py
- id: dlq-inbox-service
  title: backend/src/platform_ops/api/services/dlq_inbox.py
  resource: ../../../backend/src/platform_ops/api/services/dlq_inbox.py
- id: inbox-domain
  title: backend/src/platform_ops/domain/inbox.py
  resource: ../../../backend/src/platform_ops/domain/inbox.py
- id: dlq-events-repository
  title: backend/src/platform_ops/infra/dlq_events_repository.py
  resource: ../../../backend/src/platform_ops/infra/dlq_events_repository.py
- id: dlq-events
  title: layers/shared-utilities/python/shared_utilities/dlq_events.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/dlq_events.py
- id: platform-ops-models
  title: backend/src/platform_ops/api/models.py
  resource: ../../../backend/src/platform_ops/api/models.py
- id: platform-ops-auth
  title: backend/src/platform_ops/api/auth.py
  resource: ../../../backend/src/platform_ops/api/auth.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
---

# Platform Ops DLQ inbox

## Overview

The inbox is the operators' view of the failed-message store that the
[escalator](dlq-escalation.md) fills. Operators group failures by signature, read one failure
with its payload, send a stored message back to the queue it came from, or close it with a
reason.

The inbox spans tenants. It lists every tenant's failures and the unattributed `PLATFORM`
partition. An optional `tenantId` narrows a view. Replay needs no per-domain code, because each
item records the replay target of its source queue.

## Rules and behaviour

### Views

| Route | View |
|---|---|
| `GET /platform/observability/dlq/groups` | One row per failure group: domain and error code. This is the default view. |
| `GET /platform/observability/dlq/events` | Items, cursor-paginated. |
| `GET /platform/observability/dlq/events/{eventId}` | One item with its payload. |

All views take `status` (default `pending`; `any` selects every state), `tenantId` and `domain`.
The filters `errorCode`, `retryability`, `severity`, `failureClass` and `queueName` match a field
exactly. The filter `search` matches a case-insensitive substring of the error code or the queue
name. The filter `sinceIso` keeps items last seen at or after the given time. A filter key the
service does not know is ignored. All filters combine with AND.

**Groups.** The group view loads up to 500 items of the requested scope, applies the filters,
and collapses them on domain and error code. Each group reports its count, how many members can
be replayed, its worst severity, and its first and last arrival. Groups sort by worst severity
first, then by most recent arrival. An unrecognized severity ranks below the known ones. The
response also carries the number of matching items and `capped`, which is true when the scope
held 500 or more items.

**Events.** With `groupId`, the list reads that group through `GSI3`. With `domain`, it reads
`GSI2`. Otherwise it reads `GSI1` for the status. With `status=any` and no domain, it walks the
four states in the order `pending`, `replaying`, `resolved`, `discarded`, and carries its position
in a composite cursor. The page size is `pageSize`, default 50 and at most 100. An unreadable
cursor restarts the list from the beginning. DynamoDB applies the page limit before it applies the
status and tenant filters of an index, and the service applies the other filters to the page it
read, so a page can hold fewer items than `pageSize` while `hasMore` stays true.

**Event ids.** An event id is the URL-safe base64 of `{PK}|{SK}`, so an item opens from its id
alone. `event_key_from_id` accepts only a `TENANT#{id}` or `PLATFORM` partition with a
`DLQEVENT#` sort key. A group id is the URL-safe base64 of `GROUP#{domain}#{errorCode}`. A
malformed id answers `400`. A well-formed id with no item answers `404`.

**Item fields.** A list item carries `eventId`, `tenantId`, `domain`, `queueName`, `dlqKind`,
`failurePath`, `ruleArn`, `errorCode`, `retryability`, `failureClass`, `severity`, `status`,
`attemptCount`, `firstSeenAt`, `lastSeenAt`, `payloadTruncated`, `taxonomyVersion`,
`replayRefusal` and `discardRefusal`. The two refusal fields hold the reason an action is not
available, or null. The detail view adds `originalMessage`, `messageAttributes`, `retryHistory`,
`discardReason`, `resolvedAt` and `resolvedBy`. List views never carry the payload, and no view
returns the replay target URL. The values of `originalMessage` and `messageAttributes` are
returned without case conversion.

### Replay

`replay_item` takes these steps.

1. **Check eligibility.** `explain_replay_refusal` returns a reason or none. A refused item
   returns the outcome `skipped` with that reason.
2. **Claim.** It moves the item to `replaying`. If another action holds the item, the outcome
   is `skipped`.
3. **Send.** It sends the stored `original_message`, or the replacement body, to the replay
   target through `shared_utilities.sqs_send.send_message`. The send stamps the tenant, with
   `PLATFORM` when the item has none, and adds the attributes `replay_id` and `replay_source`.
   `replay_source` is `replay`, or `modify-replay` for an edited body. A target that ends in
   `.fifo` also gets `MessageGroupId`, which is the stored group or `replay:{replayId}`, and
   `MessageDeduplicationId`, which is the replay id.
4. **On a send error,** it moves the item back to `pending` and returns the outcome `failed`
   with the error type.
5. **On success,** it moves the item to `resolved`, publishes `DlqEventReplayed` and returns
   `replayed` with the replay id.

The stored original is never overwritten. `POST .../replay-modified` takes a `body`. A string is
sent as is, and any other value is encoded as JSON.

The claim, the send and the final write are separate operations:

- The result of the move to `resolved` is not checked.
- If a concurrent discard wins between the send and that write, the item stays `discarded`, and
  `DlqEventReplayed` is still published.
- If the write raises after a successful send, the exception propagates. The message is
  delivered and the item stays `replaying`. Replay refuses `replaying` items, so discard is the
  only action that can close it.

### Replay refusal

| Reason | Condition |
|---|---|
| Already decided | The status is `resolved` or `discarded`. |
| In flight | The status is `replaying`. |
| Delivery-failure record | `dlq_kind` is `delivery-failure`: the record names the event but does not contain it. Replay the event bus instead, or discard the record. |
| Lambda failure | `dlq_kind` is `lambda-failure`: a Lambda asynchronous invocation has no source queue. |
| Truncated payload | `payload_truncated` is set. |
| No replay target | The item has no replay target URL. |
| No payload | The item has no stored payload. |

### Discard

`discard_item` needs a non-terminal status. It makes one move to `discarded`, records the reason
as `discard_reason` and the caller as `resolved_by`, and publishes `DlqEventDiscarded`. The
request body `reason` has 3 to 500 characters. A terminal item returns `skipped`. Discard needs
no replay target and no intact payload.

### Group actions

`POST .../groups/{groupId}/replay` and `POST .../groups/{groupId}/discard` act on a group.

- They read the group's members through `GSI3`, up to 500, and keep the members that are
  `pending` or `replaying` and in the requested tenant scope.
- They apply the single-item action to each member in turn.
- They answer `200` with the group id, a summary of `total`, `replayed`, `discarded`, `skipped`
  and `failed`, a result per member, and `capped`, which is true when 500 members were handled.
- `dryRun` returns `matched`, `eligible`, `ineligible` and `capped`, and acts on nothing. Replay
  reads it from the query string only. Discard reads it from the body field `dryRun` or from the
  query string, and still requires `reason`.

The verb is in the path because the edge authorizer cannot read a body. That lets
`platform.observability:replay` and `platform.observability:discard` be granted separately.

## States and transitions

The store allows these moves, and a conditional write enforces them.

```mermaid
stateDiagram-v2
    [*] --> pending: escalated
    pending --> replaying: replay claim
    replaying --> resolved: send succeeded
    replaying --> pending: send failed
    pending --> discarded: discard
    replaying --> discarded: discard
    pending --> resolved
    resolved --> [*]
    discarded --> [*]
```

The diagram shows the four states of a failed message. `resolved` and `discarded` are final. The
move from `pending` to `resolved` is legal in the store, and no inbox route makes it.

`DlqEventsRepository.transition` is one conditional `update_item`. The item must exist, and its
stored status must be one from which the target is legal. The same write sets `GSI1PK` to
`STATUS#{target}`, so the status index follows the item. It also sets `resolved_at` and
`resolved_by` on every move, including a move to `replaying` or back to `pending`. A lost race, an
illegal move or a missing item returns nothing, and the caller reports the item as skipped.

## Interfaces

| Route | Permission | Success |
|---|---|---|
| `GET /platform/observability/dlq/groups` | `platform.observability:read` | `200` |
| `GET /platform/observability/dlq/events` | `platform.observability:read` | `200` |
| `GET /platform/observability/dlq/events/{eventId}` | `platform.observability:read` | `200` |
| `POST /platform/observability/dlq/events/{eventId}/replay` | `platform.observability:replay` | `200` |
| `POST /platform/observability/dlq/events/{eventId}/replay-modified` | `platform.observability:replay` | `200` |
| `POST /platform/observability/dlq/events/{eventId}/discard` | `platform.observability:discard` | `200` |
| `POST /platform/observability/dlq/groups/{groupId}/replay` | `platform.observability:replay` | `200` |
| `POST /platform/observability/dlq/groups/{groupId}/discard` | `platform.observability:discard` | `200` |

Every handler then calls `require_observability_access`. See [API](api.md) and
[events](events.md).

## Errors

| Status | Cause |
|---|---|
| `400` | A malformed event id or group id, a `pageSize` that is not an integer, a body that fails validation, or a single replay whose send failed. |
| `404` | No failed message has the id. |
| `409` | A single action returned `skipped`: the item is refused or another action holds it. |
| `403` | The caller holds no `platform.observability` scope. |

A group action answers `200` for every mix of outcomes.

## Limits

| Limit | Value |
|---|---|
| Items loaded for a group view or a group action | 500. |
| Items per scan page | 200 at most. |
| Event page size | Default 50, at most 100. |
| Discard reason | 3 to 500 characters. |

## Related

- [DLQ escalation](dlq-escalation.md)
- [Overview](overview.md)
- [Events](events.md)
