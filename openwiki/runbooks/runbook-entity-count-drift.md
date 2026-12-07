---
type: Runbook
title: 'Runbook: entity count drift'
description: What the daily entity count-drift check compares, what the alarm means, how to confirm and recover from drift between the relationship and asset-link indexes and the REL# rows.
status: draft
generated:
  by: agent/kiro
  at: '2026-11-17T22:40:00+00:00'
sources:
- id: count-drift-handler
  title: Count-drift worker
  resource: ../../backend/src/entities/workers/count_drift/handler.py
- id: search-gateway
  title: Link totals from the indexes
  resource: ../../backend/src/entities/infra/search_gateway.py
- id: entity-service-stack
  title: Entity service stack (schedule and alarms)
  resource: ../../infra/stacks/entity_service_stack.py
---

# Runbook: entity count drift

Entities store no link counters. The relationship and asset counts the API shows come from two
OpenSearch indexes (`entities-relationships-*`, `entities-asset-links-*`), which are projections of
the `REL#` rows in the entities table. If a projection falls behind or loses a document, the count is
wrong and nothing else notices.

`EntityCountDriftFn` runs daily. For each active tenant it takes a random sample of entities through
`GSI_ENTITY_ENUM` (`entities.alarms.count_drift_sample_per_tenant`, default 50), counts each one's
links from a strongly consistent query of its `REL#` rows, and compares with what the indexes report.
Anything that disagrees is looked at again after 30 seconds, so a link written moments ago is not
counted. Entities that still disagree are **drift**.

Counting follows the API: a link to another entity counts once at each end, a self-link counts twice,
and a link to an asset counts as an asset link only.

## Alarms

| Alarm | Fires when |
|---|---|
| `{prefix}-{env}-entities-count-drift` | `CountDrift` (namespace `MediaLake/EntityCountDrift`) is above zero for a run. Any drift alarms. |
| `{prefix}-{env}-entities-count-drift-errors` | The check itself failed. A check that cannot run reports no drift, so this matters as much. |

## Investigating drift

1. Open the check's log group (`/aws/lambda/{prefix}-{env}-entitycountdriftfn`) and find the
   `Entity count drift` warning for the run. It lists the tenant id, the number checked, and up to 20
   entity ids with four counts each: the relationship and asset counts from the rows, and the same two counts from the indexes (the
   keys ending in `_indexed`). No names or metadata are logged.
2. Compare the direction of the error:
   - **Indexed lower than rows.** A projection event was lost, or the index was rebuilt and not
     refilled. Check the read-plane queue and DLQ (`entities-read-plane-rule-dlq`) and the projection
     worker's errors for that time.
   - **Indexed higher than rows.** A link was removed and its document was not. Check the same path
     for `RelationshipDeleted` events.
   - **Both asset and relationship counts zero for every entity.** The index is missing or empty; the
     API degrades to zeros when an index does not exist.
3. Check one entity by hand: `GET /entities/{id}` reports the indexed totals, and the entity's
   relationships list reads the rows.

## Recovery

Replaying the entity's link events through the read-plane projection rebuilds its documents; for
the whole tenant, invoke the read-plane projector with `{"rebuild": {"tenant_id": "<tenant>"}}`. A full reconciler is not built; the plan builds one immediately if drift is ever
confirmed, so record the tenant, the entity ids and the cause in the incident.

After recovery, run the check again to clear the alarm:

```bash
aws lambda invoke --function-name {prefix}-{env}-entitycountdriftfn \
  --payload '{}' --cli-binary-format raw-in-base64-out /tmp/drift.json && cat /tmp/drift.json
```

The result is `{"tenants": N, "checked": N, "drift": N}`. The alarm reports the latest run: it uses a one-hour period and keeps its state between runs, so it returns to OK within the hour after a run with `drift: 0`.

## Limits

- The sample covers up to `count_drift_sample_per_tenant` entities per tenant per day, taken from a
  bounded page of random shards. It finds systematic drift quickly and a single bad entity slowly.
- Tenants come from the face-index lifecycle projection (the same list the retention sweeper uses). A
  tenant that is not in that projection is not checked.
- Raise the sample size in deploy-config (`entities.alarms.count_drift_sample_per_tenant`, at most
  500) to widen coverage; the run time grows with it.
