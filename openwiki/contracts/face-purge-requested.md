---
type: Event Contract
title: 'Event contract: FacePurgeRequested'
description: Published by PUT /entities/settings/faces when a tenant's face switch leaves persistent; the identity erasure worker deletes the tenant's enrolled faces.
status: stable
generated:
  by: kiro/claude-opus-4.8
  at: '2026-11-25T00:00:00+00:00'
verified:
- by: process:validate-okf
  at: '2026-11-25T00:00:00+00:00'
sources:
- id: contracts-events-face-purge-requested-schema-json
  title: contracts/events/face-purge-requested.schema.json
  resource: ../../contracts/events/face-purge-requested.schema.json
id: face-purge-requested
owners:
- media-platform
provenance:
  extracted:
  - 'JSON Schema draft: https://json-schema.org/draft/2020-12/schema; schema id: https://example.com/contracts/events/face-purge-requested.schema.json.'
  - 'Enforced constants: detail-type=FacePurgeRequested, source=media-lake.entities.'
  - 'Required detail fields (1): tenant_id.'
  inferred: []
---

# Event contract: `face-purge-requested`

- **Schema:** `contracts/events/face-purge-requested.schema.json`
- **JSON Schema dialect:** `https://json-schema.org/draft/2020-12/schema`
- **Schema ID:** `https://example.com/contracts/events/face-purge-requested.schema.json`
- **detail-type const:** `FacePurgeRequested`
- **source const:** `media-lake.entities`
- **Required envelope fields:** `detail-type`, `source`, `detail`
- **Required detail fields (1):** `tenant_id`
- **Optional declared detail fields (2):** `requested_by`, `requested_at`

The schema does not explicitly forbid unknown envelope fields. The detail schema does not explicitly forbid unknown detail fields.

## Registry entries

None. This means no entry was found in `contracts/consumers.json`; it does not prove the event has no runtime consumer.

## Related

* governed by [Service Communication and Event-Driven Architecture](../concepts/event-driven-architecture.md)
* the [Entities](../domains/entities/overview.md) concept

<!-- generated:examples:begin -->
## Examples

Schema-valid minimal EventBridge envelope synthesized from `contracts/events/face-purge-requested.schema.json`. Values honor `const`, `enum`, `type`, `format`, `pattern`, and required-field constraints; angle-bracket values are placeholders where the schema constrains only a string.

```json
{
  "detail-type": "FacePurgeRequested",
  "source": "media-lake.entities",
  "detail": {
    "tenant_id": "t-0a1b2c3d"
  }
}
```
<!-- generated:examples:end -->
