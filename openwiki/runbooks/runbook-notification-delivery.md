---
type: Runbook
title: 'Runbook: notification delivery failures (buffered consumers)'
description: What each queue and dead-letter queue in the notifications stack means, how to read a failed message, how to tell a transport failure from a processing failure, how to redrive safely, and the drill that proves the delivery path on a non-production environment.
status: draft
generated:
  by: agent/kiro
  at: '2026-11-07T17:00:00+00:00'
sources:
- id: buffered-subscription
  title: BufferedSubscription construct
  resource: ../../infra/constructs/data/buffered_subscription.py
- id: notifications-stack
  title: Notifications stack
  resource: ../../infra/stacks/notifications_stack.py
- id: delivery
  title: In-process delivery path
  resource: ../../backend/src/notifications/delivery.py
- id: bridge-common
  title: Bridge batch loop and failure contract
  resource: ../../backend/src/notifications/bridge_common.py
- id: escalation
  title: Failed-message extraction (transport vs processing)
  resource: ../../backend/src/platform_ops/domain/escalation.py
- id: managed-queue
  title: ManagedQueue (alarms, escalation)
  resource: ../../infra/constructs/core/managed_queue.py
relationships:
- type: implements
  target: durable-event-handoff
  note: The operational half of the Durable Event Handoff design.
---

# Runbook: notification delivery failures

How the notifications stack's buffered consumers fail, and how to recover each failure safely.

## The shape

Every notification consumer is a `BufferedSubscription`:

```text
EventBridge rule ──► main queue  ──► bridge Lambda (SQS event source, partial batch)
      │                 │
      │ (could not      │ (max_receive_count exhausted)
      │  send)          ▼
      └──────────► dead-letter queue ──► escalator ──► failed-message inbox
                                                    (Platform > Observability)
```

One queue pair per consumer, named `{prefix}-{env}-notification-<bridge>` and
`…-dlq`: `pipeline-bridge`, `agent-execution-bridge`, `downloads-bridge`,
`reviews-bridge`, `entity-views-bridge`, `comment-mention-bridge`. There is no
router and no `NotificationRequested` hop: each bridge persists and pushes in
process through `delivery.deliver()`.

The rule target's dead-letter config is the **same** DLQ the main queue
redrives into. So one DLQ holds two kinds of record, and telling them apart is
the first thing to do.

## What fires

| Alarm | Metric | Means |
|---|---|---|
| `…-dlq-escalated` | `MediaLake/DlqEventEscalatedByQueue` (Domain, Queue), Sum>0 per minute | The escalator stored a failure from this queue in the last minute. **This is the one to act on.** |
| `…-dlq-depth` (the backstop) | `ApproximateAgeOfOldestMessage` > escalator visibility timeout + 60 s (360 s), 5-minute samples | A message has been STUCK in the DLQ longer than one receive cycle: the escalator is not draining it. If this fires and `-escalated` did not, the escalator is down (throttled, erroring, concurrency 0). It watches **age**, not visible depth: with the escalator throttled, Lambda's poller still receives the message, so it sits in flight (`NotVisible`) and the visible count reads 0 the whole time — step 7 of the drill found that. |
| `…-backlog-age` (per bridge, on the **main** queue) | `ApproximateAgeOfOldestMessage` > 300 s for 3 consecutive minutes | The consumer is stalled or a dependency is down. **Records are held, not lost**: nothing is in the DLQ, so there is nothing to replay. Check the bridge's `Errors`/`Throttles` and whatever it writes to (the notifications table). It drains by itself once the dependency returns — step 6 of the drill held 20 events for 3+ minutes and then delivered all 20 exactly once. |
| `<prefix>-<env>-event-publish-failed` (one, platform-wide) | `MediaLake/Events PublishFailed` Sum > 0 per minute | A producer's `PutEvents` entry was rejected or the call failed. The event **never existed downstream**: no queue, DLQ or inbox record will show it. Find the producer from the metric's `(Source, DetailType)` series, then its ERROR log line (`publish_detail` logs every unaccepted entry). |
| EventBridge `FailedInvocations` / `InvocationsFailedToBeSentToDlq` on the rule | — | EventBridge could not deliver to the queue AND could not dead-letter it. True loss; check the rule's target role and the DLQ's policy. |
| Lambda `Errors` / `Throttles` on the bridge | — | Processing failures in flight; records are being retried from the main queue. |

