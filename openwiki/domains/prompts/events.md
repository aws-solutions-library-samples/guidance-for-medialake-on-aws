---
type: Domain Reference
title: Prompts events
description: The events the Prompts service publishes and consumes, how they are delivered, and which contracts describe them.
status: draft
owners:
- media-platform
sources:
- id: prompts-events
  title: backend/src/prompts/domain/events.py
  resource: ../../../backend/src/prompts/domain/events.py
- id: prompts-services
  title: backend/src/prompts/domain/services.py
  resource: ../../../backend/src/prompts/domain/services.py
- id: prompts-usage-ingest-logic
  title: backend/src/prompts/workers/usage_ingest/logic.py
  resource: ../../../backend/src/prompts/workers/usage_ingest/logic.py
- id: prompts-outbox-sweep
  title: backend/src/prompts/workers/outbox_sweep/handler.py
  resource: ../../../backend/src/prompts/workers/outbox_sweep/handler.py
- id: prompts-name-history-relay
  title: backend/src/prompts/workers/name_history_relay/handler.py
  resource: ../../../backend/src/prompts/workers/name_history_relay/handler.py
- id: shared-name-history
  title: layers/shared-utilities/python/shared_utilities/name_history.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/name_history.py
- id: shared-events
  title: layers/shared-utilities/python/shared_utilities/events.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/events.py
- id: prompts-construct
  title: infra/constructs/domain/prompts_service.py
  resource: ../../../infra/constructs/domain/prompts_service.py
- id: consumers
  title: contracts/consumers.json
  resource: ../../../contracts/consumers.json
---

# Prompts events

## Overview

The service publishes its events on the application event bus with the source `media-lake.prompts`.
The detail-type is the event name in Pascal case and the detail keys are in snake case. The shared
publisher adds `event_id`, `timestamp`, `correlation_id` and `performed_by`. Every event names its
tenant in `tenant_id`. Where a schema exists, `contracts/events/<name>.schema.json` is the contract.

## Published events

| Event | Published when | Detail fields beyond the envelope | Contract |
|---|---|---|---|
| `PromptCreated` | A prompt is created, including a duplicate. | `prompt_id`, `name`, `prompt_type`, `team_id`, `created_by` | `prompt-created` |
| `PromptUpdated` | The name, description or tags change. | `prompt_id`, `updated_fields`, `updated_by` | `prompt-updated` |
| `PromptArchived` | A prompt is archived. It is not resolvable and refuses writes until restored. | `prompt_id`, `team_id`, `archived_by` | `prompt-archived` |
| `PromptRestored` | An archived prompt is restored. | `prompt_id`, `restored_by` | `prompt-restored` |
| `PromptVersionPublished` | A draft is published. | `prompt_id`, `version`, `bump`, `prompt_type`, `produces`, `input_modalities`, `pass_count`, `published_by`, `name`, `content_digest`, `source_template_version` | `prompt-version-published` |
| `PromptLabelMoved` | A label is created, moved or deleted (`new_version` is null on delete). | `prompt_id`, `label`, `previous_version`, `new_version`, `performed_by` | `prompt-label-moved` |
| `PromptCompiled` | A published version is compiled. A draft preview publishes nothing. | `prompt_id`, `version`, `label`, `estimated_tokens`, `requested_by` | None. |
| `ResourceRenamed` | A name revision row is written. | `revision` | `resource-renamed` |

`version` is semantic and `bump` says which part moved. `content_digest` is a SHA-256 over the
version's canonical content; the Templates lineage worker compares it with the release it imported.

## Delivery

- **Domain events go through a transactional outbox.** The write and its event row commit together.
  The service publishes the row and clears it; the `outbox_sweep` worker republishes any row left
  behind. A repeat carries the recorded `event_id`, so consumers deduplicate on it.
- **Name revisions are announced from the stream** by `name_history_relay`, with the deterministic
  identifier `namerev:prompt:{promptId}:{revision}`.

## Consumed events

| Event | Source | Handled by | Effect |
|---|---|---|---|
| `PromptExecuted` | `media-lake.pipelines` | `usage_ingest` | Stores an execution record. |
| `ModelInvoked` | `media-lake.models` | `usage_ingest` | Stores an execution record when the detail names a prompt. |
| `PipelinePromptBindingsChanged` | `media-lake.pipelines` | `bindings_projection` | Keeps the prompt's binding rows in step with its pipelines. |

## Consumers of published events

The Templates lineage worker reads `PromptArchived`, `PromptRestored` and `PromptVersionPublished`
to mark an imported prompt's lineage. See `contracts/consumers.json`. The Agents service does not
project prompt versions: agents read a prompt at run time through the Prompts API.

## Related

- [Overview](overview.md)
- [Versions](versions.md)
- [Usage](usage.md)
- [Catalog](catalog.md)
- [Architecture](architecture.md)
- [Event-driven architecture](../../concepts/event-driven-architecture.md)
- [Provenance](../../concepts/provenance.md)
