---
type: Domain Topic
title: Collections dynamic rules
description: How rules select assets for a dynamic or hybrid collection, how a preview and an evaluation run, and how the rule evaluator reconciles membership.
status: draft
owners:
- media-platform
sources:
- id: collections-services
  title: backend/src/collections/domain/services.py
  resource: ../../../backend/src/collections/domain/services.py
- id: collections-rule-matching
  title: backend/src/collections/domain/rule_matching.py
  resource: ../../../backend/src/collections/domain/rule_matching.py
- id: collections-validation
  title: backend/src/collections/domain/validation.py
  resource: ../../../backend/src/collections/domain/validation.py
- id: collections-rule-evaluator
  title: backend/src/collections/workers/rule_evaluator/handler.py
  resource: ../../../backend/src/collections/workers/rule_evaluator/handler.py
- id: collections-manage-rules
  title: backend/src/collections/api/routes/manage_rules_and_types.py
  resource: ../../../backend/src/collections/api/routes/manage_rules_and_types.py
- id: collections-sweep
  title: backend/src/collections/infra/sweep.py
  resource: ../../../backend/src/collections/infra/sweep.py
- id: collections-stack
  title: infra/stacks/collections_service_stack.py
  resource: ../../../infra/stacks/collections_service_stack.py
---

# Collections dynamic rules

## Overview

A collection with membership type `dynamic` or `hybrid` fills itself from rules. A rule is a list
of conditions on fields of the asset search document. The service compiles the active rules of a
collection into asset index queries, collects the matching asset ids, and reconciles the
collection's items against that set. A caller can preview a rule, evaluate a collection on demand,
or leave evaluation to the rule evaluator worker.

## Rules and behaviour

### Rules

- **Shape.** A rule has a name (at most 255 characters), a `rule_type`, a list of one to 20
  conditions, a logical operator (`AND` or `OR`, default `AND`) and an `is_active` flag (default
  true). A collection holds at most 20 rules.
- **Conditions.** A condition is `{field, operator, value}`. The field is an asset search
  document field, used as written. Operators are `equals`, `not_equals`, `contains`, `in`,
  `not_in`, `gt`, `gte`, `lt`, `lte` and `exists`. Every operator except `exists` requires a
  value. `in` and `not_in` accept a list or a single value.
- **Rule types.** `metadata`, `tag`, `type`, `date` and `composite` are accepted and behave the
  same: the conditions alone decide the match. `composite` is the default. `semantic` is a known
  type that the service refuses to create, update to or preview, with `VALIDATION_ERROR` and the
  message "Semantic rules are not available yet".
- **Compilation.** The operators map to these queries.

  | Operator | Query |
  |---|---|
  | `equals` | `term` on the field. |
  | `not_equals` | `must_not` of a `term`. |
  | `contains` | `match` on the field. |
  | `in` | `terms` on the field. |
  | `not_in` | `must_not` of a `terms`. |
  | `gt`, `gte`, `lt`, `lte` | `range` on the field. |
  | `exists` | `exists` on the field. |

  `AND` puts the clauses in `must`. `OR` puts them in `should` with a minimum of one. A rule
  whose conditions all fail to compile matches nothing.
- **Scope of a match.** The query runs against the tenant's asset documents of kind `asset`
  through the shared `content_indexes` helper. Segment documents never match. The helper adds no
  lifecycle filter, so an archived or trashed asset can match.
- **Update.** `PUT` `/collections/{collectionId}/rules/{ruleId}` changes the name, type, active flag,
  conditions or operator. A new `conditions` list replaces the old one. A change takes effect at the
  next evaluation. The call does not evaluate.
- **Delete.** Deleting a rule removes the rule record only.

### Preview

`POST` `/collections/{collectionId}/rules/preview` takes conditions, an operator, a type and a
`limit` (1 to 100, default 20). It requires the capability to read the collection. It changes
nothing. The response holds:

| Field | Meaning |
|---|---|
| `total_matches` | The matching asset ids that are not excluded. |
| `sample` | Up to `limit` of those ids, sorted. |
| `excluded_count` | The matches that an exclusion blocks. |
| `evaluated` | False when no search backend is configured. Then the counts are zero. |

A preview reads at most 10,000 matches, so `total_matches` never exceeds 10,000.

### Reconciliation

Reconciliation takes the set of matched asset ids and brings the collection in line with it.

1. Each matched asset id becomes the item key `ASSET#{assetId}`. A rule adds whole assets only.
2. Keys that are excluded are dropped from the matches.
3. Matched keys that are not items are added, in sorted order, at the next positions, with
   `added_via` set to `rule` and `added_by` set to the actor.
