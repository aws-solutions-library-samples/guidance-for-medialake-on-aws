---
type: Domain Overview
id: domain-prompts
title: Prompts
description: The Prompts service stores versioned prompt templates, compiles a published version into a provider-neutral request, and records how each prompt is used.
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

The Prompts service is the system of record for prompt templates in Media Lake. An author edits a
prompt as a draft, publishes it as an immutable numbered version, and points named aliases at
versions. Callers compile a published version with slot values into a provider-neutral
intermediate representation (IR) that the Models service turns into a model request. The service
also records every prompt execution that the Pipelines and Models services report, and answers
usage queries from daily rollups.

## Responsibilities

The service owns:

- the prompt catalog: identity, display name, slug, tags, ownership, lifecycle status, archive
  and restore;
- the mutable draft of each prompt, with an optimistic lock and a validation report;
- immutable versions, their deprecation, and the aliases that point at them;
- publish-time checks: template syntax, structural substitution, derived capability requirements,
  the binding gate, the cost gate and schema resolution;
- compilation of a version or a draft into the IR, together with the output contract, tool
  definitions and unresolved bindings;
- validation of a consumer's slot names against a prompt, before the consumer runs;
- the display-name timeline of each prompt;
- the raw execution records and daily usage rollups of each prompt;
- the answer to whether a pinned prompt version is behind the latest published version.

It does not own:

| Concern | Owner |
|---|---|
| Choosing a model, translating the IR into a provider request, calling the model, and the capability and integration gates | [Models](../models/overview.md) |
| Workflow nodes that bind a prompt, and the lookup of pipelines that bind one | [Pipelines](../pipelines/overview.md) |
| Schema blocks that an output contract or a segment pins | [Schema](../schema/overview.md) |
| Copies of prompt versions made when an agent or skill is published | [Agents](../agents/overview.md) |
| Rebinding of `{{ref:...}}` placeholders when a template package is imported | [Templates](../templates/overview.md) |

## Key concepts

| Term | Meaning |
|---|---|
| Prompt | A catalog item with an identifier (a ULID), a display name, a slug and a lifecycle status. |
| Slug | The stable human-readable reference of a prompt, unique per tenant. A route that reads a prompt accepts the identifier or the slug. |
| Draft | The one mutable working copy of a prompt's content. |
| Version | An immutable, numbered snapshot of a draft, made at publish. |
| Alias | A named pointer from a prompt to a version number. The `latest` alias is maintained by the service. |
| Segment | One ordered piece of a prompt, with a role, a content type and a body. |
| Slot | A render-time value that a segment body references as `{{slot_name}}`. |
| Template variable | A structural substitution that rewrites a field of the prompt at publish. It is separate from slots. |
| Output contract | The schema, or the set of segment definitions, that the model's answer must follow. |
| Segment definition | One independent extraction request of a video-analysis contract. Each definition costs one full pass over the media. |
| Compile | Resolve an alias or version, render its segments with slot values, and return the IR. |
| IR | The provider-neutral result of rendering: role-tagged messages made of typed parts. |
| Gate | A publish-time check that refuses a version: the binding gate and the cost gate. |
| Execution | One recorded use of a prompt, reported by the Pipelines or Models service. |
| Rollup | A per-day counter item that aggregates executions. |

## Architecture

```mermaid
flowchart LR
    users[Editors and assistants] --> gw[API Gateway]
    pipelines[Pipelines] --> gw
    models[Models] --> gw
    gw --> api[Prompts API function]
    api --> ptable[(prompts table)]
    api --> etable[(prompt-executions table)]
    api --> peers[Schema and Pipelines APIs]
    api --> bus{{Event bus}}
    bus --> uq[[usage queue]]
    uq --> ingest[usage_ingest]
    ingest --> etable
    etable -- stream --> agg[usage_aggregate]
    agg --> etable
    ptable -- stream --> relay[name_history_relay]
    relay --> bus
```

The diagram shows the callers of the single API function, the two tables, the usage pipeline that
turns reported executions into rollups, and the relay that announces name changes.

One Lambda function serves every route under `/prompts`. Three workers handle the usage pipeline
and the name-history announcements. See [architecture](architecture.md).

## Data model

The service stores two kinds of records, in two DynamoDB tables.

- The `prompts` table holds, per tenant, each prompt's catalog item, its draft, its versions, a
  name marker, a slug marker and its name-history rows. All of them share the partition key
  `TENANT#{tenantId}`.
- The `prompt-executions` table holds each execution record and the per-prompt and per-tenant
  daily rollups.