A `-escalated` alarm with no `-dlq-depth` alarm is **normal**: the escalator
drained the message in seconds. The reverse — `-dlq-depth` without `-escalated`
— is the escalator-down signature and is the only reason the backstop exists.

## Read the failed message

Platform > Observability > Failed messages, filter by queue. Each item carries:

- **`failure_path`** — `transport` or `processing`. Decided by the presence of
  EventBridge's `RULE_ARN` attribute on the record; nothing else sets it.
- **`error_code`** — a producer's own `error_code` if it stamped one, else
  EventBridge's `ERROR_CODE` (transport only), else `UNKNOWN`. An SQS redrive
  attaches no cause, so a processing failure is usually `UNKNOWN`: read the
  bridge's logs for the `sqs_message_id` instead.
- **`rule_arn` / `target_arn`** — transport only.
- **`original_message`** — the EventBridge envelope, byte for byte. Contains
  notification content; access is scope-gated.

### `failure_path = transport`

EventBridge could not hand the event to the main queue. **The event never
reached a consumer**, so replaying it is always safe and never duplicates.

| `error_code` | Fix |
|---|---|
| `NO_PERMISSIONS`, `FAILED_TO_ASSUME_ROLE` | The rule's target role lost `sqs:SendMessage` on the queue, or the queue policy no longer allows the rule ARN. Both are synthesized by `BufferedSubscription`; diff the deployed template. |
| `NO_RESOURCE` | The queue was deleted or renamed. Redeploy. |
| `THROTTLING`, `CONNECTION_FAILURE`, `SDK_CLIENT_ERROR`, `RESOURCE_LIMIT_EXCEEDED` | Transient; EventBridge already retried 185 times over 24 h before this. If it persists, SQS itself is unhealthy in the region. |
| `INVALID_JSON`, `INVALID_PARAMETER` | A producer published a malformed envelope. Find the producer from `source`; fix it; discard the record. |

Then **Replay** from the inbox. It sends the original envelope back to the main
queue; the bridge processes it normally.

### `failure_path = processing`

The bridge received the record `max_receive_count` (5) times and could not
apply it. Decide which of two things it is:

1. **Transient, now resolved** (DynamoDB throttled, a dependency was down).
   Check the bridge's CloudWatch logs for the `sqs_message_id` (the escalator
   stores it in `message_attributes`); the last error tells you. **Replay.** The
   idempotent write (`CLAIM#` on `uuid5(tenant, source_event_id, recipient,
   type)`) means a recipient who was already notified on an earlier attempt is
   NOT notified again — only the ones that failed.
2. **Poison** (the record can never succeed). The bridge should have *refused*
   it (no envelope id, unparseable) rather than retried it; if it reached the
   DLQ it is a bug. File it, **Discard** the record.

Never replay a processing failure more than once without a code or data change
in between; it will land back in the DLQ with the same cause.

### `payload_truncated = true`

The envelope exceeded the store's 128 KB budget. The inbox refuses to replay a
partial payload. Recover from the source system (the producing domain's own
record of the event) and re-emit.

## Backlog without failures

Main-queue `ApproximateAgeOfOldestMessage` rising, no DLQ activity: the
consumer is slower than arrivals. This is the design working — SQS is
absorbing the burst. Check the bridge's `ConcurrentExecutions` (bounded by
`max_concurrency` where set) and the dependency it is waiting on (DynamoDB
throttles, the directory for team mentions). Do nothing to the queue.

## Deploy-time notes

- A `BufferedSubscription` is one CloudFormation unit; renaming a bridge
  replaces its queues. In this greenfield environment that is fine: in-flight
  messages on a replaced queue are lost, and there is no production traffic.
  Do not do this once there is.
- `max_receive_count=5`, visibility 360 s (6× the 60 s function timeout), main
  queue retention 4 days, DLQ retention 14 days, idempotency claim TTL 30 days.
  The claim outlives every path that can re-deliver an event.

## The drill

Run against a deployed non-production environment and record the result. Each step names the signal that proves it. The read-back
side (publish, rows, queue, inbox, alarms, metrics) is scripted in
`scripts/drills/notification_delivery_drill.py`; the injections are not, on
purpose.

