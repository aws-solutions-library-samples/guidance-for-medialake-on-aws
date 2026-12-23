---
type: Domain Topic
title: Prompt usage and executions
description: How executions that other services report become raw records and daily rollups, and how the usage and execution routes read them.
status: draft
owners:
- media-platform
sources:
- id: prompts-executions-repository
  title: backend/src/prompts/infra/executions_repository.py
  resource: ../../../backend/src/prompts/infra/executions_repository.py
- id: prompts-usage-routes
  title: backend/src/prompts/api/routes/usage.py
  resource: ../../../backend/src/prompts/api/routes/usage.py
- id: prompts-usage-ingest
  title: backend/src/prompts/workers/usage_ingest
  resource: ../../../backend/src/prompts/workers/usage_ingest
- id: prompts-usage-aggregate
  title: backend/src/prompts/workers/usage_aggregate
  resource: ../../../backend/src/prompts/workers/usage_aggregate
- id: prompts-construct
  title: infra/constructs/domain/prompts_service.py
  resource: ../../../infra/constructs/domain/prompts_service.py
- id: prompts-stack
  title: infra/stacks/prompts_service_stack.py
  resource: ../../../infra/stacks/prompts_service_stack.py
- id: prompts-constants
  title: infra/constants/_services/prompts.py
  resource: ../../../infra/constants/_services/prompts.py
- id: prompts-request-models
  title: backend/src/prompts/api/models.py
  resource: ../../../backend/src/prompts/api/models.py
- id: prompts-errors
  title: backend/src/prompts/domain/errors.py
  resource: ../../../backend/src/prompts/domain/errors.py
---

# Prompt usage and executions

## Overview

The Prompts service does not run prompts, so it learns about use from events. The Pipelines service
publishes `PromptExecuted`, and the Models service publishes `ModelInvoked` for each invocation
that carries a prompt. A queue and two workers turn those events into raw execution records and daily
rollups. The usage route reads the rollups, and the execution routes read the raw records, which
include the compiled prompt that was sent. A prompt-service outage delays usage figures and never
slows or fails an invocation, because the producers publish and move on.

## Rules and behaviour

### Intake

```mermaid
flowchart LR
    bus{{Event bus}} -- PromptExecuted --> uq[[usage queue]]
    bus -- ModelInvoked with a prompt id --> uq
    uq --> ingest[usage_ingest]
    ingest --> exec[(EXEC records)]
    exec -- stream insert --> agg[usage_aggregate]
    agg --> rollups[(daily rollups)]
    uq -. after 3 receives .-> dlq[[dead-letter queue]]
```

The diagram shows two event types entering one queue, the ingest worker writing raw records, and
the aggregate worker turning each new record into daily counters.

Two event bus rules send events to the usage queue:

| Event | Source | Filter |
|---|---|---|
| `PromptExecuted` | `media-lake.pipelines` | None. |
| `ModelInvoked` | `media-lake.models` | The detail has `promptId` or `prompt_id`. |

The queue has a visibility timeout of 6 minutes and keeps messages for 4 days. A message moves to
the dead-letter queue after 3 receives, and an alarm watches that queue. The worker reads batches
of 10 messages and reports failures per message.

### Ingest worker

`usage_ingest` normalizes each message into one execution record and writes it. A message is
acknowledged without a write when it is not valid JSON, when the event has no prompt identifier or
no tenant identifier, when its source is neither of the two above, or when it has no execution
identifier. Any other failure returns the message to the queue.

- The detail keys are read in both snake case and camel case.
- The execution identifier is `execution_id` for a pipeline event, and `execution_id` or
  `invocation_id` for a model event.
- The record stores the prompt identifier, version and alias, the user, the source, the pipeline
  execution, node and pipeline identifiers, the model provider and model identifier, the token
  counts, the latency, the status, an error message and the time of the execution.
- A model event reports its caller's identifiers in a nested `callerContext`. The worker reads the
  flat keys first and the nested ones next, so the record can be joined to the pipeline run and node
  that used the prompt.
- A source of a pipeline event defaults to `pipeline`, and that of a model event to
  `ai_model_service`, when the detail has no `source`.
- The total token count is the sum of the prompt and completion counts when the event omits it.
  The worker also accepts the input and output token names that the Models service uses.
- The record keeps the compiled prompt that the Models service snapshotted: the rendered request
  after redaction, with presigned query strings removed. It is stored as a JSON string so that the
  order of keys, which is the order of the request, and the numbers in a schema survive.
  A record also keeps the slot names, the redacted slot names and the enforcement mode.
- The write is conditional on the sort key not existing. The sort key is `EXEC#{executedAt}#{executionId}`,
  so a redelivered event with the same timestamp is stored once. When an event carries no
  timestamp, the sort key uses the time of the write, the event is stored again when redelivered, and the
  record is never counted in the rollups.
