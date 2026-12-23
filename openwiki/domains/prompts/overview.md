---
type: Domain Overview
id: domain-prompts
title: Prompts
description: The Prompts service stores versioned prompt templates with typed variables, compiles a published version into a provider-neutral request, and records how each prompt is used.
status: draft
owners:
- media-platform
resource_refs:
- domain-layer:domain-prompts
sources:
- id: backend-src-prompts
  title: backend/src/prompts
  resource: ../../../backend/src/prompts
- id: prompts-services
  title: backend/src/prompts/domain/services.py
  resource: ../../../backend/src/prompts/domain/services.py
- id: prompts-validation
  title: backend/src/prompts/domain/validation.py
  resource: ../../../backend/src/prompts/domain/validation.py
- id: prompts-repositories
  title: backend/src/prompts/infra/repositories.py
  resource: ../../../backend/src/prompts/infra/repositories.py
- id: prompts-stack
  title: infra/stacks/prompts_service_stack.py
  resource: ../../../infra/stacks/prompts_service_stack.py
- id: prompts-construct
  title: infra/constructs/domain/prompts_service.py
  resource: ../../../infra/constructs/domain/prompts_service.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
- id: prompts-constants
  title: infra/constants/_services/prompts.py
  resource: ../../../infra/constants/_services/prompts.py
---

# Prompts

## Purpose

The Prompts service is the system of record for prompts in Media Lake. An author edits a prompt as a
draft, publishes it as an immutable **semantic** version, and points labels such as `production` at
versions. A prompt is one template body with typed variables (text, numbers, lists, images, video,
audio, voices and characters), or a set of segmentation definitions. Callers compile a version with
variable values into a provider-neutral intermediate representation (IR) that the Models service
turns into a model request. The service also records every execution that the Pipelines and Models
services report, and answers usage queries from daily rollups.

## Responsibilities

The service owns:

- the prompt catalog: identity, name, slug, tags, ownership, lifecycle status, archive and restore;
- the mutable draft of each prompt, with an optimistic lock and a validation report;
- immutable semantic versions, whose number is computed from the prompt signature, and the labels
  that point at them;
- publish-time checks: template syntax, variable detection, derived `needs`, the output schema, the
  cost gate and Schema resolution;
- compilation of a version, a draft or inline content into the IR, with the output and settings;
- the binding rows that record which pipeline nodes use a prompt, read by archive and label delete;
- execution records, daily usage rollups and the events listed in [events](events.md).

It does not choose a model, translate the IR to a provider payload, or call a model. Those belong to
the Models service. It does not project prompts into the Agents service: agents and the chat
assistant read and apply prompts at run time through the Prompts API.

## Key concepts

| Term | Meaning |
|---|---|
| Prompt | A catalog item with an identifier (a ULID), a name, a slug and a lifecycle status. |
| Prompt type | `standard` (one body) or `segmentation` (definitions). Fixed at creation. |
| Variable | A typed input detected from the body and declared with its type and constraints. |
| Draft | The one mutable working copy of a prompt's content. |
| Version | An immutable snapshot made at publish, numbered `MAJOR.MINOR.PATCH`. |
| Bump | The part of the number that moved, computed from the signature diff. The author may raise it, never lower it. |
| Label | A named pointer from a prompt to a version. `latest` is maintained by publish. |
| Reference | A prompt plus at most one of an exact version, a label or a major range. |
| Signature | The part of the content a caller depends on: variables, `produces`, type, output schema, definitions. |
| Compile | Resolve a reference, render it with variable values, and return the IR. |
| IR | The provider-neutral result of rendering: role-tagged messages made of text and media parts. |
| Needs | What a prompt asks of a model (vision, video, audio input, JSON output, media counts), derived. |
| Binding | The record that a pipeline node uses a prompt. |
| Execution | One recorded use of a prompt, reported by the Pipelines or Models service, or by an Apply. |

## Architecture

```mermaid
flowchart LR
    users[Editors, chat and agents] --> gw[API Gateway]
    pipelines[Pipelines] --> gw
    models[Models] --> gw
    gw --> api[Prompts API function]
    api --> ptable[(prompts table)]
    api --> etable[(prompt-executions table)]
    api --> payload[(runtime-data bucket, prompts/)]
    api --> schema[Schema API]
    api --> bus{{Event bus}}
    bus --> uq[[usage queue]]
    uq --> ingest[usage_ingest]
    ingest --> etable
    etable -- stream --> agg[usage_aggregate]
    ptable -- stream --> relay[name_history_relay]
    relay --> bus
```

One Lambda function serves every route under `/prompts`. Workers handle the usage pipeline, the
binding projection, name-history announcements, the outbox sweep and the daily purge of archived
prompts. See [architecture](architecture.md).

## Data model

Two DynamoDB tables. The `prompts` table holds, per tenant, the prompt item, the draft, one row per
version (sorted so key order is semver order), binding rows, name and slug markers and name revisions.
The `prompt-executions` table holds raw execution records and daily rollups. A payload too large for
an item (over 256 KB) is written to the runtime-data bucket (the one that also holds model and pipeline step outputs)
under `prompts/{tenant}/{promptId}/{executionId}.json` and the record keeps the pointer. The bucket's
lifecycle rule on `prompts/` expires the object with the record (`invocations_warm_total_days`).
The Prompts API may read and write that prefix, the ingest worker and the Models service may write
it, and a per-pipeline role is denied it.

## Interfaces

The routes are in [API](api.md). Permissions: `prompts:read`, `prompts:create`, `prompts:update`,
`prompts:delete`, `prompts:publish` and `prompts:execute` (compile and Apply).

## Configuration

Retention comes from the platform cost-retention settings: raw executions and their payloads keep
`invocations_warm_total_days`, rollups keep `prompt_usage_rollup_days`. Reference-library feature
flags and the cost-confirmation threshold are read from the tenant policy in the Config service.

## Dependencies

| Service | Use |
|---|---|
| Schema | Resolve and expand a Schema block named by an output schema or a definition. |
| Config | Tenant policy: library flags and cost confirmation. |
| Models | Calls compile and reports `ModelInvoked`. |
| Pipelines | Calls bindings validate on save; reports `PromptExecuted` and binding changes. |

## Security and tenancy

Every item is keyed by tenant. A service call must name its tenant, and a draft compile also needs a
person: the Models service forwards the caller's identity so the Prompts service checks that person's
permission. System-owned prompts are read-only (`PROMPTS-013`).

## Limits

See the Limits tables in [authoring](authoring.md), [versions](versions.md), [compile](compile.md)
and [usage](usage.md). A tenant holds at most 1,000 prompts and a prompt at most 1,000 versions.

## Operations

Dead-letter queues with depth alarms guard the usage queue, the bindings queue, the aggregate stream
and the relay stream. A daily purge removes archived prompts past their 90-day restore window.

## Related

- [Authoring](authoring.md)
- [Versions](versions.md)
- [Compile](compile.md)
- [Output contracts](output-contracts.md)
- [Catalog](catalog.md)
- [Usage](usage.md)
- [Events](events.md)
- [Architecture](architecture.md)
- [API](api.md)
