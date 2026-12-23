# Materialize Entity Graph

Turns ONE item of an analysis list into an entity plus its typed edges, resolving every shared endpoint from a lookup a preceding collect-entities step already produced. Designed as a map-items processor: because the shared entities and the asset-level edges are created in that pre-pass, the only writes here belong to this item, which is what makes write_scope=item_isolated a property rather than a hopeful label. Re-runnable by reading, not by hoping: the Entity Service mints a fresh relationship id for every link and enforces no uniqueness, so posting the same edge twice creates a second row and bumps both counters again — there is no 409 to catch. This node therefore reads the links already touching each source entity (one call per source, cached) and skips the ones present, while the root itself is keyed on a declared external id so a redrive finds it instead of creating a twin. Items that do not deserve an entity are walked past, not failed on: a partition covers everything, so on real material only a third of the segments are interviews and the rest are studio links, monologues, clips and silence. An edge whose endpoint is absent from the lookup is reported and skipped, never invented — the graph projection merges edges with MATCH/MATCH/MERGE, so a missing endpoint there is a silent no-op, and silence is the one outcome worth refusing. Knows nothing about interviews: the root, the gate and every edge are declared, so a preset serves another partition without a rebuild.
## Edge endpoints

Each side of an edge (`from`, `to`) takes exactly one of four forms:

| Form | Resolves to |
|---|---|
| *omitted*, or `{root: true}` | this item's own root entity |
| `{asset: true}` | the run's subject asset |
| `{entityIdPath: "<path>"}` | an entity id the source object **already holds** |
| `{lookupKey, namePath}` | an entity resolved **by name** through the collect-entities lookup |

Use `entityIdPath` for anything an upstream resolver has already identified — the people a
face pipeline bound to a `personId`, the speakers a diarization identified. Resolving by name
is the wrong tool there: it cannot tell two people with one name apart, and it mints a second entity for every
spelling or casing variant of a name that is already resolved.

It is also the only form that is **unconditionally Map-safe on a shared target**. A
`lookupKey` endpoint is find-or-create, so several iterations reach one entity at once, all
read "not linked", and all create it. A known id has no create step to race on. (A
`lookupKey` endpoint is still correct whenever the entity is unique to the item; the
pre-pass that sees the whole list is where shared ones belong.)

An `entityIdPath` that resolves to nothing means the resolver named nobody there. That is a
fact about the material, not a defect, and it is reported the same way an absent name is:
not at all.

### An unrecognised endpoint key is refused

Left open, a side like `{"entityId": "p-1"}` would fall through to the no-name branch and
produce no edge, no finding and no error, and the graph would simply miss a link nobody
would ask after. Two checks close it: `additionalProperties: false` on `from`, `to` and the
edge entry itself stops it when a pipeline is saved, and the handler refuses an endpoint that
declares keys none of which is an endpoint form, which covers a config built any other way.
A test asserts the schema and the handler agree on the closed set, because two statements
of one set drift — and the drift that matters is silent: a form the schema allows and the
handler does not.

An endpoint that declares **nothing** (`{}`) is still not a finding. That is the same line
the node already drew between a name nobody supplied and a name that will not resolve: a
key that is present and unrecognised is a statement that failed to parse, while an absent
one is no statement at all.

The closed schema also declares `itemMetadataPaths`, which the shipped edges use.

**Link metadata keys must be declared.** The keys an edge writes (`metadata`, the targets of
`metadataPaths` and of `itemMetadataPaths`) go onto the link as they are, and the Entity Service
refuses a key the relationship type does not declare (`ENT_EDGE_METADATA_INVALID`). It accepts the
fields the type declares plus the platform keys (`startTime`, `endTime`, `startDate`, `endDate`,
`parts`, `guestStartTime`, `positionIdentity`, `sourceAssetId`, `hourAssetId`, `live`, `confidence`,
`evidenceModality`). A key spelled differently fails the item. Declare a new key as a field of the
relationship type before an edge sends it; a test walks every shipped preset and pipeline against
the shipped types.

`supersededBy`, `root.onlyWhen`, per-edge `onlyWhen` and `root.matchWindow` (below) are all opt-in.

## Writes, retries and failures

