# Materialize Entity Graph

`materialize-entity-graph` · latest **1.0.0** · runs as `lambda`

> Turns one analysis item into an entity and its typed edges from a collect-entities lookup; applies a live hour's outbox actions; or reconciles a whole asset with a run's items.

Turns ONE item of an analysis list into an entity plus its typed edges, resolving every shared endpoint from a lookup a preceding collect-entities step already produced. Designed as a map-items processor: because the shared entities and the asset-level edges are created in that pre-pass, the only writes here belong to this item, which is what makes write_scope=item_isolated a property rather than a hopeful label. Re-runnable by reading, not by hoping: the Entity Service mints a fresh relationship id for every link and enforces no uniqueness, so posting the same edge twice creates a second row and bumps both counters again — there is no 409 to catch. This node therefore reads the links already touching each source entity (one call per source, cached) and skips the ones present, while the root itself is keyed on a declared external id so a redrive finds it instead of creating a twin. Items that do not deserve an entity are walked past, not failed on: a partition covers everything, so on real material only a third of the segments are interviews and the rest are studio links, monologues, clips and silence. An edge whose endpoint is absent from the lookup is reported and skipped, never invented — the graph projection merges edges with MATCH/MATCH/MERGE, so a missing endpoint there is a silent no-op, and silence is the one outcome worth refusing. Knows nothing about interviews: the root, the gate and every edge are declared, so a preset serves another partition without a rebuild.
### Edge endpoints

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

#### An unrecognised endpoint key is refused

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

### Writes, retries and failures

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

### Superseded edges

An edge entry may declare `supersededBy`, a list of relationship type ids. A planned edge from that entry is dropped when the item's plan also links the same two entities with one of those types, and counted in `edges_superseded` (in the output only when an edge declares the option). The web-verified lower-third uses it so an interview that features a person (`has-participant`) does not also merely mention them.

### Asset edges without a root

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

### Re-runs that move the item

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

### 1.17.0

