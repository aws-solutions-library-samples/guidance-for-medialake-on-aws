---
type: Domain Topic
title: Collections rules
description: How a collection rule is stored and registered as a saved match in Search, how hits, misses and backfills become item inclusions, and how a rule is synced, changed and deleted.
status: draft
owners:
- media-platform
sources:
- id: collections-rules-service
  title: backend/src/collections/domain/rules_service.py
  resource: ../../../backend/src/collections/domain/rules_service.py
- id: collections-rules-consumer
  title: backend/src/collections/domain/rules_consumer.py
  resource: ../../../backend/src/collections/domain/rules_consumer.py
- id: collections-rules-routes
  title: backend/src/collections/api/routes/rules.py
  resource: ../../../backend/src/collections/api/routes/rules.py
- id: collections-saved-match-worker
  title: backend/src/collections/workers/saved_match/handler.py
  resource: ../../../backend/src/collections/workers/saved_match/handler.py
- id: collections-search-client
  title: backend/src/collections/infra/search_client.py
  resource: ../../../backend/src/collections/infra/search_client.py
- id: collections-rule-job-queue
  title: backend/src/collections/infra/rule_job_queue.py
  resource: ../../../backend/src/collections/infra/rule_job_queue.py
- id: collections-aux-repositories
  title: backend/src/collections/infra/aux_repositories.py
  resource: ../../../backend/src/collections/infra/aux_repositories.py
- id: collections-item-transitions
  title: backend/src/collections/domain/item_transitions.py
  resource: ../../../backend/src/collections/domain/item_transitions.py
- id: collections-stack
  title: infra/stacks/collections_service_stack.py
  resource: ../../../infra/stacks/collections_service_stack.py
---

# Collections rules

## Overview

A [collection rule](../../GLOSSARY.md) lets a collection fill itself. The rule document, a
condition on assets or entities, belongs to Search. Collections stores it unchanged on a rule row
and never interprets it. Search stores the rule as a saved match, runs it against every document
that changes, and reports hits and misses as events. Collections turns each report into an
inclusion on an item row. A collection can hold items added by hand and items added by rules at
the same time.

## Rules and behaviour

### The rule row and its states

A rule row holds the document, a `ruleVersion` that rises when the document changes, a state, and
the saved match and backfill that Search reported. Search stores the saved match under the handle
`collection:{collectionId}:rule:{ruleId}`.

```mermaid
stateDiagram-v2
    [*] --> pending: create
    pending --> backfilling: Search accepts the saved match
    pending --> failed: Search is unreachable or fails
    backfilling --> ready: the backfill completes
    ready --> pending: document change or sync now
    failed --> pending: sync now
    backfilling --> pending: document change or sync now
    pending --> deleting: delete
    backfilling --> deleting: delete
    ready --> deleting: delete
    failed --> deleting: delete
    deleting --> [*]: the items are released
```

The diagram shows the states of a rule row. The relay publishes `CollectionRuleStateChanged` on
each change of state or version, and a final event with state `deleted` when the row goes.

| State | Meaning |
|---|---|
| `pending` | The row is saved and Search has not yet accepted it. |
| `backfilling` | Search accepted it and is reporting matches of existing documents. |
| `ready` | The last backfill completed and its sweep ran. Later changes arrive as hits and misses. |
| `failed` | Search refused or could not be reached. `error` names the cause. A sync retries. |
| `deleting` | The saved match is gone and a job is releasing the items. |

### Creating a rule

`POST /collections/{id}/rules` takes a `name` (at most 255 characters) and a `document`. The
caller needs the `editor` level and the collection must be active.

1. The service writes the rule row in state `pending` with `ruleVersion` 1. The same transaction
   raises the collection's `rule_count`, and it refuses the write at 20 rules with
   `RULE_LIMIT_EXCEEDED`, so concurrent creates cannot pass the limit.
