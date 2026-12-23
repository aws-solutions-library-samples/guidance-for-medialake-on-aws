# Remove Asset Relationship

`remove-asset-relationship` · latest **1.0.0** · runs as `lambda`

Removes relationship edges between assets.

> Removes one edge per source asset and target. Refuses unclear matches and producer-owned edges. Tenant cap, dry run. No undo.

Removes relationship edges between assets. **There is no undo**: the service keeps no history
of a removed edge.

### What it does

For each source asset (`items`) and each `target_asset_id`, it lists the source's edges of
`type`, then removes the one edge to that target. It never removes "every edge of a type":
`type` and `target_asset_id` are required.

| Found | Result |
|---|---|
| No edge | `unchanged`, code `NO_SUCH_EDGE` |
| One edge | removed, `changed` |
| Several edges to the same target, no `relationship_id` | `refused`, code `AMBIGUOUS`, with `candidates` (the edge ids). Nothing is removed. Set `relationship_id` to pick one |
| One edge with a `producer` | `refused`, code `PRODUCER_OWNED`, unless `allow_producer_owned` is on |
| The edge vanished between the list and the delete | `unchanged` |

`relationship_id` picks one edge and works with one target.

### Producer-owned edges

An edge a producer wrote carries `producer`. Today the only producer is `edl-parse`
(`edl:<edl id>`); hand-made edges have none. Each result entry names the edge's `producer`
(empty for a hand-made edge). A producer retires its own edges by writing its set again, so
removing one by hand may be undone by the producer's next write. The delete route has no
guard of its own; this node adds it.

### Settings

| Setting | Meaning |
|---|---|
| `type` | The edge type. Required. |
| `target_asset_id` | An asset id or a list of ids. Required. |
| `relationship_id` | Picks one edge. Optional. |
| `allow_producer_owned` | Default off. |
| `max_items` | Lowers the tenant limit `maxItemsPerStateChange`. It counts source-and-target pairs and cannot raise the limit. |
| `dry_run` | Lists and reports what would be removed. Deletes nothing. |
| `fail_on_refused` | Fail the step after every pair was tried if any was refused. |
| `fail_when_empty` | Default on: no source assets fails the step. |

Over the limit the step fails before any call. The edge list of one asset is not paged; the
route returns every outgoing edge.

### Result

`result` holds `changed`, `unchanged` and `refused` (each entry has `asset_id`,
`target_asset_id`, `type`, `code`, `reason`; edges found also `relationship_id` and
`producer`), the three counts, `type`, `dry_run` and `items` (source assets whose edge was
removed or already gone).

Edges are removed as the service identity (`pipeline-node`), which holds `assets:delete`.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `items` |  | Source assets to remove edges from, from an upstream list or the run's own asset. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `result` |  | What changed, what was already so and what was refused. |
| `failure` |  | Emitted on a setup error, a limit breach, or a refusal when fail_on_refused is on. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `items` | Items | `json` | either |  | Assets or representations to act on. Empty reads the previous step's output. | Assets or representations to act on. Empty reads the previous step's output. |
| `type` | Relationship Type | `text` | config |  | For example derived_from or related_to. | The type of the edge to remove. |
| `target_asset_id` | Target Asset | `json` | either |  | Each source asset loses its edge of this type to each target. | The asset at the other end. One id or a list of ids. |
| `relationship_id` | Relationship ID | `text` | config |  | Without it, several matching edges are refused as AMBIGUOUS and the ids are listed. | Picks one edge when the type allows several between the same two assets. |
| `allow_producer_owned` | Remove Producer-Owned Edges | `boolean` | config | `false` | Off: refused as PRODUCER_OWNED. On: removed; the producer may add it back. | Remove edges a producer wrote, such as an EDL import. |
| `max_items` | Max Items | `number (integer)` | config |  | Fail when more items arrive. Can only go below the tenant limit. | Lowers the tenant limit for this step. It cannot raise it. |
| `dry_run` | Preview Only | `boolean` | config | `false` | Read only. Report what would change and write nothing. | Read only. Report what would change without writing. |
| `fail_on_refused` | Fail When Any Item Is Refused | `boolean` | config | `false` | Fail the step after all items were tried if any was refused. | Fail the step after every item was tried if any was refused. |
| `fail_when_empty` | Fail When No Items | `boolean` | config | `true` |  | Fail the step when no items are given (the default). Off: the step succeeds with an empty items list, zero counts and nothing changed. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-12-22 | feature | Initial release. Removes asset relationship edges, with a tenant item cap, a dry run, a producer-owned guard and per-item results. |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
