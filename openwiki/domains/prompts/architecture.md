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
  - '25 HTTP route(s) parsed from @app.<verb>() decorators (verb+path).'
  - '8 event class(es) defined in domain/events.py; 0 class(es) confirmed emitted via a direct publish_event(Class(...)) call.'
  - 'Emission mechanisms detected: none detected via known patterns, publish_event(variable).'
  - 'DynamoDB table_name values declared in the service stack: "prompt-executions", "prompts", self._executions_table.table_name, self._prompts_table.table_name.'
  - '3 worker directory/directories with handler.py.'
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
    api --> pipelines[Pipelines API]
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

The diagram shows the API function, its two tables and two peer APIs, the three workers with their
triggers, and the dead-letter queue of each trigger.

`PromptsServiceStack` deploys the service. It creates the two tables and the `PromptsService`
construct, which creates the functions, the queue, the event bus rules and the permissions, and it
triggers an API Gateway deployment so the `/prompts` routes go live.

The API function (`backend/src/prompts/api/`) serves every route under `/prompts` with one
`APIGatewayRestResolver`. It is wrapped by the shared API middleware. The route modules register
themselves on import: prompts, aliases, bindings, compile, draft, update availability, usage and
versions. The health route is registered first, so its static path is declared ahead of any dynamic
sibling route. Each request builds a tenant-scoped service object with a prompts repository, a Schema
gateway and a Pipelines gateway. Both gateways sign their requests with the function's IAM
credentials.

The code follows the domain layering: `domain/` holds pure Python with no AWS imports, `infra/`
holds the DynamoDB repositories and the gateways, `api/` holds the routes and request models, and
`workers/` holds the three event handlers. Each function packages the code of its own directory.
`domain/` and `infra/` ship in the `domain-prompts` layer.

## Workers

| Worker | Trigger | Purpose |
|---|---|---|
| `usage_ingest` | The usage queue, in batches of 10, with partial-batch failure reporting | Write one raw execution record per event. |
| `usage_aggregate` | Stream of the `prompt-executions` table, in batches of 100 with 3 retries and a dead-letter queue | Add each new record to the daily rollups. |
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

The authorizer resolves the function's calls to the Schema and Pipelines APIs through the service
identity `prompts-api`, whose permission ceiling is `schemas:read` and `pipelines:read`.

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
## HTTP API (25 routes, verified from decorators)

- **GET** (10): `/prompts`, `/prompts/<prompt_ref>`, `/prompts/<prompt_ref>/aliases`, `/prompts/<prompt_ref>/draft`, `/prompts/<prompt_ref>/executions`, `/prompts/<prompt_ref>/executions/<execution_id>`, `/prompts/<prompt_ref>/name-history`, `/prompts/<prompt_ref>/usage`, `/prompts/<prompt_ref>/versions`, `/prompts/<prompt_ref>/versions/<version>`
- **POST** (10): `/prompts`, `/prompts/<prompt_id>/draft/compile`, `/prompts/<prompt_id>/draft/validate`, `/prompts/<prompt_id>/duplicate`, `/prompts/<prompt_id>/restore`, `/prompts/<prompt_id>/versions`, `/prompts/<prompt_id>/versions/<version>/deprecate`, `/prompts/<prompt_ref>/bindings/validate`, `/prompts/<prompt_ref>/compile`, `/prompts/update-availability`
- **PUT** (2): `/prompts/<prompt_id>/aliases/<alias>`, `/prompts/<prompt_id>/draft`
- **PATCH** (1): `/prompts/<prompt_id>`
- **DELETE** (2): `/prompts/<prompt_id>`, `/prompts/<prompt_id>/aliases/<alias>`

## Events

Defined in `domain/events.py` (8): `PromptCreated`, `PromptUpdated`, `PromptArchived`, `PromptRestored`, `PromptVersionPublished`, `PromptVersionDeprecated`, `PromptAliasUpdated`, `PromptCompiled`.

No direct `publish_event(Class(...))` call was found.

> Emission also uses indirection (publish_event(variable)), so the confirmed-direct list is a **lower bound**; the full emitted set was not exhaustively traced.

## Worker directories with handler.py (3)

`name_history_relay`, `usage_aggregate`, `usage_ingest`

Trigger type (queue/stream/schedule/rule) is not inferred from the name; check the CDK event source.

## Python domain modules (13)

`compiler`, `errors`, `events`, `models`, `naming`, `renderer`, `segment_binding`, `segmentation`, `services`, `substitution`, `ulid`, `update_availability`, `validation`

## DynamoDB tables (declared in service stack)

`"prompt-executions"`, `"prompts"`, `self._executions_table.table_name`, `self._prompts_table.table_name`

## shared_utilities imports (AST)

`(root)`, `events`, `exceptions`, `health_route`, `models`, `name_history_relay`, `service_signing`, `service_urls`, `ulid`, `update_availability`
<!-- generated:facts:end -->
