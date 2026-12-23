---
type: Domain Reference
title: Prompts architecture
description: The components of the Prompts service, what triggers each worker, the stores it uses, how it is deployed, and code-derived structural facts.
status: draft
owners:
- media-platform
resource_refs:
- domain-layer:domain-prompts
sources:
- id: prompts-stack
  title: infra/stacks/prompts_service_stack.py
  resource: ../../../infra/stacks/prompts_service_stack.py
- id: prompts-construct
  title: infra/constructs/domain/prompts_service.py
  resource: ../../../infra/constructs/domain/prompts_service.py
- id: name-history-relay-construct
  title: infra/constructs/domain/name_history_relay.py
  resource: ../../../infra/constructs/domain/name_history_relay.py
- id: prompts-api-handler
  title: backend/src/prompts/api/handler.py
  resource: ../../../backend/src/prompts/api/handler.py
- id: prompts-api-deps
  title: backend/src/prompts/api/deps.py
  resource: ../../../backend/src/prompts/api/deps.py
- id: prompts-workers
  title: backend/src/prompts/workers
  resource: ../../../backend/src/prompts/workers
- id: prompts-infra
  title: backend/src/prompts/infra
  resource: ../../../backend/src/prompts/infra
provenance:
  extracted:
  - '32 HTTP route(s) parsed from @app.<verb>() decorators (verb+path).'
  - '7 event class(es) defined in domain/events.py; 0 class(es) confirmed emitted via a direct publish_event(Class(...)) call.'
  - 'Emission mechanisms detected: none detected via known patterns, publish_event(variable).'
  - 'DynamoDB table_name values declared in the service stack: "prompt-executions", "prompts", self._executions_table.table_name, self._prompts_table.table_name.'
  - '6 worker directory/directories with handler.py.'
  inferred:
  - The components, triggers and stores of the Prompts service.
---

# Prompts architecture

## Components

```mermaid
flowchart LR
    client[API clients] --> gw[API Gateway]
    gw --> api[Prompts API function]
    api --> ptable[(prompts table)]
    api --> etable[(prompt-executions table)]
    api --> schema[Schema API]
    api --> bus{{Event bus}}
    bus -- PromptExecuted, ModelInvoked --> uq[[usage queue]]
    uq --> ingest[usage_ingest]
    ingest --> etable
    etable -- stream --> agg[usage_aggregate]
    agg --> etable
    ptable -- stream --> relay[name_history_relay]
    relay --> bus
    uq -.-> dlq1[[usage dead-letter queue]]
    etable -.-> dlq2[[aggregate dead-letter queue]]
    ptable -.-> dlq3[[relay dead-letter queue]]
```

The diagram shows the API function, its two tables and the Schema API, the three workers with their
triggers, and the dead-letter queue of each trigger.

`PromptsServiceStack` deploys the service. It creates the two tables and the `PromptsService`
construct, which creates the functions, the queue, the event bus rules and the permissions, and it
triggers an API Gateway deployment so the `/prompts` routes go live.

The API function (`backend/src/prompts/api/`) serves every route under `/prompts` with one
`APIGatewayRestResolver`. It is wrapped by the shared API middleware. The route modules register
themselves on import: prompts, bindings, compile, draft, labels, transfer, update availability, usage and
versions. The health route is registered first, so its static path is declared ahead of any dynamic
sibling route. Each request builds a tenant-scoped service object with a prompts repository, a Schema
gateway signed with the function's IAM credentials.

The code follows the domain layering: `domain/` holds pure Python with no AWS imports, `infra/`
holds the DynamoDB repositories and the gateways, `api/` holds the routes and request models, and
`workers/` holds the event handlers. Each function packages the code of its own directory.
`domain/` and `infra/` ship in the `domain-prompts` layer.

## Workers

| Worker | Trigger | Purpose |
|---|---|---|
| `usage_ingest` | The usage queue, in batches of 10, with partial-batch failure reporting | Write one raw execution record per event. |
| `usage_aggregate` | Stream of the `prompt-executions` table, in batches of 100 with 3 retries and a dead-letter queue | Add each new record to the daily rollups. |
| `bindings_projection` | The bindings queue, in batches of 10 | Keep binding rows in step with `PipelinePromptBindingsChanged`. |
| `purge` | A daily schedule | Delete archived prompts past their 90-day restore window. |
| `outbox_sweep` | A schedule | Republish prompt events whose outbox row was not cleared. |
| `name_history_relay` | Stream of the `prompts` table, filtered to inserts of `NAMEREV#` and `TOMBSTONE#` rows, in batches of 50 with 5 retries, batch splitting and a dead-letter queue | Announce name revisions as `ResourceRenamed` events. |

The worker behaviour is in [usage](usage.md) and [events](events.md). Every stream mapping that
has retries has a dead-letter queue, because a mapping without one drops a batch after its retries.

## Stores