2. It calls Search, `PUT /search/saved-matches/{ownerRef}`, signed as the Collections service. Search
   validates the document, stores the saved match, starts a backfill and answers with the saved
   match id and the backfill id.
3. The row becomes `backfilling` and the response is 201 with the row.

If Search rejects the document, the call fails with `VALIDATION_ERROR` and `details.violations`
names each path, and the row is not kept. If Search answers with another client error, such as
`SAVED_MATCH_LIMIT_EXCEEDED` for a tenant at its limit, the row is marked `failed` and the call
fails with Search's own code. If Search cannot be reached or answers with a server error, the row
is marked `failed` with the cause and the response is still 201, showing the failed rule.

The field catalog that a document may use is Search's: `GET /search/rule-fields`. A rule matches
assets and entities. It never matches a segment of an asset.

### Previewing a rule

`POST /collections/{id}/rules/preview` takes a `document` and answers with the target and the count
of documents it matches now. Search counts and nothing is stored. The caller needs `editor`,
because a count over the whole tenant is not something a reader of the collection is entitled to.
A Search failure that is not a rejection gives `SEARCH_UNAVAILABLE`.

### Changing a rule

`PATCH /collections/{id}/rules/{ruleId}` takes a `name`, a `document`, or both, and an optional
`expectedRuleVersion`. A rename writes the row and nothing else. A document that differs from the
stored one raises `ruleVersion`, registers the saved match again and starts a backfill, as a
create does. A rule in state `deleting` fails with `RULE_DELETING`.

### Syncing a rule

`POST /collections/{id}/rules/{ruleId}/backfill` answers 202 and runs a new backfill, which repairs
drift and retries a failed rule. The row goes to `pending` with no backfill id while the request is
in flight. If Search does not hold the saved match (404), or the rule never registered, the
service registers it again.

### Deleting a rule

`DELETE /collections/{id}/rules/{ruleId}?items=keep|remove` (`keep` by default) answers 202.

1. The service deregisters the saved match in Search first. If that fails, nothing has changed and
   the call fails with `SEARCH_UNAVAILABLE`.
2. It sets the row to `deleting` with the mode and a checkpoint, and queues a delete job on the
   saved-match queue with a delay of 15 seconds, so a hit read just before the change finishes its
   write inside the window.
3. The job pages the collection's item rows, 100 at a time. With `keep`, each item that the rule
   included gets `manual` in the write that removes the rule inclusion, so the item stays and its
   presence does not change. An item the person excluded does not become manual. With `remove`,
   the rule inclusion goes and a row with nothing left is deleted.
4. The job saves its checkpoint on the rule row after every page, queues its own continuation when
   the invocation runs out of time, and deletes the rule row when the last page is done.

Calling delete again on a `deleting` rule deregisters again and queues the job again, which
resumes from the checkpoint.

### Applying Search's events

Search publishes `SavedMatchHit`, `SavedMatchMiss`, `SavedMatchBackfillCompleted` and `SavedMatchFailed` with source
`media-lake.search`. A rule on the event bus delivers them to the saved-match queue, and the
consumer applies them for the tenant that each event names.