The root entity and every link are sent through `POST /entities/batch`. You never type a `batchId`,
`expectedVersion` or `$ref`: the node chunks at 100 operations, derives each `batchId` from the
run, this step and the chunk number, and carries the pipeline run as provenance, so Activity on
each entity shows the run and step that wrote it.

**24-hour replay window.** Re-running the same pipeline run (a redrive or a Step Functions retry)
replays what the service already applied instead of writing it again, and reports those links as
existing. The service remembers this for 24 hours. After that there is no replay guarantee.

**Status.** If every operation is applied or replayed the node succeeds. Operations the service
did not get to are resubmitted automatically (up to three requests per chunk) and only those are
sent again. If any operation is rejected, or some are still not attempted after the resubmits,
the node fails and the error lists every problem operation: ref, operation, entity, status, code
and a plain-language cause.

## Superseded edges

An edge entry may declare `supersededBy`, a list of relationship type ids. A planned edge from that entry is dropped when the item's plan also links the same two entities with one of those types, and counted in `edges_superseded` (in the output only when an edge declares the option). The web-verified lower-third uses it so an interview that features a person (`has-participant`) does not also merely mention them.

## Asset edges without a root

`root.onlyWhen` and a per-edge `onlyWhen` take the `{path, equals}` form of the node-level
gate and are evaluated on the item.

- An item that fails `root.onlyWhen` becomes no entity: nothing is looked up or created.
  Every edge with a root side is skipped and counted in `edges_without_root` (once per edge
  and source). Edges from `{asset: true}` are still planned, superseded and written. A
  monologue or a programme frame can therefore carry its own timed asset `mentions` edges,
  with `startTime`/`endTime` from `itemMetadataPaths`, without becoming an interview. The
  item returns `skipped: false` with an empty `entity_id`.
- An edge whose `onlyWhen` fails on the item is not planned, so it neither writes nor
  supersedes anything for that item.

The output carries `edges_without_root` and `root_skipped` only when `root.onlyWhen` is
declared. A malformed value is fatal before any Entity Service call. The node-level
`onlyWhen` is separate. Without these options every item gets a root and every edge
applies, which a side-by-side test checks on the preset and on the web-verified lower-third
config.

## Re-runs that move the item

A root found by its external id is the same item on every run. When the external id
comes from a time the run produces itself, such as an interview's start in a model-made
partition, a re-run that places the interview a few seconds differently would create a
second interview and add every windowed asset link again beside the old one.
`root.matchWindow` stops that:

```json
"matchWindow": {"relationshipType": "contains-interview", "startPath": "start_time",
                "endPath": "end_time", "minOverlap": 0.5}
```

- With no root holding the exact external id, the asset's existing `relationshipType`
  links are read, and the root whose link window overlaps the item's window by more than
  `minOverlap` (intersection over union, best first) is reused. 0.5 is the lowest value
  accepted: above it, two items of one partition, which do not overlap, can never claim the
  same root, so parallel Map chunks need no coordination.
- A reused root (exact or by window) takes this run's name, written first in the edge batch.
  Its id and external id stay.
- Planned asset links whose window is the item's window replace the asset's links of the
  same type and target that carry an earlier window of the item (`edges_moved`): the reused
  root's previous window, or any window overlapping the item's by more than `minOverlap`. That
  includes items without a root (`root.onlyWhen`), such as a programme's opening or sign-off.
  Only links this pipeline wrote (their provenance actor) move; another producer's links, and
  links timed otherwise, such as an on-screen card's frame time, are not touched.
- The output adds `root_match` (`exact`, `window` or `created`), `root_window_overlap`,
  `root_renamed` and `edges_moved`. It needs `assetId`; a malformed value is fatal before any
  Entity Service call.

Not covered: a root from an earlier run that no item matches stays, with its links.

## 1.17.0

Both lines in one handler: 1.16.0 with main's 1.6.0 options. `edges[].supersededBy`,
`root.onlyWhen` and `edges[].onlyWhen` are ported as 1.6.0 wrote them. `root.matchWindow`
uses the same window matcher as `root.matchOverlapping`, keeps 1.6.0's short-item guard
(`{externalId}~{end}`) and the rename of a reused root, and moves the item's
earlier-window asset links this pipeline wrote through the `replaceOverlapping` removal.
Edge batches write a rename, then removals, then links; service-failure rejections are
retried. A configuration without these options behaves as 1.16.0.
