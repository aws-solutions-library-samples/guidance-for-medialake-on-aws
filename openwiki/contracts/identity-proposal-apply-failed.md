---
type: Event Contract
title: 'Event contract: IdentityProposalApplyFailed'
description: Published when a reviewer's identity decision cannot be applied; the Reviews service closes or re-opens the item.
status: stable
generated:
  by: kiro/claude-opus-4.8
  at: '2026-11-25T00:00:00+00:00'
verified:
- by: process:validate-okf
  at: '2026-11-25T00:00:00+00:00'
sources:
- id: contracts-events-identity-proposal-apply-failed-schema-json
  title: contracts/events/identity-proposal-apply-failed.schema.json
  resource: ../../contracts/events/identity-proposal-apply-failed.schema.json
id: identity-proposal-apply-failed
owners:
- media-platform
provenance:
  extracted:
  - 'JSON Schema draft: https://json-schema.org/draft/2020-12/schema; schema id: https://example.com/contracts/events/identity-proposal-apply-failed.schema.json.'
  - 'Enforced constants: detail-type=IdentityProposalApplyFailed, source=media-lake.entities.'
  - 'Required detail fields (3): tenant_id, review_id, reason.'
  inferred: []
---

# Event contract: `identity-proposal-apply-failed`

- **Schema:** `contracts/events/identity-proposal-apply-failed.schema.json`
- **JSON Schema dialect:** `https://json-schema.org/draft/2020-12/schema`
- **Schema ID:** `https://example.com/contracts/events/identity-proposal-apply-failed.schema.json`
- **detail-type const:** `IdentityProposalApplyFailed`
- **source const:** `media-lake.entities`
- **Required envelope fields:** `detail-type`, `source`, `detail`
- **Required detail fields (3):** `tenant_id`, `review_id`, `reason`
- **Optional declared detail fields (3):** `proposal_kind`, `proposal_id`, `message`

The schema does not explicitly forbid unknown envelope fields. The detail schema does not explicitly forbid unknown detail fields.

## Registry entries

None. This means no entry was found in `contracts/consumers.json`; it does not prove the event has no runtime consumer.

## Related

* governed by [Service Communication and Event-Driven Architecture](../concepts/event-driven-architecture.md)
* the [Entities](../domains/entities/overview.md) concept

<!-- generated:examples:begin -->
## Examples

Schema-valid minimal EventBridge envelope synthesized from `contracts/events/identity-proposal-apply-failed.schema.json`. Values honor `const`, `enum`, `type`, `format`, `pattern`, and required-field constraints; angle-bracket values are placeholders where the schema constrains only a string.

```json
{
  "detail-type": "IdentityProposalApplyFailed",
  "source": "media-lake.entities",
  "detail": {
    "tenant_id": "t-0a1b2c3d",
    "review_id": "review-123",
    "reason": "<reason>"
  }
}
```
<!-- generated:examples:end -->