| # | Inject | Expect |
|---|---|---|
| 1 | Publish the same source event twice (same `id`) to a bridge's input | One notification row; `NotificationsDeduplicated` = 1; one realtime toast, not two |
| 2 | Publish one event whose fan-out has 3 recipients; make the 2nd recipient's DynamoDB write fail once (e.g. a conditional on a planted claim) | `batchItemFailures` carries only that record; on redelivery the other two are not re-notified (claims exist) |
| 3 | Remove `sqs:SendMessage` from the rule's target role; publish | Record in the DLQ with `failure_path=transport`, `error_code=NO_PERMISSIONS`, `rule_arn` set; `-escalated` alarm fires within 2 min; EventBridge `InvocationsSentToDLQ` = 1. Restore the role; **Replay**; notification appears once |
| 4 | Publish an envelope with no `id` | Bridge `BridgeRecordsRefused` = 1; **nothing** in the DLQ; nothing persisted |
| 5 | Publish a valid envelope whose detail breaks the bridge's own parsing (e.g. a non-dict `mentions`) | After 5 receives: DLQ record with `failure_path=processing`; `-escalated` fires; inbox shows it; **Discard** resolves it |
| 6 | Throttle the notifications table (set a 1 WCU provisioned limit temporarily) and publish 50 events | Main-queue age rises; bridge `Throttles` > 0; **zero** DLQ records; when the limit is lifted, all 50 notifications exist exactly once |
| 7 | Stop the escalator (reserved concurrency 0); dead-letter one record; wait > 6 min | `-dlq-depth` fires on **age of oldest message** while `-escalated` does not (visible depth stays 0 — the message is in flight to the throttled poller); restore; the record is escalated within a minute and both alarms clear |

Steps 3, 6 and 7 change IAM, table capacity and function concurrency in the
account: run them only in a development environment, one at a time, and restore before the next.

### Drill notes

Practical notes for running the drill (exercised against the `entity-views` bridge):

- **Step 2 is easier as "poison record mid-batch"** than as a planted claim: a
  malformed record between two good ones proves the same thing (siblings persist
  once, the bad one is refused in place) without touching the table.
- **Step 3's injection** was removing the `events.amazonaws.com` Allow from the
  main queue's own policy, not editing the rule's role: the bus has no role for
  an SQS target, so the queue policy is the permission.
- **Step 5 needs a record the bridge *accepts* but cannot store**: with strict
  ids a non-string recipient is refused in place (step 2 territory). A float in
  `metadata` works — DynamoDB rejects it on every attempt. At 360 s visibility
  five receives take ~30 min; dropping the main queue's visibility to 30 s for
  the step gives ~7 min (Lambda's poller backs off between failed receives, so
  it is not 5 × 30 s). Restore the visibility timeout afterwards.
- **Step 6 was run as an IAM Deny** on `dynamodb:TransactWriteItems` for the
  bridges role rather than provisioned capacity: the table is on-demand, and a
  Deny is instantaneous both ways. Expect the backlog to drain a few minutes
  after the Deny is removed, not instantly — the poller is in backoff.
- **Step 7 takes about nine minutes to fire** (age must pass 360 s, then one
  5-minute evaluation period). Watch `ApproximateNumberOfMessagesNotVisible`,
  not `…Visible`, to see that the message is there. After restoring the
  escalator the record is not picked up until its current visibility timeout
  expires (up to 5 min), and `-escalated` then fires once; discard the synthetic
  record and both alarms clear within one period.
- **The `-backlog-age` and `event-publish-failed` alarms are proved the same way.** Step 6
  re-run with 10 events: `-backlog-age` went to ALARM at t+551 s (age crossed
  300 s at ~t+350 s, then three 1-minute periods), DLQ stayed empty, 10/10
  delivered once after the Deny was removed, alarm back to OK three minutes
  after the queue drained. `event-publish-failed`: the publisher's own EMF
  document (`_emit_publish_failed`) written to a bridge log stream reached
  ALARM in 95 s — EMF becomes a metric only through a Lambda log group, so a
  shell cannot trigger it with `PutMetricData` and still prove the dimension
  set.
- **Replaying from a shell** (no console): `services.dlq_inbox.replay_item`
  with a `DlqEventsRepository` built on an explicit `boto3.resource` — the
  repository's own per-thread session needs `AWS_DEFAULT_REGION` set or it
  reports `ResourceNotFoundException` against the wrong region.