| Store | Content | Notes |
|---|---|---|
| `prompts` table | Prompt items, drafts, versions, name and slug markers, name revisions | `GSI1` for the catalog listing. The stream carries the new image of each change. |
| `prompt-executions` table | Raw execution records and daily rollups | `GSI1` indexes the executions of a tenant by time. A `ttl` attribute expires records. The stream carries the new and old image. |
| Usage queue | `PromptExecuted` and `ModelInvoked` events | Visibility timeout 6 minutes, retention 4 days, dead-letter queue after 3 receives. |
| Aggregate dead-letter queue | Rollup batches that failed their retries | Depth alarm. |
| Relay dead-letter queue | Name-history batches that failed their retries | Depth alarm. |

Both tables are pay-per-request tables with point-in-time recovery and AWS-managed encryption, from
the shared table construct. Keys and records are described in the [overview](overview.md).

## Deployment

| Resource | Detail |
|---|---|
| API function | Mounted on the shared REST API at the resource path `prompts`, behind the shared authorizer. |
| Usage workers | Run under one execution role. |
| Event bus rules | `PromptExecuted` from `media-lake.pipelines`, and `ModelInvoked` from `media-lake.models` when the detail has `promptId` or `prompt_id`. Both target the usage queue. |
| API permissions | Read and write on the `prompts` table, read on the `prompt-executions` table, query on the indexes, publish to the application bus, and invoke of the Schema routes and the Pipelines prompt-reference route on the shared gateway. |
| Worker permissions | The ingest worker consumes the queue and writes the executions table. The aggregate worker reads the stream and writes the executions table. |

The authorizer resolves the function's calls to the Schema and Config APIs through the service
identity `prompts-api`, whose permission ceiling is `schemas:read` and `config:read`.

## Related

- [Overview](overview.md)
- [Events](events.md)
- [API](api.md)
- [Usage](usage.md)

---

Every section from here to the end of the page is derived from the code by
`tools/knowledge/refresh_structural_facts.py` and is not edited by hand.

## Structural facts

<!-- generated:facts:begin -->
## HTTP API (32 routes, verified from decorators)

- **GET** (14): `/prompts`, `/prompts/<prompt_ref>`, `/prompts/<prompt_ref>/bindings`, `/prompts/<prompt_ref>/draft`, `/prompts/<prompt_ref>/executions`, `/prompts/<prompt_ref>/executions/<execution_id>`, `/prompts/<prompt_ref>/export`, `/prompts/<prompt_ref>/labels`, `/prompts/<prompt_ref>/name-history`, `/prompts/<prompt_ref>/resolve`, `/prompts/<prompt_ref>/usage`, `/prompts/<prompt_ref>/versions`, `/prompts/<prompt_ref>/versions/<version>`, `/prompts/followers`
- **POST** (14): `/prompts`, `/prompts/<prompt_id>/archive`, `/prompts/<prompt_id>/draft/compile`, `/prompts/<prompt_id>/draft/validate`, `/prompts/<prompt_id>/duplicate`, `/prompts/<prompt_id>/restore`, `/prompts/<prompt_id>/versions`, `/prompts/<prompt_id>/versions/preview`, `/prompts/<prompt_ref>/bindings/remove`, `/prompts/<prompt_ref>/bindings/validate`, `/prompts/<prompt_ref>/compile`, `/prompts/<prompt_ref>/executions`, `/prompts/import`, `/prompts/update-availability`
- **PUT** (2): `/prompts/<prompt_id>/draft`, `/prompts/<prompt_id>/labels/<label>`
- **PATCH** (1): `/prompts/<prompt_id>`
- **DELETE** (1): `/prompts/<prompt_id>/labels/<label>`

## Events

Defined in `domain/events.py` (7): `PromptCreated`, `PromptUpdated`, `PromptArchived`, `PromptRestored`, `PromptVersionPublished`, `PromptLabelMoved`, `PromptCompiled`.

No direct `publish_event(Class(...))` call was found.

> Emission also uses indirection (publish_event(variable)), so the confirmed-direct list is a **lower bound**; the full emitted set was not exhaustively traced.

## Consumed events (registry)

`contracts/consumers.json` registers this domain as consuming: `pipeline-prompt-bindings-changed`. Corroborate with the domain CDK rule before treating as live.

## Worker directories with handler.py (6)

`bindings_projection`, `name_history_relay`, `outbox_sweep`, `purge`, `usage_aggregate`, `usage_ingest`

Trigger type (queue/stream/schedule/rule) is not inferred from the name; check the CDK event source.

## Python domain modules (14)

`compatibility`, `compiler`, `errors`, `events`, `models`, `naming`, `renderer`, `segment_binding`, `segmentation`, `services`, `ulid`, `update_availability`, `validation`, `versions`

## DynamoDB tables (declared in service stack)

`"prompt-executions"`, `"prompts"`, `self._executions_table.table_name`, `self._prompts_table.table_name`

## shared_utilities imports (AST)

`(root)`, `events`, `exceptions`, `health_route`, `models`, `name_history_relay`, `outbox`, `service_signing`, `service_urls`, `ulid`, `update_availability`
<!-- generated:facts:end -->
