---
type: Event Contract
title: 'Event contract: IdentityNameScanRequested'
description: Published by the name-variant scan route; the identity resolution worker proposes every name-variant pair and never merges.
status: stable
generated:
  by: kiro/claude-opus-4.8
  at: '2026-11-25T00:00:00+00:00'
verified:
- by: process:validate-okf
  at: '2026-11-25T00:00:00+00:00'
sources:
- id: contracts-events-identity-name-scan-requested-schema-json
  title: contracts/events/identity-name-scan-requested.schema.json
  resource: ../../contracts/events/identity-name-scan-requested.schema.json
id: identity-name-scan-requested
owners:
- media-platform
provenance:
  extracted:
  - 'JSON Schema draft: https://json-schema.org/draft/2020-12/schema; schema id: https://example.com/contracts/events/identity-name-scan-requested.schema.json.'
  - 'Enforced constants: detail-type=IdentityNameScanRequested, source=media-lake.entities.'
  - 'Required detail fields (1): tenant_id.'
  inferred: []
---

# Event contract: `identity-name-scan-requested`

- **Schema:** `contracts/events/identity-name-scan-requested.schema.json`
- **JSON Schema dialect:** `https://json-schema.org/draft/2020-12/schema`
- **Schema ID:** `https://example.com/contracts/events/identity-name-scan-requested.schema.json`
- **detail-type const:** `IdentityNameScanRequested`
- **source const:** `media-lake.entities`
- **Required envelope fields:** `detail-type`, `source`, `detail`
- **Required detail fields (1):** `tenant_id`
- **Optional declared detail fields (3):** `entity_type_id`, `requested_by`, `requested_at`

The schema does not explicitly forbid unknown envelope fields. The detail schema does not explicitly forbid unknown detail fields.

## Registry entries

None. This means no entry was found in `contracts/consumers.json`; it does not prove the event has no runtime consumer.

## Related

* governed by [Service Communication and Event-Driven Architecture](../concepts/event-driven-architecture.md)
* the [Entities](../domains/entities/overview.md) concept

<!-- generated:examples:begin -->
## Examples

Schema-valid minimal EventBridge envelope synthesized from `contracts/events/identity-name-scan-requested.schema.json`. Values honor `const`, `enum`, `type`, `format`, `pattern`, and required-field constraints; angle-bracket values are placeholders where the schema constrains only a string.

```json
{
  "detail-type": "IdentityNameScanRequested",
  "source": "media-lake.entities",
  "detail": {
    "tenant_id": "t-0a1b2c3d"
  }
}
```
<!-- generated:examples:end -->
