---
id: concept-error-classes
title: 'Error contract: node error classes'
description: The six node error classes (throttled, transient, timeout, permanent, contract, credential) shared by the node middlewares, the ASL retry/catch generator and the step dead-letter disposition; verified against the JSON contract and its consumers.
type: Concept
status: stable
owners:
  - media-platform
sources:
  - id: contracts-errors-error-classes-json
    title: contracts/errors/error-classes.json
    resource: ../../contracts/errors/error-classes.json
  - id: contracts-errors-error-classes-schema-json
    title: contracts/errors/error-classes.schema.json
    resource: ../../contracts/errors/error-classes.schema.json
  - id: retry-taxonomy
    title: backend/src/pipelines/domain/retry_taxonomy.py
    resource: ../../backend/src/pipelines/domain/retry_taxonomy.py
  - id: node-core-errors
    title: layers/node-middleware-python/python/medialake_node_core/errors.py
    resource: ../../layers/node-middleware-python/python/medialake_node_core/errors.py
resource_refs: []
generated:
  by: agent/kiro
  at: '2026-09-16T19:40:00+00:00'
verified:
  - by: agent/kiro
    at: '2026-09-16T19:40:00+00:00'
relationships:
  - type: relates_to
    target: domain-pipelines
  - type: relates_to
    target: concept-node-middleware
inferred: []
update_history:
  - date: '2026-09-16'
    change: "Created after merging main (retry-taxonomy / failure-legibility story). Contents verified against the JSON, the middleware exception classes, and the ASL generator."
    by: agent/kiro
---

# Error contract: node error classes

- **Contract:** `contracts/errors/error-classes.json` (version 1), schema
  `contracts/errors/error-classes.schema.json`.
- **Emitted by:** node middlewares as Python/JS/Java/Rust exception classes whose *names* are the
  wire value Step Functions matches (`medialake_node_core/errors.py` defines all six).
- **Consumed by:** the ASL generator (`pipelines/infra/sfn_generator.py` via
  `domain/retry_taxonomy.py`) for per-class `Retry` and `Catch`; the step dead-letter disposition
  (`domain/step_dlq.py`); execution/failure projections and the UI's failure attribution.
- **Parity:** `backend/tests/pipelines/test_retry_taxonomy_parity.py` asserts the Python
  embedding equals the JSON byte-for-byte (the deploy worker cannot read `contracts/` at runtime).

## Classes

| Class | Retryable | Backoff (interval s / max attempts / rate / max delay s) | Aliases matched | Post-retry disposition |
|---|---|---|---|---|
| `NodeThrottledError` | yes | 5 / 6 / 2.0 / 300, FULL jitter, honours `Retry-After` | `ThrottlingError`, `TooManyRequestsException`, `Http429` | `auto_redrive` candidate |
| `NodeTransientError` | yes | 2 / 5 / 2.0 / 120, FULL jitter | `ConnectionError`, `ServiceUnavailableError`, `Http5xx` | `auto_redrive` candidate |
| `NodeTimeoutError` | yes | 10 / 3 / 2.0 / 120, FULL jitter | `TimeoutError`, `NodeTimeout` | `human_review` |
| `NodePermanentError` | no (1 attempt) | — | `ValueError`, `NotFoundError`, `UnsupportedMediaError` | `human_review` |
| `NodeContractError` | no (1 attempt) | — | `ValidationError`, `SchemaValidationError`, `OutputContractError` | `human_review` |
| `NodeCredentialError` | no (1 attempt) | — | `SecretResolutionError`, `Http401`, `Http403`, `AccessDeniedException` | `human_review` |

Aliases are **inbound classification only** — the middleware maps a foreign exception carrying one
of those names into the class; the emitted `errorType` is always the class name. (`NodeTimeout` is
an alias, never an emitted name; the SFN Catch list that once matched on it was replaced by
`catch_error_equals()`, which enumerates the class names.)

## How the generator uses it

- One `Retry` entry per retryable class, `ErrorEquals` = class name + its Lambda-native aliases,
  ordered most-specific-first; non-retryable classes get `MaxAttempts: 1` semantics by omission.
- `Catch` on every Task / task-token state routes `NodeExecutionError` plus **all six** class names
  to the per-node failure handler, so post-retry failures surface node-scoped.
- The same class drives the step-DLQ disposition (`domain/step_dlq.py`): capacity classes may be
  auto-redriven by `workers/step_dlq_redrive` after cooldown and within the 14-day SFN redrive
  window; everything else is marked for human review.

## Delivery behaviour on transient errors

- The auto-redrive worker never acknowledges a message on a transient Step Functions error
  (`ThrottlingException`, `ExecutionLimitExceeded`, `AccessDenied`, `ServiceUnavailable`): it
  re-raises so SQS redelivers (`backend/src/pipelines/workers/step_dlq_redrive/handler.py`). Only
  the definitive not-redrivable codes route the failure to human review.
- All four middlewares treat `PutEvents.FailedEntryCount > 0` as a failed publish of
  `NodeRunCompleted` (for example `layers/node-middleware-python/python/medialake_node_core/events.py`
  and `layers/node-middleware-js/nodejs/node_middleware/node_run_events.ts`).