- **Hit.** Set `rule:{ruleId}` on the item, creating the row if needed, with the event's `docSeq`.
  A hit older than the stored inclusion keeps the newer sequence number. A hit never clears an
  exclusion. A new item takes a time-ordered [order key](membership.md#order).
- **Failed.** Search could not validate the stored rule. The rule moves to `failed` with
  `failureReason` (`FIELD_REMOVED`, or `RULE_INVALID`) and `failedFields`, which the rules API
  returns. While a rule is failed this way, its hits, misses and backfill completions are ignored, so
  it adds no items and cannot become `ready`. The UI shows "Fix or delete this rule" and no retry.
  Editing the rule to valid fields registers a new version and clears the failure; deleting it
  removes it.
- **Miss.** Drop `rule:{ruleId}` unless its stored sequence number is newer than the miss's `docSeq`.
- **Fencing.** An event is ignored when the rule row does not exist, when the rule is `deleting`,
  or when its `savedMatchVersion` is older than the row's `ruleVersion`. A document that is neither
  an asset nor an entity makes the record fail rather than disappear.
- **Completion.** The completion counts only when its version equals the row's and its `backfillId`
  is the one the row waits for. A completion that arrives while the row is still `pending`, or for
  a version the row has not reached, fails the record so that it is redelivered. A counted
  completion sets `ready`, records the hit count and the time, and starts the sweep.
- **Sweep.** The sweep pages the item rows and removes every `rule:{ruleId}` inclusion written for
  an older rule version, so only what the new backfill confirmed remains. A partial read of the
  backfill therefore never removes an item. The sweep saves a checkpoint after every page and queues
  its own continuation when time runs out. At the end it records `inclusionCount` and `drift`, the
  absolute difference between the reported hit count and the inclusions found. A failed backfill
  sweeps nothing.

Every write is a conditional transition of one row, so a duplicate or reordered event is harmless.

### Repair

A rule shows its state, `lastBackfill` and, while a job runs, `progress` with the counts of items
processed, removed and kept. "Sync now" is the repair. The consumer reports `RuleDriftCount`, and
nothing runs on a schedule.

## Interfaces

| Route | Permission | Collection level |
|---|---|---|
| `GET /collections/{id}/rules` | `collections.rules:list` | `viewer` |
| `POST /collections/{id}/rules` | `collections.rules:write` | `editor` |
| `POST /collections/{id}/rules/preview` | `collections.rules:list` | `editor` |
| `PATCH /collections/{id}/rules/{ruleId}` | `collections.rules:write` | `editor` |
| `DELETE /collections/{id}/rules/{ruleId}` | `collections.rules:write` | `editor` |
| `POST /collections/{id}/rules/{ruleId}/backfill` | `collections.rules:write` | `editor` |

A rule response carries `ruleId`, `collectionId`, `name`, `document`, `ruleVersion`, `state`,
`savedMatchId`, `backfillId`, `error`, `lastBackfill`, the audit fields and, when set,
`deleteItems` and `progress`. The routes are in [API](api.md). Search's saved-match routes are in
the [Search API](../search/api.md), and the events in [events](events.md).

## Errors

| Code | Status | Condition |
|---|---|---|
| `COLLECTION_NOT_FOUND` | 404 | The collection does not exist, is deleted, or the caller cannot read it. |
| `FORBIDDEN` | 403 | The caller can read the collection and is below `editor`. |
| `RULE_NOT_FOUND` | 404 | The collection has no such rule. |
| `RULE_LIMIT_EXCEEDED` | 409 | The collection holds 20 rules. |
| `RULE_DELETING` | 409 | The rule is being deleted. |
| `VERSION_CONFLICT` | 409 | `expectedRuleVersion` is stale, or the rule changed during the call. |
| `VALIDATION_ERROR` | 400 | Search rejected the document (`details.violations`), the name is too long, a patch names nothing, or `items` is neither `keep` nor `remove`. |
| `SAVED_MATCH_LIMIT_EXCEEDED` | 409 | Search refuses a new saved match because the tenant is at its limit. |
| `SEARCH_UNAVAILABLE` | 502 | Search could not be reached for a preview, or to deregister a rule being deleted. |

## Limits

| Limit | Value |
|---|---|
| Rules per collection | 20 |
| Rule name | 255 characters |
| Delay before the first slice of a delete job | 15 seconds |
| Item rows per page of a sweep or delete job | 100 |
| Time kept back from the function timeout to save a checkpoint | 30 seconds |

Search enforces the limits of the document and the number of saved matches per tenant.

## Related

- [Overview](overview.md)
- [Items and ordering](membership.md)
- [Events](events.md)
- [Search](../search/overview.md)
