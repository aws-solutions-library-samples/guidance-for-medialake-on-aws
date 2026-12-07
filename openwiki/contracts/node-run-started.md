---
type: Event Contract
title: 'Event contract: NodeRunStarted'
description: Emitted by the node middleware when a middleware-wrapped node invocation begins.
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
- id: contracts-events-node-run-started-schema-json
  title: contracts/events/node-run-started.schema.json
  resource: ../../contracts/events/node-run-started.schema.json
id: node-run-started
owners:
- media-platform
relationships:
- type: relates_to
  target: contracts/consumers.json
  evidence: extracted
  note: 'Registry entries: node-middleware-python, node-middleware-js, entities-projector'
provenance:
  extracted:
  - 'JSON Schema draft: https://json-schema.org/draft/2020-12/schema; schema id: https://example.com/contracts/events/node-run-started.schema.json.'
  - 'Enforced constants: detail-type=NodeRunStarted, source=media-lake.pipelines.'
  - 'Required detail fields (8): tenant_id, node_run_id, node_instance_id, pipeline_run_id, node_id, node_version,
    pipeline, started_at.'
  - 'Registry entries in contracts/consumers.json: node-middleware-python, node-middleware-js, entities-projector.'
  inferred: []
---

# Event contract: `node-run-started`

- **Schema:** `contracts/events/node-run-started.schema.json`
- **JSON Schema dialect:** `https://json-schema.org/draft/2020-12/schema`
- **Schema ID:** `https://example.com/contracts/events/node-run-started.schema.json`
- **detail-type const:** `NodeRunStarted`
- **source const:** `media-lake.pipelines`
- **Required envelope fields:** `detail-type`, `source`, `detail`
- **Required detail fields (8):** `tenant_id`, `node_run_id`, `node_instance_id`, `pipeline_run_id`, `node_id`, `node_version`, `pipeline`, `started_at`
- **Optional declared detail fields (10):** `iteration_key`, `parent_node_run_id`, `execution_mode`, `step_name`, `attempt`, `retry_count`, `log_group`, `log_stream`, `lambda_request_id`, `correlation_id`

The schema does not explicitly forbid unknown envelope fields. The detail schema does not explicitly forbid unknown detail fields.

## Registry entries

`node-middleware-python`, `node-middleware-js`, `entities-projector`

These are declarations in `contracts/consumers.json`; this document does not infer runtime deployment from the registry alone.

## Related

* governed by [Service Communication and Event-Driven Architecture](../concepts/event-driven-architecture.md)
* consumed by [Node Middleware](../concepts/node-middleware.md) (registered in contracts/consumers.json)

<!-- generated:examples:begin -->
## Examples

Schema-valid minimal EventBridge envelope synthesized from `contracts/events/node-run-started.schema.json`. Values honor `const`, `enum`, `type`, `format`, `pattern`, and required-field constraints; angle-bracket values are placeholders where the schema constrains only a string.

```json
{
  "detail-type": "NodeRunStarted",
  "source": "media-lake.pipelines",
  "detail": {
    "tenant_id": "t-0a1b2c3d",
    "node_run_id": "node_run-123",
    "node_instance_id": "node_instance-123",
    "pipeline_run_id": "pipeline_run-123",
    "node_id": "node-123",
    "node_version": "<node_version>",
    "pipeline": {
      "pipelineId": "<pipelineId>",
      "manifestDigest": "sha256:0000000000000000000000000000000000000000000000000000000000000000",
      "pipelineVersion": 1
    },
    "started_at": "2026-09-06T12:00:00Z"
  }
}
```
<!-- generated:examples:end -->
