# List Collections

`list-collections` · latest **1.0.0** · runs as `lambda`

> Lists the collections the pipeline can read, filtered by parent, type, owner or name.

Lists collections (`GET /v1/collections`), following the cursor until Max Collections is reached.

`collections` is the list, in the order the API sorts it. `collection_ids` is the same list as ids, `count` its length and `truncated` says more existed than Max Collections. `collections` is also what Map Items iterates by default.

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
| `collections` |  | collections, collection_ids, count and truncated. |
| `failure` |  | Structured NodeError when the Collections API refuses the call or is unreachable. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `parentId` | Parent | `text` | either |  |  | Only the direct children of this collection. |
| `rootOnly` | Top Level Only | `boolean` | config | `false` |  | Only collections with no parent. |
| `typeId` | Type | `text` | config |  |  | Only collections of this collection type. |
| `ownerId` | Owner | `text` | config |  |  | Only collections owned by this user or team id. |
| `search` | Name Contains | `text` | config |  |  | Only collections whose name matches this text. |
| `sort` | Sort | `select` | config | `-updatedAt` |  | How the API orders the list. |
| `maxCollections` | Max Collections | `number (integer)` | config | `100` |  | Most collections to return (1-1000). |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-12-14 | feature | Initial release. Lists the collections the pipeline can read, filtered by parent, type, owner or name. |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
