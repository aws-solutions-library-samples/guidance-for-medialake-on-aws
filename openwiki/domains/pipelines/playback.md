---
type: Domain Topic
title: Execution playback
description: The journal-first record of canonical execution events, the current-state document, the
  coverage check, the two read routes and the recovery tools.
status: draft
owners:
- media-platform
sources:
- id: playback-route
  title: backend/src/pipelines/api/routes/playback.py
  resource: ../../../backend/src/pipelines/api/routes/playback.py
- id: playback-events
  title: backend/src/pipelines/domain/playback_events.py
  resource: ../../../backend/src/pipelines/domain/playback_events.py
- id: playback-state
  title: backend/src/pipelines/domain/playback_state.py
  resource: ../../../backend/src/pipelines/domain/playback_state.py
- id: playback-coverage
  title: backend/src/pipelines/domain/playback_coverage.py
  resource: ../../../backend/src/pipelines/domain/playback_coverage.py
- id: playback-mappings
  title: backend/src/pipelines/infra/playback_mappings.py
  resource: ../../../backend/src/pipelines/infra/playback_mappings.py
- id: playback-event-writer
  title: backend/src/pipelines/workers/playback_event_writer/handler.py
  resource: ../../../backend/src/pipelines/workers/playback_event_writer/handler.py
- id: playback-coverage-reconciler
  title: backend/src/pipelines/workers/playback_coverage_reconciler/handler.py
  resource: ../../../backend/src/pipelines/workers/playback_coverage_reconciler/handler.py
- id: playback-journal-replay
  title: backend/src/pipelines/workers/playback_journal_replay/handler.py
  resource: ../../../backend/src/pipelines/workers/playback_journal_replay/handler.py
- id: playback-state-rebuild
  title: backend/src/pipelines/workers/playback_state_rebuild/handler.py
  resource: ../../../backend/src/pipelines/workers/playback_state_rebuild/handler.py
- id: execution-stream-dispatcher
  title: backend/src/pipelines/workers/execution_stream_dispatcher/handler.py
  resource: ../../../backend/src/pipelines/workers/execution_stream_dispatcher/handler.py
- id: pipelines-stack
  title: infra/stacks/pipelines_service_stack.py
  resource: ../../../infra/stacks/pipelines_service_stack.py
---

# Execution playback

## Overview

Playback makes one execution replayable. It has two stores. The canonical event stream is an immutable
journal in S3 that is projected into an OpenSearch index. The current-state document is one OpenSearch
document per execution that is recomputed from the execution row. The concept is described in
[pipeline replay and playback](../../concepts/pipeline-replay-playback.md).

## Rules and behaviour

**Producers.** `sfn_events_ingest`, `execution_event_processor` and `execution_stream_dispatcher` put
canonical events onto the queue `pipe-playback-events`. The dispatcher derives the events that the runtime
originates from differences between stream images: `execution.created`, `execution.re_run_started`,
`workflow.child_started`, `workflow.child_completed`, `workflow.event_chain_observed`, `artifact.produced`
and `step.reused`. Each event has a deterministic id, so a repeated derivation creates no new event.

**Journal-first writer.** `playback_event_writer` is the only consumer of the queue, with batches of 10. In
one invocation it runs two stages in order: it commits an immutable batch and a manifest to S3, then it
projects the batch into the event stream write alias with a create-only bulk request. A projection failure
after a committed journal raises, the queue redelivers, and a new journal batch is written. Cross-batch
duplicate event ids are expected and counted. The projection converges because ids are deterministic and the
operation is `create`.

```
playback-events/tenant_id={t}/event_date=YYYY-MM-DD/source={source}/shard=00/batch-{sortable}.ndjson.gz
playback-event-manifests/tenant_id={t}/event_date=YYYY-MM-DD/manifest-{sortable}.json
```

A manifest records `received_event_count` (before deduplication), `distinct_event_id_count`, the event ids
and the touched executions. Reconciliation compares distinct identities and never line counts.

**State document.** `execution_stream_dispatcher` is one of two consumers of the executions table's stream
(the archiver owns `REMOVE`). Per batch it coalesces records by tenant and execution, recomputes each state
document once from a fresh read of the canonical execution row, and writes it to the state write alias. It
patches only the fields that it owns, so the `playback` coverage object that the reconciler writes survives
a recompute.

**Coverage.** `playback_coverage_reconciler` writes only the `playback` object on the state document. The
fast path takes `ExecutionCompleted` and `ExecutionFailed` through its queue, so a run that just ended is
verified within seconds. The repair path runs every 10 minutes and finds terminal executions whose coverage
is absent, `none` or `partial`, or not verified up to the terminal time, with a page size of 50 by default.
Verification is pure (`compute_coverage`): it checks the expected ownership of each source, namely lifecycle
events from EventBridge and step chains from Step Functions.

**Indices.** The state index is `ml-pipeline-execution-state-v1`, behind the aliases
`ml-pipeline-execution-state-write` and `ml-pipeline-execution-state-read`. The event stream begins at
`ml-pipeline-execution-events-000001`, behind `ml-pipeline-execution-events-write` and
`ml-pipeline-execution-events-read`, and rolls over by index state management at 30 GiB or 7 days. Its
lifecycle policy keeps data hot for 30 days, warm for 60 more, and deletes the index after 90 days. The S3
journal is the longer archive. The mappings are strict, and a deploy applies `put_mapping` so that new
fields reach indices created earlier.

**Status categories.** A canonical event carries a `status_category` derived from the status: `queued`,
`active`, `terminal_success` (for `succeeded` and `cached`), `terminal_failure` (for `failed` and
`timed_out`) and `terminal_neutral` (for `aborted`).

**Reads.** The two routes are independent so that window drift between the stores does not break a read.

| Route | Returns |
|---|---|
| `GET /pipelines/executions/{executionId}/playback/state` | The state document: projection status, taxonomies, causation, root resolution and the coverage object. |
| `GET /pipelines/executions/{executionId}/playback/events` | The canonical timeline in the pinned order, cursor-paginated. Query parameters: `pageSize` (default 200, at most 1,000), `eventTypes` (comma-separated), `redriveEpoch` and `cursor`. |

State without events renders a header with an empty timeline. Events without state render a timeline with
a degraded header. Neither is an error.

**Recovery tools.** Both tools have no event source and are invoked by an operator.

- `playback_journal_replay` replays journal batches into an event index with the original timestamps,
  deterministic ids and causal fields. It re-projects events verbatim and deduplicates by distinct event
  id. The payload may carry `tenant_id`, `event_date_from`, `event_date_to` and `target_alias`, which
  defaults to the live write alias.
- `playback_state_rebuild` is phase driven. `project` provisions the target state index, scans the execution
  rows (at most 2,000 per invocation, with a continuation token), projects them through the current
  contract and writes to the target index. `status` reports the alias mapping and document counts as a
  validation aid. `cutover` swaps the aliases atomically and keeps the previous index through a rollback
  window.

## Interfaces

| Route | Permission |
|---|---|
| `GET /pipelines/executions/{executionId}/playback/state` | `pipelines.executions:list` |
| `GET /pipelines/executions/{executionId}/playback/events` | `pipelines.executions:list` |

## Limits

| Limit | Value |
|---|---|
| Events page | 200 by default, 1,000 at most |
| Writer batch | 10 queue messages |
| Rebuild slice | 2,000 execution rows |
| Event index retention | 90 days |

## Related

- [Executions](executions.md)
- [Events](events.md)
- [Pipeline replay and playback](../../concepts/pipeline-replay-playback.md)
- [Persistence and projection planes](../../concepts/persistence-projection-planes.md)
