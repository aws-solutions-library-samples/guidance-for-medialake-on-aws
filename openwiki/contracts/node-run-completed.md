---
type: Event Contract
title: 'Event contract: NodeRunCompleted'
description: Emitted by the node middleware when a middleware-wrapped node invocation finishes (succeeded,
  failed, or reused).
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
- id: contracts-events-node-run-completed-schema-json
  title: contracts/events/node-run-completed.schema.json
  resource: ../../contracts/events/node-run-completed.schema.json
id: node-run-completed
owners:
- media-platform
relationships:
- type: relates_to
  target: contracts/consumers.json
  evidence: extracted
  note: 'Registry entries: node-middleware-python, node-middleware-js, entities-projector, sfn-generator'
provenance:
  extracted:
  - 'JSON Schema draft: https://json-schema.org/draft/2020-12/schema; schema id: https://example.com/contracts/events/node-run-completed.schema.json.'
  - 'Enforced constants: detail-type=NodeRunCompleted, source=media-lake.pipelines.'
  - 'Required detail fields (9): tenant_id, node_run_id, node_instance_id, pipeline_run_id, node_id, node_version,
    pipeline, status, completed_at.'
  - 'Registry entries in contracts/consumers.json: node-middleware-python, node-middleware-js, entities-projector,
    sfn-generator.'
  inferred: []
---

# Event contract: `node-run-completed`

- **Schema:** `contracts/events/node-run-completed.schema.json`
- **JSON Schema dialect:** `https://json-schema.org/draft/2020-12/schema`
- **Schema ID:** `https://example.com/contracts/events/node-run-completed.schema.json`
- **detail-type const:** `NodeRunCompleted`
- **source const:** `media-lake.pipelines`
- **Required envelope fields:** `detail-type`, `source`, `detail`
- **Required detail fields (9):** `tenant_id`, `node_run_id`, `node_instance_id`, `pipeline_run_id`, `node_id`, `node_version`, `pipeline`, `status`, `completed_at`
- **Optional declared detail fields (27):** `iteration_key`, `parent_node_run_id`, `error`, `reused`, `replay_decision`, `side_effects_suppression_recommended`, `reused_from_execution_id`, `outputs_digest`, `step_effects_recorded_at`, `reused_at`, `generated`, `step_name`, `attempt`, `retry_count`, `log_group`, `log_stream`, `lambda_request_id`, `document_uris`, `artifacts`, `metered_units`, `model_invocations`, `integrations_used`, `duration_ms`, `state_writes`, `state_writes_truncated`, `started_at`, `correlation_id`

The schema does not explicitly forbid unknown envelope fields. The detail schema does not explicitly forbid unknown detail fields.

## Registry entries

`node-middleware-python`, `node-middleware-js`, `entities-projector`, `sfn-generator`

These are declarations in `contracts/consumers.json`; this document does not infer runtime deployment from the registry alone.

## Related

* governed by [Service Communication and Event-Driven Architecture](../concepts/event-driven-architecture.md)
* consumed by [Node Middleware](../concepts/node-middleware.md) (registered in contracts/consumers.json)

<!-- generated:examples:begin -->
## Examples

Schema-valid minimal EventBridge envelope synthesized from `contracts/events/node-run-completed.schema.json`. Values honor `const`, `enum`, `type`, `format`, `pattern`, and required-field constraints; angle-bracket values are placeholders where the schema constrains only a string.

```json
{
  "detail-type": "NodeRunCompleted",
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
    "status": "failed",
    "completed_at": "2026-09-06T12:00:00Z",
    "error": {
      "code": "NodeThrottledError",
      "message": "<message>",
      "retryable": true
    }
  }
}
```
<!-- generated:examples:end -->
