---
type: Integration
title: 'Integration: Lineage and metadata projection'
description: Node-run lifecycle events and their projections into execution, asset, entity, and lineage
  read models.
status: stable
generated:
  by: agent/kiro
  at: '2026-09-07T20:01:32+00:00'
verified:
- by: process:validate-okf
  at: '2026-09-02T00:00:00+00:00'
- by: process:okf-quality-audit
  at: '2026-09-06T21:36:00+00:00'
- by: process:okf-quality-audit
  at: '2026-09-07T20:01:32+00:00'
sources:
- id: layers-node-middleware-python-python-medialake-node-core-eve
  title: layers/node-middleware-python/python/medialake_node_core/events.py
  resource: ../../layers/node-middleware-python/python/medialake_node_core/events.py
- id: layers-node-middleware-python-python-medialake-node-core-ini
  title: layers/node-middleware-python/python/medialake_node_core/__init__.py
  resource: ../../layers/node-middleware-python/python/medialake_node_core/__init__.py
- id: layers-node-middleware-js-nodejs-node-middleware-node-run-ev
  title: layers/node-middleware-js/nodejs/node_middleware/node_run_events.ts
  resource: ../../layers/node-middleware-js/nodejs/node_middleware/node_run_events.ts
- id: layers-node-middleware-js-nodejs-node-middleware-index-ts
  title: layers/node-middleware-js/nodejs/node_middleware/index.ts
  resource: ../../layers/node-middleware-js/nodejs/node_middleware/index.ts
- id: backend-src-entities-workers-lineage-projector
  title: backend/src/entities/workers/lineage_projector
  resource: ../../backend/src/entities/workers/lineage_projector
- id: infra-stacks-entity-service-stack-py
  title: infra/stacks/entity_service_stack.py
  resource: ../../infra/stacks/entity_service_stack.py
- id: contracts-events
  title: contracts/events
  resource: ../../contracts/events
id: integration-lineage-events
owners:
- media-platform
resource_refs:
- eventbridge:media-lake
relationships:
- type: consumes
  target: node-run-started
  evidence: extracted
- type: consumes
  target: node-run-completed
  evidence: extracted
- type: consumes
  target: asset-metadata-updated
  evidence: extracted
- type: consumes
  target: entity-metadata-updated
  evidence: extracted
- type: consumes
  target: metadata-alias-updated
  evidence: extracted
- type: consumes
  target: representation-registered
  evidence: extracted
- type: relates_to
  target: domain-entities
  evidence: extracted
- type: relates_to
  target: domain-pipelines
  evidence: extracted
provenance:
  extracted:
  - Python middleware constructs and publishes NodeRunStarted/NodeRunCompleted; JS middleware calls publishNodeRunStarted/publishNodeRunCompleted
    around handler execution.
  - 'entities/workers/lineage_projector/handler.py dispatches exactly six detail types: NodeRunStarted,
    NodeRunCompleted, AssetMetadataUpdated, EntityMetadataUpdated, MetadataAliasUpdated and RepresentationRegistered.'
  - The metadata and representation events originate from their owning services, not generally from node
    middleware.
  - Other entities workers such as graph_sync also write graph projections, so lineage_projector is not
    the only graph writer in the service.
  inferred: []
---

# Integration: Lineage and metadata projection

## Node-run producers

Python and JavaScript node middleware emit `NodeRunStarted` before/around work and
`NodeRunCompleted` on terminal paths. This is visible in executable middleware/event publisher
code and JS tests—not inferred from registry notes.

## Metadata/representation producers

`AssetMetadataUpdated`, `MetadataAliasUpdated` and `RepresentationRegistered` are defined and
published from asset-owned paths; `EntityMetadataUpdated` is entity-owned. The node middleware
consumer registry entry does **not** mean middleware produces all of those event types.

## Projection consumer

`backend/src/entities/workers/lineage_projector/handler.py` maps these six detail types to explicit
projector functions. `infra/stacks/entity_service_stack.py` provides the EventBridge wiring. The
lineage projector is the consumer for this six-event lineage flow, but it is not the only code that
writes entity/graph projections; `graph_sync` and other entity workers have separate roles.

## Contract evidence

The six OKF contract documents are generated from enforceable JSON Schema keywords. Registry
entries in `contracts/consumers.json` are change-control declarations and should be corroborated
with the producer/consumer code and CDK rule as done here.

## Related

* consumes [Event contract: NodeRunStarted](../contracts/node-run-started.md)
* consumes [Event contract: NodeRunCompleted](../contracts/node-run-completed.md)
* consumes [Event contract: AssetMetadataUpdated](../contracts/asset-metadata-updated.md)
* consumes [Event contract: EntityMetadataUpdated](../contracts/entity-metadata-updated.md)
* consumes [Event contract: MetadataAliasUpdated](../contracts/metadata-alias-updated.md)
* consumes [Event contract: RepresentationRegistered](../contracts/representation-registered.md)
* relates to [Entities Domain](../domains/entities/overview.md)
* relates to [Pipelines Domain](../domains/pipelines/overview.md)
