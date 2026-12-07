---
type: Event Contract
title: 'Event contract: ArchiveRetrievalStarted'
description: 'A retrieval was accepted: an offline representation''s bytes are being made readable for a number of days at a retrieval speed.'
status: stable
generated:
  by: agent/kiro
  at: '2026-11-26T00:00:00+00:00'
sources:
- id: contracts-events-archive-retrieval-started-schema-json
  title: contracts/events/archive-retrieval-started.schema.json
  resource: ../../contracts/events/archive-retrieval-started.schema.json
id: archive-retrieval-started
owners:
- media-platform
provenance:
  extracted:
  - 'JSON Schema draft: https://json-schema.org/draft/2020-12/schema; schema id: https://example.com/contracts/events/archive-retrieval-started.schema.json.'
  - 'Enforced constants: detail-type=ArchiveRetrievalStarted, source=media-lake.assets.'
  - 'Required detail fields (5): tenant_id, asset_id, representation_id, request_id, retrieval_tier.'
  inferred: []
---

# Event contract: `archive-retrieval-started`

- **Schema:** `contracts/events/archive-retrieval-started.schema.json`
- **JSON Schema dialect:** `https://json-schema.org/draft/2020-12/schema`
- **Schema ID:** `https://example.com/contracts/events/archive-retrieval-started.schema.json`
- **detail-type const:** `ArchiveRetrievalStarted`
- **source const:** `media-lake.assets`
- **Required envelope fields:** `detail-type`, `source`, `detail`
- **Required detail fields (5):** `tenant_id`, `asset_id`, `representation_id`, `request_id`, `retrieval_tier`
- **Optional declared detail fields (8):** `at`, `performed_by`, `correlation_id`, `event_id`, `connector_id`, `storage_class`, `days`, `requested_by`

The schema does not explicitly forbid unknown envelope fields. The detail schema does not explicitly forbid unknown detail fields.

A retrieval was accepted: an offline representation's bytes are being made readable for a number of days at a retrieval speed. The restore_archived command is on the owning connector's queue.

## Registry entries

- `assets-storage-tiering-producer` (`contracts/consumers.json`): the assets domain publishes or consumes this event; conformance `backend/tests/assets/domain/test_tiering_events_contract.py`.

## Related

* governed by [Service Communication and Event-Driven Architecture](../concepts/event-driven-architecture.md)
* part of [Assets Domain](../domains/assets/overview.md), [storage tiering](../domains/assets/storage.md)
* spec: Asset storage tiering

<!-- generated:examples:begin -->
## Examples

Schema-valid minimal EventBridge envelope synthesized from `contracts/events/archive-retrieval-started.schema.json`. Values honor `const`, `enum`, `type`, `format`, `pattern`, and required-field constraints; angle-bracket values are placeholders where the schema constrains only a string.

```json
{
  "detail-type": "ArchiveRetrievalStarted",
  "source": "media-lake.assets",
  "detail": {
    "tenant_id": "t-0a1b2c3d",
    "asset_id": "asset-01HZX4Y2K3",
    "representation_id": "representation-123",
    "request_id": "request-123",
    "retrieval_tier": "Expedited"
  }
}
```
<!-- generated:examples:end -->