Both lines in one handler: 1.16.0 with main's 1.6.0 options. `edges[].supersededBy`,
`root.onlyWhen` and `edges[].onlyWhen` are ported as 1.6.0 wrote them. `root.matchWindow`
uses the same window matcher as `root.matchOverlapping`, keeps 1.6.0's short-item guard
(`{externalId}~{end}`) and the rename of a reused root, and moves the item's
earlier-window asset links this pipeline wrote through the `replaceOverlapping` removal.
Edge batches write a rename, then removals, then links; service-failure rejections are
retried. A configuration without these options behaves as 1.16.0.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `item` |  | The chunk this iteration received. A map-items processor is handed {items, chunk_index, ...}, so itemPath is normally 'items.0' with chunk_size 1. A verbatim JSON string is parsed automatically. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `materialized` |  | Item mode: {skipped, entity_id, entity_type_id, name, external_id, created, updated, edges_created, edges_existing, edges_replaced, edges_unresolved[{relationship_type, from, to, missing}], targets_described{written, unchanged, human_edit, failed}, service_calls}. Actions mode: {mode: 'actions', applied[action id], failed[{id, kind, status, code, message}], results{action id: {...}}, service_calls}. Reconcile mode: {mode: 'reconcile', skipped, skipped_reason, roots_current, roots_retired[entity id], participants_removed, appearances_removed, appearances_added, on_screen_removed, described{written, kept, failed}, service_calls}. Also takes the options (edges[].supersededBy, edges[].onlyWhen, root.onlyWhen, root.matchWindow) and their keys: edges_superseded, edges_without_root and root_skipped, root_match, root_window_overlap, root_renamed and edges_moved, each only when its option is declared. |
| `failure` |  | Structured NodeError when the item cannot be resolved, the root has no name or no external id, or the Entity Service rejects a create or a link. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `mode` | Mode | `select` | config | `item` |  | 'item' (default): materialise the one item at itemPath. 'actions': the value at itemPath is a list of outbox actions (or {actions: [...]}, or one action), applied in order and idempotently by key; a permanent per-action error is reported in 'failed' and never fails the run. Also applies the generic kinds upsert_entity, update_entity_metadata, set_links and delete_links (as upsert_interview, close_interview, set_participants and retract_mention, which keep working) and summarize_story. 'reconcile': run once after the item Map with 'items' (every item the run committed) and the same lookup; the asset's earlier roots over windows no item has are archived, each root's participants and the asset's windowed and on-screen appearances are brought in line with the run, and on-screen people without a description get reconcile.onScreen.describeTemplate. Nothing is removed when no item passes onlyWhen or an item has no root. |
| `root` | Root Entity | `json` | config |  |  | How to build the entity this item becomes: {entityTypeId, nameTemplate, namePath, aliasPaths[], externalIdKey, externalIdTemplate, metadata{}, metadataPaths{}}. Templates accept {assetId} and any field of the item. Declare an external id whenever the item has a stable handle — it is the only thing that makes a redrive find the entity instead of creating a twin. MintKeyTemplate mints the root by key instead of searching for it, and metadataNamespace names the governed namespace an existing root's moved fields are rewritten through. |
| `edges` | Edges | `json` | config | `[]` |  | One entry per edge: {relationshipType, each, from, to, metadata{}, metadataPaths{}, itemMetadataPaths{}}. metadataPaths read the per-'each' source object; itemMetadataPaths read the ITEM being materialised, which is the only way an edge that iterates a list can carry a fact belonging to the whole item (an interview's start/end on an asset->participant edge). On a key collision the per-source value wins. 'each' names a list on the item to iterate, so both endpoints of one entry come from the SAME source object (a participant and their affiliation). 'from'/'to' are {root:true} (the default for an omitted side), {asset:true}, {entityIdPath} for an id an upstream resolver already produced, or {lookupKey, namePath} resolved through the collect-entities lookup. Pick a preset rather than authoring this by hand. PositionIdentity 'open' makes an edge an open-identity link keyed on startTime, sourceAssetId and hourAssetId, whose end and live flag the service updates in place; every other edge is written closed, with its start and end in its identity. |
| `lookupPath` | Lookup | `text` | config | `` |  | Reference to the entity lookup produced by the pre-pass, e.g. {{nodes.collect_entities.output.lookup}}. Resolved from any node on the canvas, not just this node's upstream, because a Map processor has no upstream. |
| `itemPath` | Item Path | `text` | config | `items.0` |  | Dot-path to the single item this iteration materialises. With map-items and chunk_size 1 this is 'items.0'. |
| `actions` | Actions | `text` | config | `` |  | Mode actions: the batch of outbox actions as a value, read instead of itemPath when set. A live hour wires the decide step's pending_actions here, because its voiceprints are stored in a step between the two. |
| `items` | Items (reconcile) | `text` | config | `` |  | Mode reconcile: every item the run committed (normally {{nodes.collect_entities.output.items}}), as a list, {items: [...]} or its JSON text. Only items passing onlyWhen count; their start and end (reconcile.startPath/endPath) are the asset's current root windows. |
| `reconcile` | Reconcile | `json` | config | `{}` |  | Mode reconcile: {rootRelationshipType, startPath, endPath, participants{relationshipType, each, lookupKey, namePath, slotPath, slotField}, onScreen{relationshipType, each, lookupKey, namePath, timePath, modality, describeTemplate}}. Only links this node wrote are removed; a link or description a person made is never touched. When the earlier links kept for one speaker the run left unnamed name more than one person across the asset, only the person most of them name is kept and takes the others' place (participants_rewritten); on a tie neither is kept. |
| `onlyWhen` | Only When | `json` | config | `{}` |  | Gate: {path, equals} — materialise only items whose field matches. A non-matching item returns skipped=true and writes nothing, because a Map runs the processor for every chunk and refusing an item is normal control flow. |
| `assetId` | Asset ID | `text` | config | `` |  | Asset the items belong to; fills {assetId} in a template and is the source of any {asset:true} edge. Actions that name every endpoint ({mintKey}, {entityId} or {assetId}) need none: the live stories-only run passes null. |
| `pageSize` | Search Page Size | `number (integer)` | config | `50` |  | Candidates fetched when looking the root up by external id. Verification is exact on the external id, never on search rank, so a wider page only buys recall. |
| `policyRef` | Policy Reference | `text` | config | `` |  | Actions mode: the policyRef recorded as the authorization of the transitions and evidence bindings this node makes (archive, merge, voice evidence), with the execution id as the run id. |
| `metadataNamespace` | Metadata Namespace | `text` | config | `entity.interview` |  | Actions mode: the default entity metadata namespace for an action that does not name one (the interview's own-type namespace, which a summarize_interview action writes). Only the interview kinds fall back to it: a generic kind (upsert_entity, update_entity_metadata, summarize_story) without metadataNamespace fails with code MISSING_NAMESPACE. |
| `faultInjection` | Failure Injection | `json` | config | `[]` |  | Mode actions, validation only, off when empty. A list of {point, hourAssetId, ...} entries. A fail_action entry whose hourAssetId is this step's assetId refuses the actions of its kinds (or with ids in actionIds) with a 400 FAULT_INJECTED before any service call, reported in failed like any permanent failure; the acknowledging step dead-letters them after its attempt limit. Points other steps host are checked and ignored; an unknown point fails the run. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Turns ONE item of an analysis list into an entity plus its typed edges, |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
