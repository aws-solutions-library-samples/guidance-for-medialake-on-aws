---
type: Domain Topic
title: Collections actions
description: How a collection type configures actions in the toolbar, item menu and bulk bar, and how running an action checks the caller before it starts a pipeline or returns an in-app route.
status: draft
owners:
- media-platform
sources:
- id: collections-type-actions
  title: backend/src/collections/domain/type_actions.py
  resource: ../../../backend/src/collections/domain/type_actions.py
- id: collections-actions-service
  title: backend/src/collections/domain/actions_service.py
  resource: ../../../backend/src/collections/domain/actions_service.py
- id: collections-actions-routes
  title: backend/src/collections/api/routes/actions.py
  resource: ../../../backend/src/collections/api/routes/actions.py
- id: collections-pipelines-client
  title: backend/src/collections/infra/pipelines_client.py
  resource: ../../../backend/src/collections/infra/pipelines_client.py
- id: collections-models
  title: backend/src/collections/domain/models.py
  resource: ../../../backend/src/collections/domain/models.py
- id: collections-stack
  title: infra/stacks/collections_service_stack.py
  resource: ../../../infra/stacks/collections_service_stack.py
- id: api-stack
  title: infra/stacks/api_stack.py
  resource: ../../../infra/stacks/api_stack.py
---

# Collections actions

## Overview

A collection action is configuration on a [collection type](types.md): one entry in a slot that
the interface draws as a button. The `toolbar` slot acts on the whole collection. The `itemMenu`
slot acts on one item and the `bulkBar` slot on a selection. An action either starts a pipeline or
opens an in-app route. Collections runs nothing itself. It checks the caller, validates the
selection and then asks Pipelines to start the run as that caller. Behaviour that happens without
a person pressing a button belongs to Pipelines, which can start a pipeline on a Collections
event.

## Rules and behaviour

### Configuring actions

The `actions` field of a type holds three lists, `toolbar`, `itemMenu` and `bulkBar`, validated
when the type is written, so a stored type never holds an action that the run call has to doubt.

| Field | Rule |
|---|---|
| `id` | A lower-case slug of at most 64 characters, unique across the whole type. |
| `labelKey`, `label` | At least one. A translation key of at most 200 characters, or plain text of at most 100. |
| `icon` | An optional lower-case icon name. |
| `requires` | A permission such as `collections:read`. It names the capability the caller needs. |
| `target.kind` | `pipeline` or `link`. |
| `target.pipelineId` | Required for a pipeline, at most 128 characters. |
| `target.input` | For a pipeline, `collection` (the default) or `items`. |
| `target.route` | Required for a link: an in-app path that starts with a single `/`, at most 512 characters. |

A slot holds at most 10 actions. An unknown slot or field, a link target with a pipeline field and
a pipeline target with a route are all refused with `INVALID_ACTION`, and the message names the
path of the offending field.

### Running an action

`POST /collections/{id}/actions/{actionId}/run` takes an optional `itemRefs`, a list of item ref
keys. The route permission is `collections:read`. The service then checks, in this order:

1. The caller can read the collection, or the call fails with `COLLECTION_NOT_FOUND`. The
   collection's type must have an action with this id, or the call fails with
   `ACTION_NOT_FOUND`.
2. The caller satisfies the action's `requires` twice over: the caller holds the permission, and
   the caller's level on this collection covers it. Read permissions need `viewer`. The item
   permissions that add and remove items need `contributor`. The permissions that update the
   collection or write rules need `editor`. The grant permissions need `admin`.
   `collections:delete` needs the right to delete. `collections:admin` needs the tenant admin
   role. A permission that is not in this list is refused, so an action can only ask for what the
   service understands. Failure gives `FORBIDDEN`.
3. An action that works on items, which is every `itemMenu` and `bulkBar` action and any toolbar
   action with `input: items`, also needs the caller to hold `collections.items:list`.
4. A `link` action answers at once with its route and calls nothing: `200 {"route": ...}`.
5. For a pipeline action the selection must fit the action. Item refs sent to an action that does
   not take them, or no refs sent to one that needs them, fail with `INVALID_ITEM_REFS`. More than
   250 refs fail with `BATCH_TOO_LARGE`. Every ref must be a present item of the collection, or the
   call fails with `INVALID_ITEM_REFS` and `details.refKeys` lists the missing ones.
6. The caller must hold `pipelines:execute`, or the call fails with `FORBIDDEN` before Pipelines is
   asked.

The service then calls Pipelines, `POST /pipelines/{pipelineId}/executions`, with the input
`{collectionId, itemRefs, assetIds}`. `itemRefs` and `assetIds` are present only for a selection,
and `assetIds` lists each asset that an item is or lies in. The call is signed as the Collections
service and carries the headers `X-On-Behalf-Of-User`, with the caller, and
`X-On-Behalf-Of-Permissions`, with `pipelines:execute` only. Pipelines therefore authorizes the
run on what the caller may do. The answer is 202 with `executionId`, or `runGroupId` for a bulk
selection, which the interface follows with its pipeline run components.

Pipelines' answers map to errors: 403 becomes `FORBIDDEN`, 404 becomes `ACTION_PIPELINE_NOT_FOUND`,
any other client error becomes `ACTION_PIPELINE_REJECTED` with Pipelines' code in `details.code`,
and anything else, including no answer within 10 seconds, becomes `PIPELINES_UNAVAILABLE`.

The check on the collection happens before the run starts, so a pipeline never receives a
`collectionId` that its caller could not read.

## Interfaces

| Route | Permission |
|---|---|
| `POST /collections/{id}/actions/{actionId}/run` | `collections:read`, then the action's `requires` and `pipelines:execute` |

The route is in [API](api.md). The identity `collections-service` holds the capability
`pipelines:execute` in its ceiling, which Pipelines intersects with the caller's own permissions.

## Errors

| Code | Status | Condition |
|---|---|---|
| `COLLECTION_NOT_FOUND` | 404 | The collection does not exist or the caller cannot read it. |
| `ACTION_NOT_FOUND` | 404 | The type has no action with this id. |
| `FORBIDDEN` | 403 | The caller lacks `requires`, `collections.items:list` or `pipelines:execute`, or Pipelines refused. |
| `INVALID_ITEM_REFS` | 400 | The selection does not fit the action, or names items that are not present. |
| `BATCH_TOO_LARGE` | 400 | More than 250 item refs. |
| `ACTION_PIPELINE_NOT_FOUND` | 404 | The action's pipeline does not exist. |
| `ACTION_PIPELINE_REJECTED` | 400 | Pipelines rejected the run. |
| `PIPELINES_UNAVAILABLE` | 502 | Pipelines could not be reached or failed. |
| `INVALID_ACTION` | 400 | A type's action configuration is invalid. |

## Limits

| Limit | Value |
|---|---|
| Actions per slot | 10 |
| Item refs per run | 250 |
| Label | 100 characters |
| Label key | 200 characters |
| Route | 512 characters |
| Pipeline id | 128 characters |
| Pipelines call timeout | 10 seconds |

## Related

- [Overview](overview.md)
- [Types](types.md)
- [Items and ordering](membership.md)
- [Pipelines](../pipelines/overview.md)
