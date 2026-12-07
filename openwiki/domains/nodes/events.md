---
type: Domain Reference
title: Nodes events
description: The events the Nodes service publishes, when each is published, how they are
  delivered, and which services consume them.
status: draft
owners:
- media-platform
sources:
- id: nodes-events
  title: backend/src/nodes/domain/events.py
  resource: ../../../backend/src/nodes/domain/events.py
- id: nodes-api-routes
  title: backend/src/nodes/api/routes
  resource: ../../../backend/src/nodes/api/routes
- id: nodes-seed-logic
  title: backend/src/nodes/workers/seed_catalog/logic.py
  resource: ../../../backend/src/nodes/workers/seed_catalog/logic.py
- id: shared-events
  title: layers/shared-utilities/python/shared_utilities/events.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/events.py
- id: pipelines-adopt-node-patch
  title: backend/src/pipelines/workers/adopt_node_patch/handler.py
  resource: ../../../backend/src/pipelines/workers/adopt_node_patch/handler.py
- id: templates-constants
  title: infra/constants/_services/templates.py
  resource: ../../../infra/constants/_services/templates.py
- id: consumers
  title: contracts/consumers.json
  resource: ../../../contracts/consumers.json
---

# Nodes events

## Overview

The Nodes service publishes its events with source `media-lake.nodes`. The event classes in
`backend/src/nodes/domain/events.py` define the payloads. None of these events has a schema under
`contracts/events/`, so the classes are the contract. The service consumes no events.

The source `media-lake.nodes` is shared with events that pipeline nodes publish at run time, such as
the node-run events (`openwiki/contracts/node-run-started.md`). Those events come from the node
middleware, not from this service.

## Published events

Every event carries the standard envelope that `publish_event` adds (event id, tenant id and
correlation id) together with the fields below. The `tenant_id` is the caller's tenant for API
writes and `SYSTEM` for events the seeder publishes.

| Event | Published when | Fields |
|---|---|---|
| `NodeCreated` | `POST /nodes` creates a node, or the seeder finds no existing definition for a manifest. | `node_id`, `version`, `category`, `version_written` |
| `NodeUpdated` | `PATCH /nodes/{nodeId}` or `POST /nodes/{nodeId}/versions` changes a node, or the seeder processes a manifest whose definition exists. | `node_id`, `version`, `category`, `version_written` |
| `NodeDeleted` | `DELETE /nodes/{nodeId}` deletes a node. | `node_id`, `category`, `force`, `deleted_versions`, `deleted_by` |
| `NodePresetCreated` | A preset is created, saved from an instance, or copied, or the seeder seeds a system preset. | `preset_id`, `node_id`, `origin`, `name` |
| `NodePresetUpdated` | A tenant preset is updated, overwritten or restored, or the seeder refreshes a system preset's pointer. | `preset_id`, `node_id`, `origin`, `revision` |
| `NodePresetVersionPublished` | A platform preset version is published. | `preset_id`, `node_id`, `origin`, `version` |
| `NodePresetDeprecated` | A system or platform preset is deprecated through `PATCH`. | `preset_id`, `node_id`, `origin` |
| `NodePresetDeleted` | A tenant preset is deleted. | `preset_id`, `node_id`, `origin` |
| `BlockCreated` | A tenant saves a block. | `block_id`, `origin`, `name`, `member_count` |
| `BlockDeleted` | A tenant block is deleted. | `block_id` |

Notes:

- `version_written` is `false` when the seeder re-announces a version whose row already existed, and
  `true` otherwise.
- `NodeUpdated` from `PATCH /nodes/{nodeId}` carries an empty `version`.
- `NodeUpdated` from `POST /nodes/{nodeId}/versions` is published even when the request sets
  `promote` to `false`.
- A system preset seeded by the seeder publishes `NodePresetCreated` with `name` set to the preset
  id.
- The service publishes no event for a block update, and none for a node deprecation. The class
  `NodeDeprecated` is defined and is not published by any code path.

## Delivery

- **After the write.** Each route publishes after its write succeeds. The service has no outbox, so
  an event is lost when the publish fails or when the event bus name is unset. `publish_event`
  returns `None` in both cases and raises no error, so the request still succeeds.
- **Logging.** Preset routes and the seeder publish through wrappers that log a failed or suppressed
  publication. Block routes log only a publication that raises. The node routes call `publish_event`
  directly and log nothing when it returns `None`.
- **Unset bus.** With no `EVENT_BUS_NAME`, nothing is published.

## Consumers

| Consumer | Events | Behaviour |
|---|---|---|
| [Pipelines](../pipelines/overview.md) | `NodeCreated`, `NodeUpdated` | A rule sends both to the patch-adoption queue. The adoption worker skips an event whose `version_written` is `false`. For each remaining event it adopts the new patch into every deployed pipeline that allows it, and redeploys. Minor and major versions only surface as an available update. |
| [Templates](../templates/overview.md) | `NodeDeleted` | A rule for source `media-lake.nodes` sends this event to the lineage worker, which tracks whether the nodes a template uses still exist. |

## Related

- [Overview](overview.md)
- [Catalog](catalog.md)
- [Presets](presets.md)
- [Blocks](blocks.md)
- [Seeding](seeding.md)
- [Event-driven architecture](../../concepts/event-driven-architecture.md)
