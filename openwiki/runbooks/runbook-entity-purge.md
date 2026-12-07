---
type: Runbook
title: 'Runbook: entity purge stuck or overdue'
description: How entity Trash purge works, what the stuck, overdue, worker-error and silent-resumer alarms mean, and how to run the sweeper and the job resumer by hand.
status: draft
generated:
  by: agent/kiro
  at: '2026-11-17T22:40:00+00:00'
sources:
- id: entity-service-stack
  title: Entity service stack (purge schedules and alarms)
  resource: ../../infra/stacks/entity_service_stack.py
- id: yaml-models
  title: entities.trash and entities.alarms config models
  resource: ../../infra/config/models/yaml_models.py
- id: purge-jobs
  title: Purge sweeper, resumer and Empty trash
  resource: ../../backend/src/entities/workers/erasure/purge_jobs.py
- id: erasure-handler
  title: Erasure worker and purge saga
  resource: ../../backend/src/entities/workers/erasure/handler.py
- id: erasure-steps
  title: Purge step list
  resource: ../../backend/src/entities/workers/erasure/steps.py
- id: identity-repository
  title: Purge job and tombstone rows
  resource: ../../backend/src/entities/infra/identity_repository.py
---

# Runbook: entity purge stuck or overdue

Deleting an entity moves it to Trash with a fixed `purgeAt`. Purging removes it for good. Three
things start a purge, and all three claim the entity the same way (one transaction sets `CORE` to
`purging` and writes the job and tombstone row):

- **The sweeper** (`purge-sweep`, every `entities.trash.sweep_interval_minutes`, default 60) claims
  Trash entries whose `purgeAt` has passed. It exists only when `entities.trash.auto_purge_enabled`
  is true.
- **A person** permanently deletes one entity, or empties Trash for a previewed cutoff.
- **The job resumer** (`purge-resume`, every 5 minutes, always deployed) runs every claimed job that
  is due and every stalled one after its 15-minute lease.

All of it runs in `{prefix}-{env}-identityerasurefn`. A purge is a checkpointed saga: faces, crops,
art, evidence, lanes, reviews, artifacts, constraints, rollups, relationships, the merge pointer, the
partition, then projections, then verification that every projection is gone, then `CORE` last. A
job that dies resumes at its checkpoint.

## Alarms

Names are `{prefix}-{env}-…`. Minutes come from `entities.trash` in deploy-config.

| Alarm | Fires when | Meaning |
|---|---|---|
| `entitypurgestuck` | A purge job has been due for more than `stuck_alarm_minutes` (default 60). | The resumer is running but a job is not finishing. |
| `entitytrashoverdue` | The oldest due Trash entry is more than `overdue_alarm_minutes` (default 120) past `purgeAt`. Not deployed when `auto_purge_enabled` is false. | The sweeper is not claiming entries. |
| `entity-purge-worker-errors` | The worker has errors in two of three 5-minute periods. | A purge or index erasure is raising. |
| `entity-purge-resumer-silent` | The resumer has published no datapoint for 15 minutes. | The resumer is not running at all. The stuck alarm cannot see this, because it treats missing data as healthy. |

Metrics are in `MediaLake/EntityPurge`, dimension `service=entities-purge`:
`PurgeJobOldestDueSeconds`, `TrashOldestOverdueSeconds`, `EntityPurgesCompleted`,
`PurgeProjectionPending`.

## Stuck: a job is due but not finishing

1. Read the worker's log group. The resumer logs `purge job failed; it resumes after its lease`
   with the entity id; the exception names the step.
2. Find the job. It is the `ERASED#{entityId}` row under `TENANT#{tenantId}` in the control table
   (`item_type: erasure_record`). `completed_steps` shows the checkpoint and `step_counts` the
   counts so far. The row holds ids, a reason and counts, never names.
3. Common causes:
   - **`projections still present`** (and a rising `PurgeProjectionPending`). The saga republished the
     removal events and will not delete `CORE` until search, graph, embedding and Activity documents
     are confirmed gone. Check the consumers of `EntityDeleted` / `EntityPurged` and their rule DLQs
     (see the [relay runbook](runbook-entity-activity-relay.md)), then let the resumer retry.
   - A downstream API (assets or reviews) is failing for the lanes and reviews steps.
   - A throttled or unavailable store for faces, crops or art.
4. Fix the cause and wait for the next resumer run (5 minutes), or run it now:

   ```bash
   aws lambda invoke --function-name {prefix}-{env}-identityerasurefn \
     --payload '{"action":"purge-resume"}' --cli-binary-format raw-in-base64-out /tmp/resume.json
   ```

   The result reports `started`, `completed` and `failed` jobs.
5. To run one entity directly, use `{"action":"purge-run","tenantId":"…","entityId":"…"}`. Every
   step is idempotent.

Once a purge is claimed, restoring that entity from Trash is refused.

## Overdue: Trash entries past `purgeAt`

1. Confirm `auto_purge_enabled` is true. With it false the alarm and the sweeper are absent by
   design, and Trash is emptied only by people.
2. Check the sweeper's schedule rule and its DLQ (`entities-purge-schedule-rule-dlq`).
3. Run it:

   ```bash
   aws lambda invoke --function-name {prefix}-{env}-identityerasurefn \
     --payload '{"action":"purge-sweep"}' --cli-binary-format raw-in-base64-out /tmp/sweep.json
   ```

   The result reports `claimed`, `skipped` and `oldest_overdue_seconds`. One run claims at most
   `ENTITY_PURGE_SWEEP_BATCH` (200) entries, so a long backlog takes several runs.
4. Claimed jobs are then run by the resumer.

## Silent resumer

Check the `PurgeJobResumeSchedule` rule is enabled, its DLQ is empty, and the function is not
throttled or erroring at start. Invoke `purge-resume` by hand as above to confirm it runs.

## Changing thresholds

`purgeAt` is fixed when an entity is trashed, so changing `retention_days` affects new Trash entries
only. Alarm thresholds apply on the next deploy.
