---
type: Runbook
title: 'Runbook: entity Activity relay pending, sweeper and redrive'
description: What the Activity relay alarms mean, how to read the pending age and stream lag, how to run the sweeper by hand, and how to redrive a dead-lettered stream batch or EventBridge rule target.
status: draft
generated:
  by: agent/kiro
  at: '2026-11-17T22:40:00+00:00'
sources:
- id: entity-service-stack
  title: Entity service stack (relay, sweeper, rule DLQs, alarms)
  resource: ../../infra/stacks/entity_service_stack.py
- id: rule-target-dlq
  title: Rule target DLQ factory
  resource: ../../infra/constructs/core/rule_target_dlq.py
- id: relay-handler
  title: Activity relay stream handler
  resource: ../../backend/src/entities/workers/activity_relay/handler.py
- id: relay-sweeper
  title: Activity relay sweeper
  resource: ../../backend/src/entities/workers/activity_relay/sweeper.py
- id: relay-logic
  title: Activity relay delivery logic
  resource: ../../backend/src/entities/workers/activity_relay/logic.py
- id: managed-queue
  title: ManagedDeadLetterQueue (age alarm, escalation)
  resource: ../../infra/constructs/core/managed_queue.py
---

# Runbook: entity Activity relay pending, sweeper and redrive

Every committed entity change writes an Activity row in the same transaction. The row carries
sparse delivery keys, one per sink: `event` (publish the domain event, primary rows only) and
`index` (write the Activity document to OpenSearch). Delivery clears a key. A row that still has
a key is **pending** for that sink.

```text
entities-data table ──► DynamoDB stream (INSERT, SK begins ACT#) ──► ActivityRelayFn
        │                                                              │  batch failures
        │                                                              ▼
        │                                              entities-activity-relay-dlq
        │                                              (shard + sequence range, no payload)
        └── GSI_RELAY_EVENT / GSI_RELAY_INDEX ──► ActivityRelaySweeperFn (every 5 minutes)
```

The stream is the fast path. The sweeper is the durable path: it finds pending rows through the
two sparse indexes and delivers them, so nothing depends on the stream's 24-hour retention.

## Alarms

Names are `{prefix}-{env}-…`. Thresholds come from `entities.alarms` in deploy-config.

| Alarm | Fires when | First look |
|---|---|---|
| `entities-activity-pending-event` / `-index` | The oldest pending row for that sink is older than `relay_pending_age_minutes` (default 15) for three 5-minute periods. | The sink is down or the relay and sweeper are both failing. See "Pending age". |
| `entities-activity-relay-iterator-age` | The relay is more than `relay_iterator_age_minutes` (default 5) behind the stream for three periods. | Relay errors or throttling. The sweeper still delivers, so this is early warning. |
| `entities-activity-relay-failed` | `ActivityRelayFailed` is above zero in three consecutive periods. | Rows the relay could not deliver. The metric does not split event failures from index failures; the log line for the batch does. |
| `…-entities-activity-relay-dlq` age and escalated alarms | A stream batch exhausted its retries. | See "Stream batch in the DLQ". |
| `…-entities-*-rule-dlq` age and escalated alarms | An EventBridge rule could not deliver to its target. | See "Rule target in a DLQ". |

Metrics are in `MediaLake/EntityActivity`, dimension `service=entities-activity-relay`:
`ActivityRelayed`, `ActivityRelayFailed`, `ActivityPendingOldestAge_event`,
`ActivityPendingOldestAge_index`, `ActivitySwept_event`, `ActivitySwept_index`. The age metrics are
published by each sweeper run, so a missing datapoint means the sweeper did not run.

## Pending age

1. Check whether the sweeper is running: the `ActivityPendingOldestAge_*` metrics should have a
   datapoint every five minutes, and the `entities-relay-sweep-rule-dlq` queue should be empty.
2. Read the sweeper's log group (`/aws/lambda/{prefix}-{env}-activityrelaysweeperfn`). Each run
   logs `Activity relay sweep` with `pending`, `delivered` and `failed` per sink.
3. If `failed` is non-zero for one sink, that sink is the problem. For `index`, check that the
   OpenSearch domain is healthy and that the role can write the `entity-activity-*` indices. For
   `event`, check the event bus and the role's `events:PutEvents`.
4. A large backlog drains 500 rows per sink per run (`ACTIVITY_RELAY_SWEEP_BATCH`). A backlog that
   is shrinking is not an incident; wait or invoke the sweeper more often (below).
5. Rows younger than the grace period (`ACTIVITY_RELAY_GRACE_SECONDS`, 120) belong to the stream
   and are skipped by the sweeper.

## Running the sweeper by hand

The sweeper is idempotent. Run it as often as needed once the sink is healthy:

```bash
aws lambda invoke --function-name {prefix}-{env}-activityrelaysweeperfn \
  --payload '{}' --cli-binary-format raw-in-base64-out /tmp/sweep.json && cat /tmp/sweep.json
```

The result is `{"event": {"pending": N, "delivered": N, "failed": N}, "index": {…}}`. Repeat until
`pending` is 0 for both sinks. The pending-age metric returns to 0 on the next run after the oldest
row is delivered.

## Stream batch in the DLQ

`entities-activity-relay-dlq` holds one message per batch that exhausted its retries (five attempts,
bisecting, or six hours). The message names the shard and sequence range. It holds no entity data.

The rows themselves are still in the table, still pending, so nothing is lost:

1. Fix the cause (usually a sink outage, from the relay's log group).
2. Run the sweeper by hand until both sinks report `pending: 0`.
3. Discard the DLQ message from Platform > Observability. There is nothing to replay.

If the batch is more than 24 hours old the stream records are gone; the sweeper is the only path and
step 2 is the whole recovery.

## Rule target in a DLQ

Every EventBridge rule target in the entities and assets stacks has a KMS-encrypted DLQ named
`{prefix}-{env}-entities-<target>-rule-dlq` (or `assets-…-entity-link-rule-dlq`), a retry policy of
four attempts over at most two hours, and the same age and escalation alarms as the other platform
queues. The DLQ message body is the original event; the message attributes carry `ERROR_CODE`,
`ERROR_MESSAGE`, `RULE_ARN` and `TARGET_ARN`.

The escalator copies each message into the failed-message inbox (Platform > Observability). These
queues have no source queue, so the inbox offers inspect and discard, not replay. To redrive:

1. Read `ERROR_CODE`. `ResourceNotFoundException` or an access error means the target was
   misconfigured or throttled; fix that first.
2. Put the event body back on the bus. Entity consumers re-read the authoritative row, and a
   tombstone or absent `CORE` always wins over a late event, so a replay cannot resurrect a
   purged entity.

   ```bash
   aws events put-events --entries '[{"Source":"media-lake.entities","DetailType":"<detail-type>",
     "EventBusName":"{prefix}-{env}-events","Detail":"<the original body, as a JSON string>"}]'
   ```

   For a schedule rule target (names containing `sweep`, `schedule` or `count-drift`), skip this
   step: the next scheduled run does the work.
3. Discard the inbox item once the consumer's own metrics show the event was handled.

`entities-activity-purge-dlq` is the exception: it holds `EntityPurged` events whose Activity
documents were not deleted. Replay those, because nothing else removes the documents.
