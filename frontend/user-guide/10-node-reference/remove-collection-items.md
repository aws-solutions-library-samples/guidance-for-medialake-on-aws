# Remove Collection Items

`remove-collection-items` · latest **1.0.0** · runs as `lambda`

> Removes items from a collection by reference key, asset id or reference. The assets themselves are untouched.

Removes items by hand (`POST /v1/collections/{id}/items/remove`), 250 to a call.

An entry is a reference key, an asset id, a reference, or a collection item, as for Add Collection Items. Removing an item a rule feeds marks it *excluded* so the rule does not add it back; it can be restored. Removing what is not a member is `skipped`, so a retry converges. The assets and entities themselves are never changed.

Set **Remove All** to empty the collection: the node lists its items and removes every one, up to Max Items.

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
| `removed` |  | collection_id, results, summary {removed, skipped, failed} and ref_keys. |
| `failure` |  | Structured NodeError when the Collections API refuses the call or is unreachable. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `collectionId` | Collection | `text` | either |  |  | The collection's id. Empty reads collection_id from the upstream node's output. |
| `items` | Items | `json` | either |  |  | What to use, as a JSON list. Each entry is an asset id, a reference ({kind: asset \| asset_segment \| entity, ...}), a collection item, or an object with assetId (or entityId) and an extent or start/end in seconds. Empty reads Items Source Path. |
| `itemsSourcePath` | Items Source Path | `text` | config |  |  | Dot-path into the upstream output to a list of items, read when Items is empty. A row with a start and end in seconds and no asset id is a part of the run's subject asset. |
| `removeAll` | Remove All | `boolean` | config | `false` |  | Remove every item of the collection, up to Max Items. Ignores Items. |
| `maxItems` | Max Items | `number (integer)` | config | `1000` |  | Most items Remove All removes (1-5000). |
| `failOnItemErrors` | Fail On Item Errors | `boolean` | config | `true` |  | Fail the step when any entry could not be removed. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-12-14 | feature | Initial release. Removes items from a collection by reference key, asset id or reference. |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
