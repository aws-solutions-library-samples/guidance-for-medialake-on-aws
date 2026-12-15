---
type: Domain Topic
title: Search rule documents
description: The rule document that a collection rule is written in, the rule field catalog at GET /search/rule-fields, how Search validates a rule and how a valid rule compiles to an OpenSearch query.
status: draft
owners:
- media-platform
sources:
- id: search-rules-route
  title: backend/src/search/api/routes/rule_fields.py
  resource: ../../../backend/src/search/api/routes/rule_fields.py
- id: search-rule-document
  title: backend/src/search/domain/rule_document.py
  resource: ../../../backend/src/search/domain/rule_document.py
- id: search-rule-query
  title: backend/src/search/domain/rule_query.py
  resource: ../../../backend/src/search/domain/rule_query.py
- id: search-rule-catalog
  title: backend/src/search/infra/rule_catalog.py
  resource: ../../../backend/src/search/infra/rule_catalog.py
- id: search-baselines
  title: backend/src/search/infra/baselines
  resource: ../../../backend/src/search/infra/baselines
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
---

# Search rule documents

A collection rule is a saved match: a boolean tree over exactly matchable content fields. Search
owns the grammar. Collections stores the document verbatim with a rule version and never
interprets it. This page covers the document, the field catalog, the validator and the query
compiler. Registering a rule is described in [Saved matches](saved-matches.md). Matching new
documents against it is described in [Saved matches](saved-matches.md#the-match-worker), and
backfilling the documents that already match in [Saved matches](saved-matches.md#backfill).

## Rule document

```json
{
  "schemaVersion": 1,
  "target": "asset",
  "match": {
    "op": "and",
    "clauses": [
      { "field": "asset_type", "op": "in", "value": ["video", "audio"] },
      { "op": "not", "clause": { "field": "tags", "op": "in", "value": ["draft"] } },
      { "field": "created_at", "op": "range", "gte": "2026-01-01" }
    ]
  }
}
```

| Member | Rule |
|---|---|
| `schemaVersion` | The integer `1`. |
| `target` | `asset` or `entity`. It must equal the target the caller validates against. |
| `match` | One clause: a group or a leaf. |

A group is `{"op": "and" \| "or", "clauses": [...]}` with at least one clause, or
`{"op": "not", "clause": {...}}` with exactly one. A leaf names a catalog `field` and one of three
operators:

| Operator | Shape | Meaning |
|---|---|---|
| `in` | `"value": [v, ...]`, 1 to 100 values | The field equals any value. On a multi-valued field, any element equals any value. |
| `range` | any of `gt`, `gte`, `lt`, `lte` | One lower and one upper bound at most. An empty range is rejected. |
| `exists` | no other keys | The field has a value. |

Unknown keys are rejected everywhere. A string value is 1 to 256 characters. A date is an
absolute `YYYY-MM-DD` (UTC midnight) or an ISO-8601 timestamp with `Z` or an offset. Relative
`now` math, a timestamp without an offset and epoch values are rejected: percolator support for
relative dates is unconfirmed, and a stored query whose meaning changes with the clock would defeat
re-registration.

### Limits

| Limit | Value |
|---|---|
| Nesting depth | 5, counting every node on a path including the root and the leaf |
| Leaf clauses | 20 per rule |
| Values in one `in` | 100 |

## Field catalog

`GET /search/rule-fields?target=asset|entity` returns the fields a rule may test. It needs
`search:read`, the same grant as the rest of the query surface. A missing or unknown `target` is a
400 `VALIDATION_ERROR` naming `target`. The response carries `target`, `schemaVersion`, `limits`
(`maxDepth`, `maxLeafClauses`) and `fields`, sorted by id. Each field has a `fieldId`, a `type`
and the `operators` it supports.

The catalog is derived from the content-index baselines in `backend/src/search/infra/baselines`,
not from search profiles, so a hidden or unmapped field can never widen a rule. A field is in the
catalog when it is exactly matchable:

| Mapping type | Rule type | Operators |
|---|---|---|
| `keyword` | `keyword` | `in`, `exists` |
| `text` with a `keyword` subfield | `keyword`, matched on `<field>.keyword` | `in`, `exists` |
| `integer`, `long` | `integer` | `in`, `range`, `exists` |
| `float`, `double` | `float` | `range`, `exists` |
| `date` | `date` | `range`, `exists` |
| `boolean` | `boolean` | `in`, `exists` |

The `.keyword` subfield is case-sensitive and stops at 256 characters. The field id stays the
logical name (`tags`), and a rule never names the subfield.

Excluded from every catalog:

- `text` fields without a keyword subfield, such as `description`, `search_text` and `extension_text`;
- `nested` and `flat_object` fields (`representations`, `metadata_fields`, `external_ids`), and
  fields mapped `enabled: false` or `index: false`, until the percolator is proven to handle them;
- index plumbing: `tenant_id`, `doc_id`, `doc_seq`, `rev`, `indexed_at` and `document_kind`;
- `access.*`, the access envelope, and `collection_ids`, because collection membership is what a rule feeds, not an input to it.

- fields the target's document builder never writes, so a rule on one would match nothing. For assets
  these are `media_type`, `media_format`, `editorial_content_type` and `schema_profiles` (an asset's
  media type is `asset_type`, its format is `format`). The list is `_UNPOPULATED_FIELDS` in
  `rule_catalog.py`, and a test keeps it in step with the asset document builder.

Block metadata that Schema derives per tenant is not in the baselines and is not in the catalog. The
`metadata.technical.*` fields are in the catalog but are written only for assets whose technical
metadata was extracted, so a rule on one matches nothing for a plain image.

## Validation

`validate_rule_document(raw, catalog)` returns a typed `RuleDocument` or raises
`RuleDocumentError`, which carries every violation as `(code, path, message)`. The path is a JSON
path such as `$.match.clauses[1].field`.

| Code | Raised when |
|---|---|
| `UNSUPPORTED_SCHEMA_VERSION` | `schemaVersion` is missing or not `1`. |
| `TARGET_MISMATCH` | `target` differs from the catalog's target. |
| `MALFORMED` | A clause is not an object, has an unknown `op`, a missing or extra key, or an empty group. |
| `UNKNOWN_FIELD` | The field is not in the catalog. |
| `UNSUPPORTED_OPERATOR` | The operator is not allowed for the field's type. The message lists the allowed ones. |
| `INVALID_VALUE` | A value has the wrong type, is out of range, is a relative or ambiguous date, or forms an empty range. |
| `MAX_DEPTH_EXCEEDED` | A node sits deeper than 5. |
| `TOO_MANY_CLAUSES` | The rule has more than 20 leaves. |

## Query compilation

`compile_rule` turns a valid document into an OpenSearch query body without calling OpenSearch.
The output is deterministic, so a stored query can be compared with a fresh compile.

| Rule | Query |
|---|---|
| `and` | `bool.filter` |
| `or` | `bool.should` with `minimum_should_match: 1` |
| `not` | `bool.must_not` |
| `in`, one value | `term` |
| `in`, several values | `terms` |
| `range` | `range`, with `format: strict_date_optional_time` on dates |
| `exists` | `exists` |

Values of an `in` keep their order and lose duplicates. Leaves target the catalog's physical
path, so a text field queries `<field>.keyword`.
