---
type: Platform Concept
title: Pipeline Replay, Reuse and Playback (Observed)
description: Digest-based step reuse, replay pointers, playback records, and cross-pipeline artifact reuse.
status: stable
generated: { by: "kiro", at: "2026-10-09T00:44:48.883Z" }
verified:
- by: process:validate-okf
  at: '2026-09-03T00:00:00+00:00'
- by: process:okf-quality-audit
  at: '2026-09-06T21:36:00+00:00'
- by: process:okf-quality-audit
  at: '2026-09-07T20:01:32+00:00'
sources:
- id: backend-src-pipelines-domain-step-reuse-py
  title: backend/src/pipelines/domain/step_reuse.py
  resource: ../../backend/src/pipelines/domain/step_reuse.py
- id: layers-node-middleware-python-replay-py
  title: layers/node-middleware-python/python/medialake_node_core/replay.py
  resource: ../../layers/node-middleware-python/python/medialake_node_core/replay.py
- id: backend-src-pipelines-infra-sfn-generator-py
  title: backend/src/pipelines/infra/sfn_generator.py
  resource: ../../backend/src/pipelines/infra/sfn_generator.py
- id: backend-src-pipelines-api-routes-replay-invalidations-py
  title: backend/src/pipelines/api/routes/replay_invalidations.py
  resource: ../../backend/src/pipelines/api/routes/replay_invalidations.py
- id: backend-src-pipelines-api-routes-playback-py
  title: backend/src/pipelines/api/routes/playback.py
  resource: ../../backend/src/pipelines/api/routes/playback.py
- id: backend-src-pipelines-domain-playback-state-py
  title: backend/src/pipelines/domain/playback_state.py
  resource: ../../backend/src/pipelines/domain/playback_state.py
- id: backend-src-pipelines-domain-playback-events-py
  title: backend/src/pipelines/domain/playback_events.py
  resource: ../../backend/src/pipelines/domain/playback_events.py
- id: backend-src-pipelines-workers-playback-event-writer
  title: backend/src/pipelines/workers/playback_event_writer
  resource: ../../backend/src/pipelines/workers/playback_event_writer
- id: backend-src-pipelines-workers-playback-state-rebuild
  title: backend/src/pipelines/workers/playback_state_rebuild
  resource: ../../backend/src/pipelines/workers/playback_state_rebuild
- id: backend-src-pipelines-workers-playback-coverage-reconciler
  title: backend/src/pipelines/workers/playback_coverage_reconciler
  resource: ../../backend/src/pipelines/workers/playback_coverage_reconciler
- id: infra-stacks-pipelines-service-stack-py
  title: infra/stacks/pipelines_service_stack.py
  resource: ../../infra/stacks/pipelines_service_stack.py
id: concept-pipeline-replay-playback
owners:
- media-platform
relationships:
- type: relates_to
  target: domain-pipelines
  evidence: extracted
provenance:
  extracted:
  - sfn_generator.py gives each reuse-eligible Lambda Task a `replay` block (`_replay_block`); the node
    middleware makes the reuse decision inside the invocation.
  - 'Reuse behaviour: an identical re-run is reused, a config change or invalidation misses, reuse works
    across pipelines, and the execution UI shows "Reused from".'
  - Playback event writer, state rebuild, coverage reconciler and journal replay workers are referenced
    by pipelines_service_stack.py.
  - Playback API routes expose state and event reads.
  inferred: []
---

# Pipeline Replay, Reuse and Playback (Observed)

## Step reuse

Step reuse is active in deployed pipelines.

- **Eligibility.** A node version is reusable when its manifest declares `deterministic: true` and it
  executes as a Lambda (the catalog derives `allow_reuse`). The deploy worker reads the pinned
  version's `allow_reuse` / `code_package_digest` and the compiler adds a `replay` block to that
  Task's payload (`sfn_generator._replay_block`). Approval, task-token, ECS and condition states get
  none; `/pipelines/{id}/test` runs get none.
- **Decision.** Made inside the node invocation by the middleware (Python `medialake_node_core.replay`,
  JS `replay.ts`): identity = resolved config, digest of every input the step was handed, code digest,
  and a content anchor (an input `asset_checksum`, else the run subject's content hash). When the run's
  subject refs carry more than asset ids (an `asset_segment` extent, provenance, pins), they join the
  declared inputs, so two segments of one asset never share a key. A hit
  completes the step by reference without running the handler; a miss executes and advances the
  pointer forward-only. Everything fails open, at WARNING.
- **Storage.** Pointers live in the pipeline-executions table under
  `TENANT#{t}#ENV#{env}#ASSET#{asset}` / `REPLAY#STEP#{key}` (`infra/replay_pointer_repository.py`); node
  roles get GetItem/UpdateItem on exactly those partitions. The backend twin of the key is
  `domain.step_reuse.compute_identity_hash`; `contracts/replay/step-identity-vectors.json` pins all three.
- **Invalidation.** `POST /pipelines/replay-invalidations` flags matching pointers; the middleware
  treats a flagged pointer as a miss.

## Playback

Playback has stronger deployment evidence:

- event writer;
- playback state rebuild;
- coverage reconciler;
- journal replay;
- OpenSearch mappings/read helpers;
- API routes for playback state/events.

These workers are referenced by `PipelinesServiceStack` and data-plane infrastructure.

The executions-stream dispatcher treats only `EXEC#{id}` as an execution row and
`EXEC#{id}#STEP#…` as a step row (`is_execution_row_key` in
`backend/src/pipelines/domain/playback_state.py`). Other sub-rows, such as the model-cost ledger
`EXEC#{id}#MODELCOST#{invocation}`, derive no events and project no state, as the execution
archiver already skips `#MODELCOST#`. Read as an execution, a ledger INSERT fell back to
stream-approximate time and fired the approximate-timestamp alarm.

## Review rule

Distinguish three states in future docs: code exists, CDK deploys it, and a runtime path invokes it.
Do not mark a replay capability active from checked-in domain logic alone.

## Related

* relates to [Pipelines Domain](../domains/pipelines/overview.md)