- A raw record expires after `invocations_warm_total_days` (90 by default). A payload too large for the item (over 256 KB) is stored in S3 and the record keeps the pointer; the read routes resolve it.
- The execution source is `pipeline`, `models_service`, `agent`, `chat` or `test`; the Models service carries it on the event.

### Aggregate worker

`usage_aggregate` reads the stream of the executions table. It handles only inserts of `EXEC#` items
and skips an item with no tenant, prompt or execution time. It skips every record whose source is
`test`, so test and playground runs never enter the rollups; the raw record stays.

For each record the worker adds counters to two items, with atomic increments:

| Item | Key | Content |
|---|---|---|
| Prompt rollup | `TENANT#{tenantId}#PROMPT#{promptId}`, `USAGE#DAY#{date}` | Counters for one prompt and day. |
| Tenant rollup | `TENANT#{tenantId}#USAGE`, `DAY#{date}` | The same counters for the whole tenant and day. |

- The day is the first 10 characters of the execution time.
- The counters are the execution count, the success and failure counts, the prompt, completion and
  total token counts and the sum of latencies. A status other than `success` counts as a failure.
- The item also keeps a count per prompt version and per source, and the largest latency of the
  day, which a conditional update keeps best-effort.
- A rollup expires after 400 days.
- A rollup is applied once per execution: the worker records the execution id, so a retried stream
  record is not counted twice. The stream mapping reads in batches of 100, retries 3 times and then
  sends the batch to a dead-letter queue with an alarm.

### Usage

`GET /prompts/{prompt_ref}/usage` aggregates the daily rollups of the prompt for a trailing period.

- `period` is `1d`, `7d`, `30d`, `90d` or `365d`. Any other value is treated as `7d`.
- The response has the summary (total, successful and failed executions, total, prompt and
  completion tokens, and the average latency in milliseconds), the execution count per version and
  per source, and a daily trend of the date, executions and total tokens in ascending date order.
- The average latency is the sum of the latencies divided by the number of executions, rounded.
- The prompt must exist in the tenant. The route reads the prompt first, so an unknown reference is
  refused with `PROMPTS-001`.
- Because rollups outlive the raw records they were built from, usage can cover a period whose
  individual executions have expired.

### Executions

`GET /prompts/{prompt_ref}/executions` lists the raw records of a prompt, newest first.

- `pageSize` is 1 to 100, 20 by default. `cursor` continues a previous page.
- `pipelineExecutionId` narrows the list to the invocations of one pipeline run. A reader that holds
  the execution identifier from a produced metadata value uses it to find the prompt text behind
  that value.
- The filter runs after the page is read, so a filtered page can hold fewer items than `pageSize`,
  or none, while still returning a cursor.
- Each item is the stored record without storage keys and without the expiry attribute. The
  compiled prompt is returned exactly as stored, without case conversion of its keys.

`GET /prompts/{prompt_ref}/executions/{execution_id}` returns one record. The sort key holds the
time, so the service finds the record by querying the prompt's executions for the identifier,
newest first, in pages of 200 rows and for at most 50 pages. A record that is not found, or that is
older than the retention window, is refused with `PROMPTS-029`. The message states how long raw records
are kept.

## Interfaces

| Route | Permission | Purpose |
|---|---|---|
| `GET /prompts/{prompt_ref}/usage` | `prompts:read` | Usage figures for a period. |
| `GET /prompts/{prompt_ref}/executions` | `prompts:read` | List execution records. |
| `GET /prompts/{prompt_ref}/executions/{execution_id}` | `prompts:read` | One record with its compiled prompt. |

The inbound events are `PromptExecuted` and `ModelInvoked`. The service publishes no event for
usage. `PromptCompiled`, which the compile route publishes, is not an input to this pipeline. See
[events](events.md).

## Errors

| Code | Status | Condition |
|---|---|---|
| `PROMPTS-001` | 404 | The prompt does not exist in the tenant. |
| `PROMPTS-029` | 404 | No raw record has that identifier for the prompt, or it has expired. |

## Limits

| Limit | Value |
|---|---|
| Retention of a raw execution record | 90 days |
| Retention of a daily rollup | 400 days |
| Usage periods | 1, 7, 30, 90 or 365 days |
| Page size of the execution list | 1 to 100, default 20 |
| Pages scanned to find one execution | 50 pages of 200 rows |
| Queue visibility timeout | 6 minutes |
| Queue retention | 4 days |
| Receives before the dead-letter queue | 3 |
| Messages per ingest batch | 10 |
| Records per aggregate batch | 100 |
| Stream retries before the dead-letter queue | 3 |

## Related

- [Overview](overview.md)
- [Events](events.md)
- [Compile](compile.md)
- [Pipelines](../pipelines/overview.md)
- [Models](../models/overview.md)