4. Items with `added_via` of `rule` that are not matched are removed.
5. Items added by hand, by a pipeline or by another source are never removed. A segment item is
   never touched.
6. The service adjusts `asset_count` by the net change, emits one `CollectionItemAdded` per added
   item and one `CollectionItemsRemoved` for the removals, and pushes
   `collections.rule_evaluated` when anything changed.

Removing a rule does not remove the items it added. The next evaluation does remove them when
another active rule exists and does not match them. When no active rule remains, evaluation
returns without reconciling, and rule-added items stay.

### Evaluation on demand

`POST` `/collections/{collectionId}/rules/evaluate` requires the capability to edit the collection.

- A `manual` collection fails with `VALIDATION_ERROR`.
- A collection with no active rule returns `{added: 0, removed: 0, total_matches: 0, evaluated: false}`.
- The call takes the evaluation lease. When another evaluation holds it, the call fails with
  `RULE_EVALUATION_IN_PROGRESS` (429). The lease expires after 300 seconds, and the call always
  releases it.
- The call returns `evaluated: false` and reconciles nothing when no search backend is
  configured, when an active rule is `semantic`, or when any rule matches more than 10,000 assets.
  A partial match set would otherwise delete every match beyond the cap.
- Otherwise it reconciles, writes `last_evaluated_at` and its own `match_count` on each rule, emits
  `DynamicRuleEvaluated` with `triggered_by` set to `manual`, and returns `added`, `removed`,
  `total_matches` and `evaluated: true`.
- When more than one rule is active, the event names no rule and sets the rule name to the count,
  for example `3 rules`.

### The rule evaluator worker

The worker `collections-rule-evaluator` has two triggers:

| Trigger | Payload | Scope |
|---|---|---|
| A schedule every 15 minutes | No tenant | Every non-manual, active collection of every tenant. |
| `AssetMetadataUpdated` from `media-lake.assets` | `tenant_id` in the detail | Every non-manual collection of that tenant. |

- The scheduled path lists collections through `infra/sweep.py`. That scan reads the whole table
  in pages of 200 rows examined, for at most 500 pages per run, and logs a warning when the
  budget ends. It always starts at the beginning of the table.
- The event path ignores which asset changed. Every metadata update of any asset triggers an
  evaluation of every dynamic and hybrid collection of its tenant, which lists the tenant's
  collections by scanning the table.
- A direct invocation may name `collection_ids` together with a tenant. Collection ids without a
  tenant are refused and counted as `RuleEvaluationMissingTenant`.
- For each collection the worker applies the same checks as an evaluation on demand and takes
  the same lease. When another evaluation holds the lease, it skips the collection without error.
- A failed rule query raises an error for that collection and reconciles nothing, because a
  partial match set would remove items that still match. The batch continues with the next
  collection, counts `RuleEvaluationFailed`, and reports `status` as `partial`.
- A semantic rule or a rule over the cap skips reconciliation for the collection, counts
  `RuleEvaluationSkipped` and is not an error.
- Each evaluation records `DynamicRuleEvaluated` with `triggered_by` set to `scheduler`,
  `asset_metadata_updated` or `event`, and the duration in milliseconds.

### Paging a large match

A match of more than 1,000 assets spans pages of 1,000 sorted by `doc_id`. The second page opens a
point-in-time view and the scan restarts under it. When a caller reconciles from the result and the
point-in-time view is unavailable, the scan fails instead of continuing without a snapshot.

## Interfaces

| Route | Permission |
|---|---|
| `GET` `/collections/{collectionId}/rules` | `collections:read` |
| `POST` `/collections/{collectionId}/rules` | `collections:update` |
| `PUT` `/collections/{collectionId}/rules/{ruleId}` | `collections:update` |
| `DELETE` `/collections/{collectionId}/rules/{ruleId}` | `collections:update` |
| `POST` `/collections/{collectionId}/rules/preview` | `collections:read` |
| `POST` `/collections/{collectionId}/rules/evaluate` | `collections:update` |

The routes are in [API](api.md). The `DynamicRuleEvaluated` event is in [events](events.md).

## Limits

| Limit | Value |
|---|---|
| Rules per collection | 20 |
| Conditions per rule | 20 |
| Matches read per rule | 10,000 (`RULE_MATCH_LIMIT`) |
| Preview sample | 1 to 100, default 20 |
| Evaluation lease | 300 seconds |
| Scheduled sweep | 500 pages of 200 rows per run |

## Related

- [Overview](overview.md)
- [Items and ordering](membership.md)
- [Search](../search/overview.md)
- [Assets](../assets/overview.md)
