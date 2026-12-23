# Remove Asset Relationship

Removes relationship edges between assets. **There is no undo**: the service keeps no history
of a removed edge.

## What it does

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

## Producer-owned edges

An edge a producer wrote carries `producer`. Today the only producer is `edl-parse`
(`edl:<edl id>`); hand-made edges have none. Each result entry names the edge's `producer`
(empty for a hand-made edge). A producer retires its own edges by writing its set again, so
removing one by hand may be undone by the producer's next write. The delete route has no
guard of its own; this node adds it.

## Settings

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

## Result

`result` holds `changed`, `unchanged` and `refused` (each entry has `asset_id`,
`target_asset_id`, `type`, `code`, `reason`; edges found also `relationship_id` and
`producer`), the three counts, `type`, `dry_run` and `items` (source assets whose edge was
removed or already gone).

Edges are removed as the service identity (`pipeline-node`), which holds `assets:delete`.
