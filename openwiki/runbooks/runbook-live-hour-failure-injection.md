---
type: Runbook
title: Live-hour pipeline failure injection and capacity checks
description: How to drop a live hour's completion, kill a run between two state writes, fail a finalize until the forced close, dead-letter an action, stall a source, re-send and redrive runs, and load the state partitions, on a validation deployment, and what each must converge to.
status: draft
generated:
  by: kiro/claude-opus-5.5
  at: '2026-11-20T12:00:00+00:00'
verified:
- by: process:code-review
  at: '2026-11-20T12:00:00+00:00'
sources:
- id: faults-module
  title: live-hour-advance-prepare 1.2.0 faults module (shared with the other hosts)
  resource: ../../extensions/nodes/live-hour-advance-prepare/1.0.0/src/faults.py
- id: prepare-handler
  title: live-hour-advance-prepare 1.2.0 handler
  resource: ../../extensions/nodes/live-hour-advance-prepare/1.0.0/src/handler.py
- id: reconcile-handler
  title: reconcile-live-partition 1.3.0 handler
  resource: ../../extensions/nodes/reconcile-live-partition/1.0.0/src/handler.py
- id: materialize-handler
  title: materialize-entity-graph 1.6.0 handler
  resource: ../../extensions/nodes/materialize-entity-graph/1.0.0/src/handler.py
- id: pipeline-manifest
  title: live-hour-interviews-incremental 1.3.0 manifest
  resource: ../../extensions/templates/resources/pipelines/live-hour-interviews-incremental/1.0.0/manifest.yaml
- id: capacity-probe
  title: State capacity probe
  resource: ../../scripts/pipelines/state-capacity-probe.py
- id: trigger-pipeline-route
  title: Manual pipeline start route
  resource: ../../backend/src/pipelines/api/routes/trigger_pipeline.py
provenance:
  extracted:
  - The faultInjection setting of live-hour-advance-prepare 1.2.0, reconcile-live-partition 1.3.0 and materialize-entity-graph 1.6.0 is off when empty; each entry names a point and an hourAssetId or sourceAssetId, and an unknown point fails the run.
  - A kill raises InjectedFault, a NodePermanentError, after committing its count to the pipeline-scope faults document of the hour's group, and fires times times per hour (default 1, at most 10).
  - drop_hour_complete skips only a service-event completion start; fail_finalize fails every finalize run in prepare; fail_action refuses the hour's matching actions with a 400 FAULT_INJECTED before any service call.
  - scripts/pipelines/state-capacity-probe.py writes only the test namespace t{epoch}, in groups capacity-probe-NNN, and exits 1 when anything throttled.
---

# Live-hour pipeline failure injection and capacity checks

## What it is

Rollout testing of the live-hour pipeline shows that
`live-hour-interviews-incremental` converges after the failures it is built to survive. Most of
them cannot be caused from outside at the moment they matter, so the pipeline (1.3.0, package
`live-source-interviews` 2.1.0) carries a validation-only variable,
`live_hour_fault_injection`, wired as `faultInjection` into four steps:

| Point | Step (node version) | What happens |
|---|---|---|
| `drop_hour_complete` | `n_classify` (`live-hour-advance-prepare` 1.2.0) | the hour's completion event is skipped (`fault_drop_hour_complete`) and nothing is written |
| `kill_after_index` | `n_classify` | the run fails after the `open-hours` index write, before the `hour` create |
| `fail_finalize` | `n_prepare` | every finalize run of the hour fails |
| `kill_after_readings` | `n_decide` (`reconcile-live-partition` 1.3.0) | the run fails after the `readings` write, before the `hour` commit |
| `kill_after_decide` | `n_decide` | the run fails after the `hour` commit, before apply and ack |
| `fail_action` | `n_materialize` (`materialize-entity-graph` 1.6.0) | the hour's actions of `kinds` (or `actionIds`) fail with 400 `FAULT_INJECTED`, dependants with 424 |

