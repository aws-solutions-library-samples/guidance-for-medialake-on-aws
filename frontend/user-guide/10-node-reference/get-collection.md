# Get Collection

`get-collection` · latest **1.0.0** · runs as `lambda`

> Reads one collection: its name, description, type, owner, metadata, item count and version.

Reads one collection through the Collections API (`GET /v1/collections/{id}`).

The output carries the whole collection as `collection`, plus `collection_id`, `name`, `version` and `metadata` at the top level so a later node can address them without a path into `collection`.

A collection the pipeline cannot read is refused the same way as one that does not exist ("You don't have access to this resource, or it doesn't exist"), so the node fails permanently either way.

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
| `collection` |  | The collection, plus collection_id, name, version and metadata at the top level. |
| `failure` |  | Structured NodeError when the Collections API refuses the call or is unreachable. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `collectionId` | Collection | `text` | either |  |  | The collection's id. Empty reads collection_id from the upstream node's output. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-12-14 | feature | Initial release. Reads one collection: its name, description, type, owner, metadata, counts and version. |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
