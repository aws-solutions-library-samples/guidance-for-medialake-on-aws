# Update Collection Item

`update-collection-item` · latest **1.0.0** · runs as `lambda`

> Moves an item within a collection, or gives a segment item a new range.

Changes one item (`PATCH /v1/collections/{id}/items/{refKey}`).

- **Move**: put the item after one neighbour, before another, or between the two. Only *After* sends it to the end; only *Before* sends it to the start.
- **Set Range**: give a segment item a new start and end in seconds. The new range keeps the old one's place in the order. The item's reference key changes with its range, so use `ref_key` from the output afterwards.

Item is a reference key (`ASEG#...`), or any item or reference the node can read.

### Who the step acts as

The step reaches the collections its actor can, decided for every call:

| When | The step acts as | It reaches |
|---|---|---|
| A signed-in person started the run (a manual run, a run from the bin, a Re-run, a test) | That person | What that person can |
| Nobody started it, and the pipeline has a **Run as** user | That user | What that user can |
| Nobody started it, and the pipeline has a **Run as** team | That team, as a member | What the team owns or is shared |
| Otherwise | The pipeline itself | Collections shared with everyone, to read, change and delete |

A collection the actor cannot reach is refused the same way as one that does not exist: the
step fails with "You don't have access to this resource, or it doesn't exist" (HTTP 403 from the
API's authorizer, 404 from the service itself). The
actor's access is read at the time of the call, so access that was removed stops working in
runs already in flight. A person who is a tenant admin does not pass that on: the step
reaches what they own or are shared, not every collection.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `upstream_result` |  | Output from the upstream node. May carry collection_id, items or rows the Source Path parameters read. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `item` |  | collection_id, action, ref_key (after the change) and the API's result. |
| `failure` |  | Structured NodeError when the Collections API refuses the call or is unreachable. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `collectionId` | Collection | `text` | either |  |  | The collection's id. Empty reads collection_id from the upstream node's output. |
| `item` | Item | `json` | either |  |  | The item to change: a reference key, a collection item or a reference. Empty reads Item Source Path. |
| `itemSourcePath` | Item Source Path | `text` | config |  |  | Dot-path into the upstream output to the item, read when Item is empty. |
| `action` | Action | `select` | config | `move` |  | What to change. |
| `after` | After | `text` | config |  |  | Move: the reference key of the item that must come before this one. |
| `before` | Before | `text` | config |  |  | Move: the reference key of the item that must come after this one. |
| `startSeconds` | Start (seconds) | `number` | config |  |  | Set range: the new start. |
| `endSeconds` | End (seconds) | `number` | config |  |  | Set range: the new end, after the start. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-12-14 | feature | Initial release. Moves an item within a collection, or gives a segment item a new range. |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
