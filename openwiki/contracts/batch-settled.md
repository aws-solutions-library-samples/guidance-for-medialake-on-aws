---
type: Event Contract
title: 'Event contract: BatchSettled'
description: Every run of a batch (an Asset Bin action) has reached a terminal state.
status: stable
generated:
  by: agent/kiro
  at: '2026-11-08T03:00:00+00:00'
sources:
- id: contracts-events-batch-settled-schema-json
  title: contracts/events/batch-settled.schema.json
  resource: ../../contracts/events/batch-settled.schema.json
- id: backend-pipelines-domain-batch-settlement
  title: backend/src/pipelines/domain/batch_settlement.py
  resource: ../../backend/src/pipelines/domain/batch_settlement.py
id: batch-settled
owners:
- media-platform
provenance:
  extracted:
  - 'JSON Schema draft: https://json-schema.org/draft/2020-12/schema; schema id: https://example.com/contracts/events/batch-settled.schema.json.'
  - 'Enforced constants: detail-type=BatchSettled, source=media-lake.pipelines.'
  - 'Required detail fields (12): tenant_id, batch_id, kind, state, created_by, permissions_snapshot, batch_source, counts, members, produced, settled_at, envelope.'
  inferred: []
---

# Event contract: `batch-settled`

- **Schema:** `contracts/events/batch-settled.schema.json`
- **JSON Schema dialect:** `https://json-schema.org/draft/2020-12/schema`
- **Schema ID:** `https://example.com/contracts/events/batch-settled.schema.json`
- **detail-type const:** `BatchSettled`
- **source const:** `media-lake.pipelines`
- **Required envelope fields:** `detail-type`, `source`, `detail`
- **Required detail fields (12):** `tenant_id`, `batch_id`, `kind`, `state`, `created_by`, `permissions_snapshot`, `batch_source`, `counts`, `members`, `produced`, `settled_at`, `envelope`
- **Optional declared detail fields (2):** `initiator_user_id`, `triggered_by`

Published once per batch by the pipelines settlement consumer
(`backend/src/pipelines/workers/batch_settlement/handler.py`) when every member of the batch
has an outcome (`succeeded`, `failed`, or `failed_start`). A batch of kind `run_group` is one
Asset Bin action; `upload_batch` is reserved. `produced[]` is the union of the member
executions' `produced_assets`. `envelope` is a `trigger-output/3` envelope whose subjects are
every member ref and whose `origin.kind` is `batch`, so a `batch-settled-trigger` pipeline
starts from the event as-is with `created_by` as initiator; `permissions_snapshot` is the
creator's scopes at creation, which `request-download` asserts on their behalf (intersected
with the service ceiling by the authorizer, never widened).

The schema does not explicitly forbid unknown envelope fields. The detail schema does not explicitly forbid unknown detail fields.

## Registry entries

None. This means no entry was found in `contracts/consumers.json`; the runtime consumer is the trigger worker of any pipeline with a `batch-settled-trigger` (its EventBridge rule is built by `domain.trigger_provisioner.build_batch_settled_pattern`).

## Related

* produced by [Pipelines](../domains/pipelines/overview.md)
* governed by [Service Communication and Event-Driven Architecture](../concepts/event-driven-architecture.md)
* fixture: `contracts/events/fixtures/batch-settled.valid.json`

<!-- generated:examples:begin -->
## Examples

Schema-valid minimal EventBridge envelope synthesized from `contracts/events/batch-settled.schema.json`. Values honor `const`, `enum`, `type`, `format`, `pattern`, and required-field constraints; angle-bracket values are placeholders where the schema constrains only a string.

```json
{
  "detail-type": "BatchSettled",
  "source": "media-lake.pipelines",
  "detail": {
    "tenant_id": "t-0a1b2c3d",
    "batch_id": "batch-123",
    "kind": "run_group",
    "state": "settled",
    "created_by": "<created_by>",
    "permissions_snapshot": [
      "<permissions_snapshot>"
    ],
    "batch_source": {},
    "counts": {
      "total": 1,
      "succeeded": 1,
      "failed": 1,
      "failed_start": 1
    },
    "members": [
      {
        "ref": {
          "kind": "asset",
          "assetId": "<assetId>"
        },
        "ref_key": "<ref_key>",
        "outcome": "succeeded"
      }
    ],
    "produced": [
      {
        "asset_id": "asset-01HZX4Y2K3",
        "kind": "asset",
        "purposes": [
          "<purposes>"
        ],
        "execution_id": "execution-123"
      }
    ],
    "settled_at": "2026-09-06T12:00:00Z",
    "envelope": {
      "schema": "trigger-output/3",
      "origin": {
        "kind": "batch"
      },
      "subjects": [
        {
          "kind": "asset"
        }
      ]
    }
  }
}
```
<!-- generated:examples:end -->