```mermaid
erDiagram
    PROMPT ||--|| DRAFT : "has one"
    PROMPT ||--o{ VERSION : "is published as"
    PROMPT ||--|| NAME_MARKER : "reserves"
    PROMPT ||--|| SLUG_MARKER : "is referenced by"
    PROMPT ||--|{ NAME_REVISION : "records names in"
    PROMPT ||--o{ EXECUTION : "is used by"
    PROMPT ||--o{ DAILY_ROLLUP : "is summed in"
    PROMPT {
        string partition_key PK "TENANT#{tenantId}"
        string sort_key "PROMPT#{promptId}"
        string name
        string slug
        string status
        int latest_published_version
        map aliases
    }
    DRAFT {
        string partition_key PK "TENANT#{tenantId}"
        string sort_key "PROMPT#{promptId}#DRAFT"
        int base_version
        string updated_at
    }
    VERSION {
        string partition_key PK "TENANT#{tenantId}"
        string sort_key "PROMPT#{promptId}#VERSION#{n}"
        string status
        string released_at
    }
    NAME_MARKER {
        string partition_key PK "TENANT#{tenantId}"
        string sort_key "PROMPTNAME#{normalizedName}"
    }
    SLUG_MARKER {
        string partition_key PK "TENANT#{tenantId}"
        string sort_key "PROMPTSLUG#{slug}"
    }
    NAME_REVISION {
        string partition_key PK "TENANT#{tenantId}"
        string sort_key "NAMEREV#prompt#{promptId}#{revision}"
    }
    EXECUTION {
        string partition_key PK "TENANT#{tenantId}#PROMPT#{promptId}"
        string sort_key "EXEC#{executedAt}#{executionId}"
        int ttl
    }
    DAILY_ROLLUP {
        string partition_key PK "TENANT#{tenantId}#PROMPT#{promptId}"
        string sort_key "USAGE#DAY#{date}"
        int ttl
    }
```

The diagram shows that a prompt owns one draft, any number of versions, two uniqueness markers
and a name timeline in the `prompts` table, and that executions and rollups sit in a separate
table under the prompt's key.

Storage details:

- **Prompt item.** `PROMPT#{promptId}` holds the catalog fields and a denormalized copy of the
  latest published version's category, modalities and capability requirements. It is also indexed
  on `GSI1` under `TENANT#{tenantId}#PROMPTS`, which the list route queries.
- **Draft and versions.** Both carry the full content: segments, slots, template variables, the
  output contract, the invocation context and a metadata bag. A version also records the name and
  slug the prompt had when it was published.
- **Markers.** The name marker is the lower-cased name with whitespace collapsed, so two names
  that differ only in case or spacing collide. The slug marker maps a slug to a prompt.
- **Name revisions.** One row per display name, with the revision number padded to six digits in
  the sort key, written in the same transaction as the create or rename. A stream relay announces
  each row. See [catalog](catalog.md).
- **Executions.** A raw record expires after 90 days. A daily rollup expires after 400 days.
  See [usage](usage.md).
- **Retention.** The `prompts` table has no time-to-live attribute, and no worker deletes an
  archived prompt. An archived prompt keeps its items and its name and slug markers.

The `prompts` table has a stream that feeds the name-history relay. The `prompt-executions` table
has a stream that feeds the rollup worker. Both tables use point-in-time recovery and AWS-managed
encryption, which are the defaults of the shared table construct. The Agents service reads
published versions through the API and keeps its own copy; the Pipelines and Models services read
prompts through the API only.

## Interfaces

| Interface | Reference |
|---|---|
| HTTP API, `/prompts` | [API](api.md) |
| Events published and consumed | [Events](events.md) |
| Error codes | The error tables in each topic page |
| Permissions | `backend/src/auth/custom_authorizer/route_permissions.py` |

The routes require these permissions. The authorizer enforces them, and each handler checks the
same permission again.

| Permission | Routes |
|---|---|
| `prompts:read` | List, read by reference, versions, aliases, draft read, name history, usage, executions, update availability, binding validation. |
| `prompts:create` | Create and duplicate. |
| `prompts:update` | Metadata update, draft save, draft validate and draft compile. |
| `prompts:delete` | Archive and restore. |
| `prompts:publish` | Publish a version, deprecate a version, set and delete an alias. |
| `prompts:execute` | Compile a published version. |

The route `GET` `/prompts/health` requires `platform.observability:read`. It is served by the same
function and reports a probe of the `prompts` table.

A handler's own check lets an administrator through. It also passes when the request context
carries no permission claims, because the authorizer has already decided.

## Configuration

| Setting | Where | Default | Effect |
|---|---|---|---|
| `MAX_PROMPT_PASS_COUNT` | Environment of the API function | 6 | The cost-gate threshold: the highest `passCount` an output contract may request at publish. A value that is not a positive integer falls back to 6. |
| `PROMPTS_TABLE_NAME` | Environment of the API function | None | The prompts table. The function fails at start without it. |
| `PROMPT_EXECUTIONS_TABLE_NAME` | Environment of the API function and both usage workers | Empty | The executions table. |
| `PLATFORM_API_BASE_URL` | Environment of the API function | None | The shared API Gateway endpoint that the Schema and Pipelines calls use. |

