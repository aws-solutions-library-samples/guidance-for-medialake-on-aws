---
type: Event Contract
title: 'Event contract: StorageTierRequested'
description: 'A placement request was accepted: one representation''s bytes will move to another S3 storage class.'
status: stable
generated:
  by: agent/kiro
  at: '2026-11-26T00:00:00+00:00'
sources:
- id: contracts-events-storage-tier-requested-schema-json
  title: contracts/events/storage-tier-requested.schema.json
  resource: ../../contracts/events/storage-tier-requested.schema.json
id: storage-tier-requested
owners:
- media-platform
provenance:
  extracted:
  - 'JSON Schema draft: https://json-schema.org/draft/2020-12/schema; schema id: https://example.com/contracts/events/storage-tier-requested.schema.json.'
  - 'Enforced constants: detail-type=StorageTierRequested, source=media-lake.assets.'
  - 'Required detail fields (6): tenant_id, asset_id, representation_id, request_id, target_storage_class, direction.'
  inferred: []
---

# Event contract: `storage-tier-requested`

- **Schema:** `contracts/events/storage-tier-requested.schema.json`
- **JSON Schema dialect:** `https://json-schema.org/draft/2020-12/schema`
- **Schema ID:** `https://example.com/contracts/events/storage-tier-requested.schema.json`
- **detail-type const:** `StorageTierRequested`
- **source const:** `media-lake.assets`
- **Required envelope fields:** `detail-type`, `source`, `detail`
- **Required detail fields (6):** `tenant_id`, `asset_id`, `representation_id`, `request_id`, `target_storage_class`, `direction`
- **Optional declared detail fields (8):** `at`, `performed_by`, `correlation_id`, `event_id`, `connector_id`, `from_storage_class`, `requested_by`, `bulk_id`

The schema does not explicitly forbid unknown envelope fields. The detail schema does not explicitly forbid unknown detail fields.

A placement request was accepted: one representation's bytes will move to another S3 storage class. Colder moves are carried out by the connector's lifecycle rule after the Worker tags the object; warmer moves by a restore-then-copy. Completion is announced by StorageTierChanged.

## Registry entries

- `assets-storage-tiering-producer` (`contracts/consumers.json`): the assets domain publishes or consumes this event; conformance `backend/tests/assets/domain/test_tiering_events_contract.py`.

## Related

* governed by [Service Communication and Event-Driven Architecture](../concepts/event-driven-architecture.md)
* part of [Assets Domain](../domains/assets/overview.md), [storage tiering](../domains/assets/storage.md)
* spec: Asset storage tiering

<!-- generated:examples:begin -->
## Examples

Schema-valid minimal EventBridge envelope synthesized from `contracts/events/storage-tier-requested.schema.json`. Values honor `const`, `enum`, `type`, `format`, `pattern`, and required-field constraints; angle-bracket values are placeholders where the schema constrains only a string.

```json
{
  "detail-type": "StorageTierRequested",
  "source": "media-lake.assets",
  "detail": {
    "tenant_id": "t-0a1b2c3d",
    "asset_id": "asset-01HZX4Y2K3",
    "representation_id": "representation-123",
    "request_id": "request-123",
    "target_storage_class": "STANDARD",
    "direction": "colder"
  }
}
```
<!-- generated:examples:end -->
