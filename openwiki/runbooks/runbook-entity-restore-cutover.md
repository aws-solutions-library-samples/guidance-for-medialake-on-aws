---
type: Runbook
title: 'Runbook: entity table restore and purge tombstone replay'
description: How to restore the entity tables from point-in-time recovery without bringing back purged entities, by applying every later purge tombstone before serving traffic.
status: draft
generated:
  by: agent/kiro
  at: '2026-11-17T22:40:00+00:00'
sources:
- id: purge-jobs
  title: Purge claim, job and tombstone
  resource: ../../backend/src/entities/workers/erasure/purge_jobs.py
- id: erasure-handler
  title: Erasure worker (purge-run action)
  resource: ../../backend/src/entities/workers/erasure/handler.py
- id: identity-repository
  title: Erasure record (tombstone) rows
  resource: ../../backend/src/entities/infra/identity_repository.py
- id: entity-service-stack
  title: Entity tables, PITR and removal policy
  resource: ../../infra/stacks/entity_service_stack.py
- id: validate-restore-cutover
  title: Restore cutover validation command
  resource: ../../scripts/validate-restore-cutover.py
---

# Runbook: entity table restore and purge tombstone replay

Purging an entity deletes its rows. Point-in-time recovery (PITR) can still hold those rows for the
configured window (`entities.storage.pitr_recovery_days`, 1 to 35). That is a bounded exception to
purge: the bytes are not readable by the application after a live purge, but a table restored from
before the purge would bring the entity back, with its faces and evidence rows, and serve it.

**A restored table must not serve traffic until every purge that happened after the restore point has
been applied to it.**

`scripts/validate-restore-cutover.py` ([source](../../scripts/validate-restore-cutover.py)) refuses
the cutover while a purge newer than the restore point has not been applied to the restored table.
It reads the live control table and the restored data table, and applies nothing unless asked. The
checklist below stays the procedure; the command is the gate in steps 6 and 7. A restored-table
cutover test is still an open item.

## What marks a purge

Claiming a purge writes a **tombstone** in the same transaction that sets `CORE` to `purging`: the
`ERASED#{entityId}` row under `TENANT#{tenantId}` in the control table (`item_type: erasure_record`).
It holds ids, the acting principal's internal id, a reason from a fixed list, status, completed steps,
counts and times. It is written first and survives the purge, so the live control table is the record
of every purge.

## Procedure

1. **Freeze.** Stop traffic to the entities API and pause the purge schedules
   (`PurgeJobResumeSchedule`, `TrashPurgeSweepSchedule`) so the live control table stops changing.
2. **Record the restore point** `T`. Every tombstone with `started_at` later than `T` is unapplied in
   the restored copy. Also take every tombstone whose status was `in_progress` at `T`, because those
   purges had only partly run.
3. **Export the tombstones from the live control table.** Query or scan items with
   `item_type = erasure_record` and `started_at > T` (plus the in-progress ones). Write the list of
   `(tenant_id, entity_id)` pairs to a file. Ids only.
4. **Restore both tables** (`entities-data` and `entities-control`) from PITR to `T` as new tables.
   Do not restore over the live tables; keep them until the cutover is confirmed.
5. **Point a copy of the erasure worker at the restored tables** (set `ENTITIES_DATA_TABLE_NAME` and
   `ENTITIES_CONTROL_TABLE_NAME` to the restored names) in a non-serving environment.
6. **Apply each tombstone.** For every pair from step 3:
   1. Write the tombstone row into the restored control table so the saga's claim is idempotent.
   2. Run the purge: `{"action":"purge-run","tenantId":"…","entityId":"…"}`. The saga is idempotent and
      steps that find nothing to delete complete at once. It deletes `CORE` last, and only after the
      search, graph, embedding and Activity projections are confirmed gone.
   3. Confirm the restored `CORE` row is absent and the job reports `completed`.
7. **Verify.** For every pair in the file, `GetItem` on `CORE` returns nothing in the restored data
   table, and no row remains in the entity's partition. Any pair that fails blocks the cutover.
   Run the validation command for the same check, against the restored data table:

   ```bash
   python scripts/validate-restore-cutover.py \
     --live-control-table <live entities-control> \
     --restored-data-table <restored entities-data> \
     --restore-point <T, ISO-8601> [--tenant <tenantId>] [--region <region>] [--json]
   ```

   It reads every purge tombstone in the live control table and checks the ones the restore point
   does not already contain: any purge that was not `completed`, or whose start or completion is
   later than `T`, or whose times cannot be read (it fails closed). For each of those it queries
   the entity's partition in the restored table. A partition that still holds any row is printed as
   an `UNAPPLIED` line (tenant id, entity id, reason, status). Output carries ids and counts only.
   `--tenant` narrows the read to one tenant with a query instead of a scan.

   | Exit code | Meaning |
   |---|---|
   | `0` | Every purge newer than `T` is applied. The cutover may proceed. |
   | `1` | At least one purge is unapplied. Apply it (step 6, or `--apply`) and run again. |
   | `2` | Usage error: bad arguments, or an unsafe table combination. |

   `--apply` (which needs `--live-data-table`) deletes the remaining rows of each unapplied
   entity's partition from the restored table only, then checks again. It refuses to run when the restored table is
   the live data table, or when the restored data table is the live control table. It does not
   touch the search, vector, graph or Activity projections; rebuild those in step 8. Treat
   exit code `0` as necessary, not sufficient: step 8 and the sign-off still apply.
8. **Rebuild projections.** Restored tables hold rows the OpenSearch, graph and embedding projections
   have not seen, and the projections may hold entities purged since. Rebuild the tenant's
   relationship documents by invoking the read-plane projector with
   `{"rebuild": {"tenant_id": "<tenant>"}}` (it re-projects every `REL#` row into
   `entities_{t}` and sweeps documents whose row is gone; see the
   [entities concept](../domains/entities/overview.md)), re-index the entity and Activity
   documents by replaying their events, then run the count-drift check
   ([count drift](runbook-entity-count-drift.md)) and expect `drift: 0`.
9. **Cut over** only when steps 6 to 8 pass. Re-enable the purge schedules after traffic is back.
10. Delete the superseded live tables only after the retention you owe for purged data has passed;
    until then they hold purged bytes.

## What not to do

- Do not serve the restored tables "briefly" to check them. A purged person is visible the moment
  they are served.
- Do not skip a tombstone because the entity looks unimportant.
- Do not write names, aliases or metadata into the export or the incident ticket. The ids are enough.

## Purge evidence

Evidence for a live purge states that restorable copies (PITR and backups) may still hold the entity
until their retention window ends. A restore that has had every tombstone applied removes them from
the restored copy; the backups themselves age out.
