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
The detail-type is the event name in Pascal case, and the detail keys are in snake case. The
envelope that the shared publisher adds to every event carries `event_id`, `timestamp`,
`correlation_id` and `performed_by`, taken from the request context. Every event also names its
tenant in `tenant_id`.

Where an event has a schema, the schema in `contracts/events/` is the contract, and its page under
`openwiki/contracts/` documents it. The other events are described by their classes in
`backend/src/prompts/domain/events.py`.

## Published events

| Event | Published when | Detail fields beyond the envelope | Contract |
|---|---|---|---|
| `PromptCreated` | A prompt is created, including a duplicate. | `prompt_id`, `name`, `category`, `team_id`, `created_by` | None. |
| `PromptUpdated` | The name, description or tags change. | `prompt_id`, `updated_fields`, `updated_by` | None. |
| `PromptArchived` | A prompt moves to `archived`. Archiving an archived prompt publishes nothing. | `prompt_id`, `team_id`, `archived_by` | `prompt-archived` |
| `PromptRestored` | An archived prompt is restored. Restoring any other prompt publishes nothing. | `prompt_id`, `restored_by` | `prompt-restored` |
| `PromptVersionPublished` | A draft is published as a version. | `prompt_id`, `version`, `name`, `content_digest`, `category`, `input_modalities`, `output_modalities`, `capability_requirements`, `pass_count`, `published_by` | `prompt-version-published` |
| `PromptVersionDeprecated` | A version is deprecated. | `prompt_id`, `version`, `deprecated_by` | `prompt-version-deprecated` |
| `PromptAliasUpdated` | An alias is set or deleted. | `prompt_id`, `alias`, `previous_version`, `new_version`, `performed_by` | None. |
| `PromptCompiled` | A published version is compiled. A draft preview publishes nothing. | `prompt_id`, `version`, `alias`, `estimated_tokens`, `redacted_slot_count`, `requested_by` | None. |
| `ResourceRenamed` | A name revision row is written, including revision 1 at creation. | `revision` | `resource-renamed` |

The contract names refer to `contracts/events/<name>.schema.json` and to the page
`openwiki/contracts/<name>.md`.

Notes on the detail:

- `PromptVersionPublished` carries the derived capability requirements and the modalities, so a
  consumer can reason about what the version needs without calling the service. `content_digest`
  is the SHA-256 digest of the version's content; see [versions](versions.md).
- `PromptAliasUpdated` has a `new_version` of null for a delete and a `previous_version` of null
  for an alias that did not exist. It is an audit event and does not invalidate any cache.
- `PromptCompiled` is the usage-attribution signal on the prompt side of the boundary. The Models
  service publishes `ModelInvoked` with the same prompt identifier, so the two can be joined.
- `ResourceRenamed` follows the provenance contract. The service writes name revisions only, so it
  never causes `ResourceDeleted`.

## Delivery

- **Domain events are published after the write.** The service calls the shared publisher once the
  repository operation has succeeded. A failure to publish, whether a transport error or an entry
  that the bus rejects, is logged, counted on the `PublishFailed` metric and never raised. The
  request still succeeds. The service has no outbox, so a failed publish is not retried.
- **Name revisions are announced from the stream.** A dedicated worker, `name_history_relay`,
  reads the stream of the `prompts` table, filtered to inserts of `NAMEREV#` and `TOMBSTONE#` rows.
  It sends each row as an event with the deterministic identifier
  `namerev:prompt:{promptId}:{revision}`, so a redelivery is recognisable. A rename that committed
  is therefore always announced, even when the request handler failed after the write.
- The relay reads batches of 50 and reports a failure per record. It retries a failing batch 5
  times, splitting the batch to isolate the failing record, and then sends it to a dead-letter queue
  with an alarm.

## Consumed events

| Event | Source | Handled by | Effect |
|---|---|---|---|
| `PromptExecuted` | `media-lake.pipelines` | `usage_ingest`, through the usage queue | Stores an execution record. |
| `ModelInvoked` | `media-lake.models` | `usage_ingest`, through the usage queue | Stores an execution record, when the detail has a prompt identifier. |

The two inbound events are not registered as contracts of this service. The rules, the queue and the
worker are described in [usage](usage.md). The worker reads `tenant_id`, the prompt identifier, the
execution identifier, the usage figures and the other keys listed there, in both snake case and
camel case, and ignores any other key.

## Consumers of published events

`contracts/consumers.json` registers one consumer of this service's events: the Agents service
projection of prompt versions. It reads `PromptVersionPublished`, `PromptVersionDeprecated`,
`PromptArchived` and `PromptRestored`. It deduplicates on `event_id`, reads `tenant_id`,
`prompt_id`, `version`, `name`, `content_digest`, `category` and the timestamp, and ignores unknown
fields. At agent and skill publish, the Agents service copies the selected version's content and
checks it against the digest.

No consumer is registered for `PromptCreated`, `PromptUpdated`, `PromptAliasUpdated` or
`PromptCompiled`.

## Related

- [Overview](overview.md)
- [Versions](versions.md)
- [Usage](usage.md)
- [Catalog](catalog.md)
- [Architecture](architecture.md)
- [Event-driven architecture](../../concepts/event-driven-architecture.md)
- [Provenance](../../concepts/provenance.md)
- [Agents](../agents/overview.md)
