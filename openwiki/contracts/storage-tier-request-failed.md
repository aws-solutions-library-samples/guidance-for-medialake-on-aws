---
type: Event Contract
title: 'Event contract: StorageTierRequestFailed'
description: 'A placement or retrieval request failed: the connector Worker reported an S3 error (AccessDenied, NoSuchKey, InvalidObjectState ...) or the sweep found nothing restoring past the estimated wait.'
status: stable
generated:
  by: agent/kiro
  at: '2026-11-26T00:00:00+00:00'
sources:
- id: contracts-events-storage-tier-request-failed-schema-json
  title: contracts/events/storage-tier-request-failed.schema.json
  resource: ../../contracts/events/storage-tier-request-failed.schema.json
id: storage-tier-request-failed
owners:
- media-platform
provenance:
  extracted:
  - 'JSON Schema draft: https://json-schema.org/draft/2020-12/schema; schema id: https://example.com/contracts/events/storage-tier-request-failed.schema.json.'
  - 'Enforced constants: detail-type=StorageTierRequestFailed, source=media-lake.assets.'
  - 'Required detail fields (6): tenant_id, asset_id, representation_id, request_id, kind, error.'
  inferred: []
---

# Event contract: `storage-tier-request-failed`

- **Schema:** `contracts/events/storage-tier-request-failed.schema.json`
- **JSON Schema dialect:** `https://json-schema.org/draft/2020-12/schema`
- **Schema ID:** `https://example.com/contracts/events/storage-tier-request-failed.schema.json`
- **detail-type const:** `StorageTierRequestFailed`
- **source const:** `media-lake.assets`
- **Required envelope fields:** `detail-type`, `source`, `detail`
- **Required detail fields (6):** `tenant_id`, `asset_id`, `representation_id`, `request_id`, `kind`, `error`
- **Optional declared detail fields (6):** `at`, `performed_by`, `correlation_id`, `event_id`, `requested_by`, `bulk_id`

The schema does not explicitly forbid unknown envelope fields. The detail schema does not explicitly forbid unknown detail fields.

A placement or retrieval request failed: the connector Worker reported an S3 error (AccessDenied, NoSuchKey, InvalidObjectState ...) or the sweep found nothing restoring past the estimated wait. The async-job router treats it as the failure of a parked retrieval.

## Registry entries

- `assets-storage-tiering-producer` (`contracts/consumers.json`): the assets domain publishes or consumes this event; conformance `backend/tests/assets/domain/test_tiering_events_contract.py`.

## Related

* governed by [Service Communication and Event-Driven Architecture](../concepts/event-driven-architecture.md)
* part of [Assets Domain](../domains/assets/overview.md), [storage tiering](../domains/assets/storage.md)
* spec: Asset storage tiering

<!-- generated:examples:begin -->
## Examples

Schema-valid minimal EventBridge envelope synthesized from `contracts/events/storage-tier-request-failed.schema.json`. Values honor `const`, `enum`, `type`, `format`, `pattern`, and required-field constraints; angle-bracket values are placeholders where the schema constrains only a string.

```json
{
  "detail-type": "StorageTierRequestFailed",
  "source": "media-lake.assets",
  "detail": {
    "tenant_id": "t-0a1b2c3d",
    "asset_id": "asset-01HZX4Y2K3",
    "representation_id": "representation-123",
    "request_id": "request-123",
    "kind": "tier",
    "error": "<error>"
  }
}
```
<!-- generated:examples:end -->
