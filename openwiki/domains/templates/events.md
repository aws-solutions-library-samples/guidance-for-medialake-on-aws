---
type: Domain Reference
title: Templates events
description: The events the Templates service publishes and consumes, and how they are delivered.
status: draft
owners:
- media-platform
sources:
- id: templates-events
  title: backend/src/templates/domain/events.py
  resource: ../../../backend/src/templates/domain/events.py
- id: templates-event-publisher
  title: backend/src/templates/infra/events.py
  resource: ../../../backend/src/templates/infra/events.py
- id: lineage-domain
  title: backend/src/templates/domain/lineage.py
  resource: ../../../backend/src/templates/domain/lineage.py
- id: lineage-worker
  title: backend/src/templates/workers/lineage_events/handler.py
  resource: ../../../backend/src/templates/workers/lineage_events/handler.py
- id: deprovision-worker
  title: backend/src/templates/workers/deprovision_tenant/handler.py
  resource: ../../../backend/src/templates/workers/deprovision_tenant/handler.py
- id: consumers
  title: contracts/consumers.json
  resource: ../../../contracts/consumers.json
- id: templates-constants
  title: infra/constants/_services/templates.py
  resource: ../../../infra/constants/_services/templates.py
- id: templates-stack
  title: infra/stacks/templates_service_stack.py
  resource: ../../../infra/stacks/templates_service_stack.py
---

# Templates events

## Overview

The Templates service publishes its events with source `media-lake.templates`. The shared publisher adds the
standard envelope (`event_id`, `timestamp`, `tenant_id`, `correlation_id` and `performed_by`), and detail keys are
snake_case. Publishing is fire and forget. The events are defined by the classes in
`backend/src/templates/domain/events.py`; only `TenantDataErased` also has a schema, in
`contracts/events/tenant-data-erased.schema.json`.

## Published events

| Event | Published when | Detail |
|---|---|---|
| `PackagePublished` | A package release is published or seeded. | `package_id`, `package_release_version`, `publication_state` (`published`) |
| `StandaloneResourcePublished` | A standalone resource release is published or seeded. | `standalone_resource_id`, `resource_version`, `kind` |
| `TenantDataErased` | The deprovision worker has erased a deleted tenant's partition. | `tenant_id`, `domain` (`templates`), `items_deleted`, `erasure_contract_version` |

`TemplatePublished` is defined with `template_id`, `version`, `tenant_id`, `domain` and `is_breaking`, but no
code publishes it. Publishing an internal template version emits no event. The constants for `ImportStarted`,
`ImportBindingsRequested`, `ImportCompleted`, `ImportPartialFailed`, `ImportFailed`, `ImportCancelled` and
`TemplateVersionDeprecated` name event types that have no class and no publisher.

## Consumed events

| Event | Source | Handler | Effect |
|---|---|---|---|
| `TenantDeletionRequested` | `media-lake.tenants` | `deprovision_tenant` | Erases the tenant's `template-imports` partition and publishes `TenantDataErased`. See the contract `openwiki/contracts/tenant-deletion-requested.md`. |
| `PipelineDeleted` | `media-lake.pipelines` | `lineage_events` | Marks the `pipelines` resource not live (`destination_removed`). Id field `pipeline_id`. |
| `NodeDeleted` | `media-lake.nodes` | `lineage_events` | Marks the `nodes` resource not live. Id field `node_id`. |
| `AgentDeleted` | `media-lake.agents` | `lineage_events` | Marks the `agents` resource not live. Id field `agent_id`. Schema `contracts/events/agent-deleted.schema.json`. |
| `SkillDeleted` | `media-lake.agents` | `lineage_events` | Marks the `skills` resource not live. Id field `skill_id`. Schema `contracts/events/skill-deleted.schema.json`. |
| `PromptArchived` | `media-lake.prompts` | `lineage_events` | Marks the `prompts` resource not live. Id field `prompt_id`. Schema `contracts/events/prompt-archived.schema.json`. |
| `PromptRestored` | `media-lake.prompts` | `lineage_events` | Marks the `prompts` resource live again (`destination_restored`). Schema `contracts/events/prompt-restored.schema.json`. |
| `BlockArchived` | `media-lake.schema` | `lineage_events` | Marks the `schemas` resource not live. Id field `block_id`. See the contract `openwiki/contracts/block-archived.md`. |
| `EntityViewArchived` | `media-lake.entities` | `lineage_events` | Marks the `entity-views` resource not live. Id field `entity_type_id`. See the contract `openwiki/contracts/entity-view-archived.md`. |

A schema import creates a block, so its runtime id is a block id. `BlockArchived` marks the whole block
archived. The version-level event does not count, because archiving one major of a block that has another
is routine and the block stays live. A prompt can be restored, and an entity view can be rolled back or
republished, so liveness does not only decrease; for an entity view only the archive removes it.

## Delivery

- **Lineage.** One EventBridge rule per source delivers directly to the `lineage_events` function, with 2 retry
  attempts and a dead-letter queue that retains messages for 14 days. The rule pattern is a cost control. The
  function applies its own table of source and detail type pairs and logs and ignores any pair outside it. The
  stack's source map and the domain table are compared by an infrastructure test.
- **Idempotency.** The function deduplicates on `detail.event_id`, falling back to the envelope id. A conditional
  write refuses a redelivery. An event for a resource without a lineage row is ignored.
- **Tenant erasure.** One rule delivers `TenantDeletionRequested` to the deprovision worker with 2 retry attempts and
  a 14-day dead-letter queue.
- **Registry.** `contracts/consumers.json` registers `agent-deleted` and `skill-deleted` for the lineage consumer.

## Related

- [Overview](overview.md)
- [Installations](installations.md)
- [Architecture](architecture.md)
