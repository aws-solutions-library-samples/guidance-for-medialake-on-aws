---
type: Event Contract
title: 'Event contract: TenantCreated'
description: A tenant was created.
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
- id: contracts-events-tenant-created-schema-json
  title: contracts/events/tenant-created.schema.json
  resource: ../../contracts/events/tenant-created.schema.json
id: tenant-created
owners:
- media-platform
provenance:
  extracted:
  - 'JSON Schema draft: https://json-schema.org/draft/2020-12/schema; schema id: https://example.com/contracts/events/tenant-created.schema.json.'
  - 'Enforced constants: detail-type=TenantCreated, source=media-lake.tenants.'
  - 'Required detail fields (2): tenant_id, tenant_generation.'
  inferred: []
---

# Event contract: `tenant-created`

- **Schema:** `contracts/events/tenant-created.schema.json`
- **JSON Schema dialect:** `https://json-schema.org/draft/2020-12/schema`
- **Schema ID:** `https://example.com/contracts/events/tenant-created.schema.json`
- **detail-type const:** `TenantCreated`
- **source const:** `media-lake.tenants`
- **Required envelope fields:** `detail-type`, `source`, `detail`
- **Required detail fields (2):** `tenant_id`, `tenant_generation`
- **Optional declared detail fields (9):** `at`, `performed_by`, `correlation_id`, `event_id`, `name`, `created_by`, `first_admin_email`, `first_admin_given_name`, `first_admin_family_name`

The schema does not explicitly forbid unknown envelope fields. The detail schema does not explicitly forbid unknown detail fields.

## Registry entries

None. This means no entry was found in `contracts/consumers.json`; it does not prove the event has no runtime consumer.

## Related

* governed by [Service Communication and Event-Driven Architecture](../concepts/event-driven-architecture.md)

<!-- generated:examples:begin -->
## Examples

Schema-valid minimal EventBridge envelope synthesized from `contracts/events/tenant-created.schema.json`. Values honor `const`, `enum`, `type`, `format`, `pattern`, and required-field constraints; angle-bracket values are placeholders where the schema constrains only a string.

```json
{
  "detail-type": "TenantCreated",
  "source": "media-lake.tenants",
  "detail": {
    "tenant_id": "t-0a1b2c3d",
    "tenant_generation": 1
  }
}
```
<!-- generated:examples:end -->
