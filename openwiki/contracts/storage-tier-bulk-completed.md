---
type: Event Contract
title: 'Event contract: StorageTierBulkCompleted'
description: Every item of a bulk placement request reached a terminal outcome (completed, already in class, refused, failed or stalled).
status: stable
generated:
  by: agent/kiro
  at: '2026-11-26T00:00:00+00:00'
sources:
- id: contracts-events-storage-tier-bulk-completed-schema-json
  title: contracts/events/storage-tier-bulk-completed.schema.json
  resource: ../../contracts/events/storage-tier-bulk-completed.schema.json
id: storage-tier-bulk-completed
owners:
- media-platform
provenance:
  extracted:
  - 'JSON Schema draft: https://json-schema.org/draft/2020-12/schema; schema id: https://example.com/contracts/events/storage-tier-bulk-completed.schema.json.'
  - 'Enforced constants: detail-type=StorageTierBulkCompleted, source=media-lake.assets.'
  - 'Required detail fields (3): tenant_id, bulk_id, total.'
  inferred: []
---

# Event contract: `storage-tier-bulk-completed`

- **Schema:** `contracts/events/storage-tier-bulk-completed.schema.json`
- **JSON Schema dialect:** `https://json-schema.org/draft/2020-12/schema`
- **Schema ID:** `https://example.com/contracts/events/storage-tier-bulk-completed.schema.json`
- **detail-type const:** `StorageTierBulkCompleted`
- **source const:** `media-lake.assets`
- **Required envelope fields:** `detail-type`, `source`, `detail`
- **Required detail fields (3):** `tenant_id`, `bulk_id`, `total`
- **Optional declared detail fields (11):** `at`, `performed_by`, `correlation_id`, `event_id`, `target_storage_class`, `completed`, `already_in_class`, `refused`, `failed`, `stalled`, `requested_by`

The schema does not explicitly forbid unknown envelope fields. The detail schema does not explicitly forbid unknown detail fields.

Every item of a bulk placement request reached a terminal outcome (completed, already in class, refused, failed or stalled). Published once per bulk by the storage-tier sweep; the notifications bridge turns it into the requester's bell.

## Registry entries

- `assets-storage-tiering-producer` (`contracts/consumers.json`): the assets domain publishes or consumes this event; conformance `backend/tests/assets/domain/test_tiering_events_contract.py`.

## Related

* governed by [Service Communication and Event-Driven Architecture](../concepts/event-driven-architecture.md)
* part of [Assets Domain](../domains/assets/overview.md), [storage tiering](../domains/assets/storage.md)
* spec: Asset storage tiering

<!-- generated:examples:begin -->
## Examples

Schema-valid minimal EventBridge envelope synthesized from `contracts/events/storage-tier-bulk-completed.schema.json`. Values honor `const`, `enum`, `type`, `format`, `pattern`, and required-field constraints; angle-bracket values are placeholders where the schema constrains only a string.

```json
{
  "detail-type": "StorageTierBulkCompleted",
  "source": "media-lake.assets",
  "detail": {
    "tenant_id": "t-0a1b2c3d",
    "bulk_id": "bulk-123",
    "total": 1
  }
}
```
<!-- generated:examples:end -->
