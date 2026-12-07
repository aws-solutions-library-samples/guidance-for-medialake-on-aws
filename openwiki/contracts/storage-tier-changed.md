---
type: Event Contract
title: 'Event contract: StorageTierChanged'
description: 'A placement request completed: every current Location of the representation reports the target storage class.'
status: stable
generated:
  by: agent/kiro
  at: '2026-11-26T00:00:00+00:00'
sources:
- id: contracts-events-storage-tier-changed-schema-json
  title: contracts/events/storage-tier-changed.schema.json
  resource: ../../contracts/events/storage-tier-changed.schema.json
id: storage-tier-changed
owners:
- media-platform
provenance:
  extracted:
  - 'JSON Schema draft: https://json-schema.org/draft/2020-12/schema; schema id: https://example.com/contracts/events/storage-tier-changed.schema.json.'
  - 'Enforced constants: detail-type=StorageTierChanged, source=media-lake.assets.'
  - 'Required detail fields (6): tenant_id, asset_id, representation_id, request_id, storage_class, storage_tier.'
  inferred: []
---

# Event contract: `storage-tier-changed`

- **Schema:** `contracts/events/storage-tier-changed.schema.json`
- **JSON Schema dialect:** `https://json-schema.org/draft/2020-12/schema`
- **Schema ID:** `https://example.com/contracts/events/storage-tier-changed.schema.json`
- **detail-type const:** `StorageTierChanged`
- **source const:** `media-lake.assets`
- **Required envelope fields:** `detail-type`, `source`, `detail`
- **Required detail fields (6):** `tenant_id`, `asset_id`, `representation_id`, `request_id`, `storage_class`, `storage_tier`
- **Optional declared detail fields (7):** `at`, `performed_by`, `correlation_id`, `event_id`, `from_storage_class`, `requested_by`, `bulk_id`

The schema does not explicitly forbid unknown envelope fields. The detail schema does not explicitly forbid unknown detail fields.

A placement request completed: every current Location of the representation reports the target storage class. Derived from the connector Worker's Location PATCHes, never written by the request itself.

## Registry entries

- `assets-storage-tiering-producer` (`contracts/consumers.json`): the assets domain publishes or consumes this event; conformance `backend/tests/assets/domain/test_tiering_events_contract.py`.

## Related

* governed by [Service Communication and Event-Driven Architecture](../concepts/event-driven-architecture.md)
* part of [Assets Domain](../domains/assets/overview.md), [storage tiering](../domains/assets/storage.md)
* spec: Asset storage tiering

<!-- generated:examples:begin -->
## Examples

Schema-valid minimal EventBridge envelope synthesized from `contracts/events/storage-tier-changed.schema.json`. Values honor `const`, `enum`, `type`, `format`, `pattern`, and required-field constraints; angle-bracket values are placeholders where the schema constrains only a string.

```json
{
  "detail-type": "StorageTierChanged",
  "source": "media-lake.assets",
  "detail": {
    "tenant_id": "t-0a1b2c3d",
    "asset_id": "asset-01HZX4Y2K3",
    "representation_id": "representation-123",
    "request_id": "request-123",
    "storage_class": "STANDARD",
    "storage_tier": "online"
  }
}
```
<!-- generated:examples:end -->