Use it on a test deployment only. Leave it `[]` in production.

## Setting a fault

The value is a JSON list. Each entry names one point and either the derived hour asset
(`hourAssetId`) or the live source whose every hour it disturbs (`sourceAssetId`; not for
`fail_action`). Kills also take `times` (1 to 10, default 1), counted per hour.

```json
[
  {"point": "kill_after_index", "sourceAssetId": "01a1d51f5cab_9b7c045a44bd"},
  {"point": "kill_after_decide", "hourAssetId": "<hour asset id>", "times": 1},
  {"point": "fail_action", "hourAssetId": "<hour asset id>", "kinds": ["upsert_mention"]}
]
```

- **At install.** Import `live-source-interviews` 2.1.0 with the `live_hour_fault_injection`
  answer set.
- **On an installed pipeline.** In the canvas, set **Failure Injection** to the same list on
  `n_classify`, `n_prepare`, `n_decide` and `n_materialize`, save and deploy. A step only acts on
  its own points, so the same list goes on all four.
- **Finding the hour.** The hour asset ids are the groups of the pipeline's State tab
  (`GET /pipelines/{id}/state`), and each run's `hour_asset_id` output.
- **Turning it off.** Set the list back to `[]` on the four steps and deploy. The kill counts
  stay in the hour's `faults` state document until the hour's state expires (7 days); a later
  fault with the same point on the same hour does not fire again unless `times` is raised.

Watch every case with: the hour's `hour` document in the State tab (`status`,
`finalize_attempts`, `closed_reason`, `closing`, `outbox.pending`, `outbox.failed`), the run list
of the pipeline, `GET /entities/assets/{hourAssetId}/relationships` and its graph for entity and link counts,
the `LiveHourFaultInjected` WARNING log lines, and the EMF metrics in `MediaLake/Nodes`.

## The cases

### A dropped completion (finalized by the sweep)

1. Set `drop_hour_complete` on the current hour (or its source) before the hour ends.
2. At the hour's end the completion run routes `skip fault_drop_hour_complete`; `hour` keeps
   `complete_seen: false`.
3. At the first `:20` sweep at least 5,700 s after the hour opened and 2,100 s after its last
   `hour` write, the sweep run routes `sweep` with the hour in `stale` and
   `LiveHourFinalizeRedriven` is 1 (alarm `{prefix}-{env}-live-hour-finalize-redriven`).
4. `requeue-self` starts a `spawned` run, which is not dropped: it finalizes the hour.
5. Expect: every interview of the hour `final`, the hour's `open-hours` entry gone, the same
   entities as an undisturbed hour.

### A finalize forced to fail (force-closed `finalize_failed`)

1. Set `fail_finalize` on the hour before it ends.
2. The completion run counts attempt 1 and fails in `n_prepare` (`InjectedFault`).
3. Each later start on the hour counts one more attempt and fails: the sweep re-drives it hourly,
   or start it by hand to go faster: `POST /pipelines/{id}/executions` with
   `{"input": {"assetId": "<hour asset id>"}}` (a manual start on a complete hour is its
   completion).
4. The fourth start routes `close` with `closed_reason: finalize_failed` and never reaches
   `n_prepare`; `ack` routes `closed` (seal only).
5. Expect: every interview `final` with `closedReason: finalize_failed` ("Final, closed early"
   in EN, the FR equivalent in FR), the `open-hours` entry gone, no voiceprint stored by the
   close, and `LiveHourFinalizeForceClosed` 1 with its alarm.

### A stalled source (force-closed `stalled`)

1. For a shorter test set `live_hour_stall_close_seconds` to 600 (its minimum) and deploy.
2. Stop the source mid-hour (pause the connector) for longer than that, until the hour's
   liveness reads `stalled`.
3. The next sweep selects the hour once `hour` has been quiet past the threshold; the re-drive
   routes `close` with `closed_reason: stalled`; `ack` routes `done` (a stalled hour is not
   sealed).