The service reads no block of the deployment configuration file. The pass-count threshold is set
by the deployment code (`PromptsService.MAX_PASS_COUNT` in
`infra/constants/_services/prompts.py`), not by a configuration key.

## Dependencies

| Calls | For |
|---|---|
| Schema API | Resolve a pinned schema block major and a block's described fields. See [output contracts](output-contracts.md). |
| Pipelines API | List the pipelines that bind a prompt, before an archive. See [catalog](catalog.md). |
| DynamoDB | The two tables. |
| EventBridge | Publish domain events and name-history events. |
| SQS | The usage queue and its dead-letter queue. |

| Called by | For |
|---|---|
| The web application and assistants | Catalog, draft, version, alias, usage and execution operations. |
| Models | Compile a published version. |
| Pipelines | Validate a node's slot names, at pipeline create and update. |
| Agents | Read a published version when an agent or skill is published. |
| Templates | Create prompts, save drafts and publish versions during import. |

The service calls the Schema and Pipelines APIs over the shared API Gateway with an IAM-signed
request. Each request carries `X-Source-Service: prompts-api` and the tenant in `X-Tenant-ID`. The
authorizer maps that identity to the permissions `schemas:read` and `pipelines:read`.

## Security and tenancy

- Every key in the `prompts` and `prompt-executions` tables starts with the tenant. Every
  repository operation is built from the tenant of the request, and the usage workers take the
  tenant from each record.
- A compile call must carry a tenant. A request that resolves to an empty tenant or to `system`
  is refused with an unauthorized error.
- A prompt whose owner is `system` cannot be published, have its draft edited, be renamed or
  archived, or have an alias set or deleted. Each is refused with `PROMPTS-013`. Version
  deprecation is not checked.
- Slots can declare a PII policy. A `reject` slot refuses a value that looks like personal data,
  and a `redact` slot replaces the matching text. See [compile](compile.md).
- A stored execution record keeps the compiled prompt as sent, after redaction and with
  presigned query strings removed by the Models service. Reading it needs `prompts:read`.
- The archive check runs as the `prompts-api` service principal and not on behalf of the user,
  so a user without `pipelines:read` can still archive a prompt that no pipeline binds.
- The API function can invoke only the Schema routes under `/schemas/` and the Pipelines route
  `/pipelines/prompt-references/` on the shared gateway, and publish to the application event
  bus.

## Limits

| Limit | Value | Reference |
|---|---|---|
| Prompts per tenant, archived prompts excluded | 1,000 | [Catalog](catalog.md) |
| Versions per prompt | 100 | [Versions](versions.md) |
| Aliases per prompt, including `latest` | 10 | [Versions](versions.md) |
| Segments per prompt | 100 | [Authoring](authoring.md) |
| Slots per prompt | 50 | [Authoring](authoring.md) |
| Template variables per prompt | 50 | [Authoring](authoring.md) |
| Characters in one segment body | 100,000 | [Authoring](authoring.md) |
| Characters in all segment bodies | 500,000 | [Authoring](authoring.md) |
| Segment definitions per contract | 20 | [Output contracts](output-contracts.md) |
| `#each` iterations in one render | 1,000,000 | [Compile](compile.md) |
| Serialized output of one render | 4 MiB | [Compile](compile.md) |
| History turns in one compile request | 200 | [Compile](compile.md) |
| Restore window of an archived prompt | 90 days | [Catalog](catalog.md) |
| Retention of a raw execution record | 90 days | [Usage](usage.md) |
| Retention of a daily rollup | 400 days | [Usage](usage.md) |

## Operations

- The usage queue, the usage-rollup stream mapping and the name-history relay stream mapping each
  have a dead-letter queue with a depth alarm, created by the managed queue constructs.
- Both tables use the `DESTROY` removal policy, so deleting the stack deletes the prompts, versions
  and execution history. Point-in-time recovery does not survive stack deletion.
- A usage message is received at most 3 times before it moves to the dead-letter queue.
- The `GET` `/prompts/health` route probes the `prompts` table and reports what it checked. It is
  meant for the post-deploy check and for an operator, not for polling.
- A failed event publish is logged and counted by the shared publisher, and never fails the
  request. The service has no outbox, so a failed publish is not retried; see
  [events](events.md).
- For platform-wide procedures see `openwiki/runbooks/runbook-operations.md`.

## Related

- [Catalog](catalog.md)
- [Authoring](authoring.md)
- [Output contracts](output-contracts.md)
- [Versions](versions.md)
- [Compile](compile.md)
- [Usage](usage.md)
- [Events](events.md)
- [Architecture](architecture.md)
- [API](api.md)
- [Models](../models/overview.md)
- [Pipelines](../pipelines/overview.md)
- [Schema](../schema/overview.md)
- [Agents](../agents/overview.md)
- [Domain layering](../../concepts/domain-layering.md)
- [API runtime](../../concepts/api-runtime.md)
- [Provenance](../../concepts/provenance.md)
