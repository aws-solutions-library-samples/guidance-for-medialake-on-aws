---
type: Runbook
title: Asset event outbox
description: What the asset outbox alarms mean, how to find an event that is not being published, and how to
  make the sweeper publish it again.
status: stable
generated:
  by: agent/kiro
  at: '2026-11-14T07:00:00+00:00'
verified:
- by: process:code-review
  at: '2026-11-14T07:00:00+00:00'
sources:
- id: outbox-lib
  title: shared_utilities/outbox.py
  resource: ../../layers/shared-utilities/python/shared_utilities/outbox.py
- id: outbox-sweep
  title: outbox_sweep/handler.py
  resource: ../../backend/src/assets/workers/outbox_sweep/handler.py
- id: event-outbox
  title: infra/event_outbox.py
  resource: ../../backend/src/assets/infra/event_outbox.py
- id: asset-service-stack
  title: asset_service_stack.py
  resource: ../../infra/stacks/asset_service_stack.py
---

# Asset event outbox

## What it is

An asset lifecycle command (archive, unarchive, trash, restore, holds, rename, and the
connector and storage reconciliations that trash or restore) writes its event to the
`{prefix}-{env}-asset-outbox` table in the same DynamoDB transaction as the change. After
the commit the writer publishes the event and deletes the row. If that publish fails, the
row stays, and the `AssetOutboxSweepFn` worker, which runs every minute, publishes every
row older than a minute and deletes it once the bus accepts it.

A republished event keeps the `event_id` it was recorded with. EventsV2 answers
`DEDUPLICATED` to a repeat inside its five-minute window, and the pipeline trigger names
executions from `detail.event_id`, so a repeat starts no second execution.

A row is deleted only after its event was accepted. A row that keeps failing stays, its
`attempts` counting up. DynamoDB removes any row after 14 days (`ttl`), so act on the
alarms well before then.

## Alarms

| Alarm | Meaning |
|---|---|
| `{prefix}-{env}-asset-outbox-stuck` | A row failed to publish 10 times or more, or cannot be read. Search, graph sync and pipeline triggers have not seen that change. |
| `{prefix}-{env}-asset-outbox-pending-age` | The oldest unpublished row is over 15 minutes old. |
| `{prefix}-{env}-asset-outbox-sweep-errors` | The sweep could not query a shard or reach the bus. |

All three read the `MediaLake` namespace with `service=asset-outbox-sweep`.

## Investigate

1. Read the sweep's errors in the `AssetOutboxSweepFn` log group, newest first: they name
   the shard (`OUTBOX#00` to `OUTBOX#0f`) and the reason. `EventBridge rejected event entry`
   lines from the shared publisher carry the bus's `error_code` for each refused event.
2. List what is waiting, oldest first, with read-only credentials. The table has 16
   partitions, one per shard:

   ```bash
   for n in 0 1 2 3 4 5 6 7 8 9 a b c d e f; do
     aws dynamodb query --table-name <prefix>-<env>-asset-outbox \
       --key-condition-expression "PK = :pk" \
       --expression-attribute-values "{\":pk\":{\"S\":\"OUTBOX#0$n\"}}" \
       --projection-expression "SK, detail_type, attempts, last_attempt_at" \
       --output text
   done
   ```

3. Common causes:
   * the function lost `events:PutEvents` on the bus, or the bus is gone (every row fails);
   * an event larger than the bus accepts (one row fails, the rest publish);
   * a row whose `detail_json` is not valid JSON (`unreadable row` in the log; counted as
     stuck at once).

## Recover

Fix the cause first. Then the sweeper publishes every waiting row on its next run, oldest
first per aggregate. Nothing else is needed: `attempts` is informational and does not stop
retries.

An unreadable row cannot be published. Copy it out for the record, then delete it by its
`PK` and `SK`. The change it announced is already committed, so rebuild what consumes it:
for search, replay an event for the asset so the asset indexer rewrites its document in the
tenant's `assets_{t}` index.