4. Resume the source. Its windows for the closed hour skip as `hour_final` and count
   `LiveHourLateWindow`.
5. Expect: every interview `final` with `closedReason: stalled`, the `open-hours` entry gone,
   `LiveHourFinalizeForceClosed` 1 with `reason=stalled`.

### A dead-lettered action

1. Set `fail_action` on the hour with `kinds` (for example `["upsert_mention"]`) or the ids of
   pending actions (`actionIds`, from `outbox.pending`).
2. Each run reports those actions in `n_materialize`'s `failed` with `400 FAULT_INJECTED`; `ack`
   counts an attempt each run. At the third the action and its dependants move to
   `outbox.failed` and `LiveHourActionDeadLettered` is emitted.
3. Expect: the hour still finalizes; `validate-hour`'s report counts the dead-lettered actions;
   no entity or link for them exists.

### Kills between two writes

- **`kill_after_index`.** Use `sourceAssetId`, so it fires on the source's next hour, whose id
  is not known before it opens. The first run of each hour fails after the index write; the
  next window's run creates the hour. Expect one index entry and one `hour` document per hour.
- **`kill_after_readings`.** The run fails after the `readings` write; `processed_until_ms` does
  not move. The next run covers the same range again and its readings write is a no-op.
- **`kill_after_decide`.** The run fails after the `hour` commit; its actions stay pending.
  The next window's run applies them with their ids. If the kill lands on the hour's finalize
  run, the hour stays `finalizing`; the sweep re-drives it and the re-drive finishes it.
- Expect after each: the same entities, links and lane rows as an undisturbed hour, with no
  duplicate (`GET /entities/assets/{hourAssetId}/relationships` and the graph).

### Duplicate, redriven and out-of-order runs

No fault is needed:

- **Duplicate commit.** `POST /pipelines/{id}/executions` with
  `{"input": {"assetId": "<hour asset id>"}}` on an open hour is a window commit: it routes
  `skip nothing_new`, or reconciles a range nobody covered yet. Expect no new entity or link.
- **Redrive.** Retry a run failed by a kill with `POST /pipelines/executions/{executionId}/retry`.
  Its `decide` finds the range covered (`skip covered`) or re-applies it; expect no duplicate.
- **Completion before the last commit.** Happens every hour: the hour completes about 40 s
  before its last window's transcript commits; the finalize run waits in `n_coverage`.
- **Out of order.** Windows commit concurrently; a commit past a gap routes `skip nothing_new`
  and the window behind it carries both.
- **A single-flight claim naming a dead execution.** Stop a running execution of the hour
  (`aws stepfunctions stop-execution --execution-arn <arn>`). The next start for the hour is
  not held: the trigger worker sees the claim's execution is no longer running.

## Capacity

`scripts/pipelines/state-capacity-probe.py` runs N synthetic hour groups, each doing one
live-hour run's state I/O every period (about 460 write units a run at 120 KiB), in the
pipeline's **test** namespace (`t{epoch}`), through the same client the nodes use. It deletes its
rows at the end (they expire within a day anyway) and exits 1 when anything throttled.

```bash
uv run --project infra python scripts/pipelines/state-capacity-probe.py \
  --profile <profile> --region us-east-1 --table <prefix>-<env>-pipeline-trigger-state \
  --tenant default --pipeline-id <pipeline id> --partitions 8 --epoch 1 \
  --sources 50 --minutes 10 --period 60
```

Expect `PipelineStateThrottled` 0, no `StateUnavailable`, and 0 in the table's CloudWatch
`ThrottledRequests`, `WriteThrottleEvents` and `ReadThrottleEvents` over the window (the report
includes them). At the same time the deployed pipeline's own `PipelineStateThrottled` (namespace
`MediaLake/Nodes`, dimension `NodeId`) stays 0. The counter includes `ThrottlingException` and
`RequestLimitExceeded`, the answers an on-demand table gives, as well as
`ProvisionedThroughputExceededException`.
