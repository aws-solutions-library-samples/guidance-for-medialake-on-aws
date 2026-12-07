# Collect Entities

`collect-entities` · latest **1.0.0** · runs as `lambda`

> Find-or-creates every distinct entity a list of analysis items refers to, once, before any fan-out, and emits a lookup by external id and name; remembers resolutions when the pipeline keeps state.

Walks a list of analysis items and find-or-creates every DISTINCT entity they refer to, once, before any fan-out — then emits a lookup map keyed by external id and by name. Deduplication happens inside a single invocation, which is what a per-item loop cannot do: entity search is eventually consistent, so two concurrent iterations needing the same topic both miss and both create it. Driven entirely by a declared mapping (like load-output's field mapping), so the same node serves interviews, stories or any other list by configuration, never code. Run this BEFORE map-items and let the per-item step create only its own root entity.

### Memory across runs (optional pipeline state)

The node can remember the names it resolved in the pipeline-state document of its `names` slot, so a later run of the same state group answers them without searching again. The slot is optional: the node uses it only when the pipeline keeps state with the pipeline scope enabled (the canvas **State** button, **Keep state for this pipeline**). That is recommended for live-source pipelines that run the node once per transcript window. A pipeline that keeps no state, such as a whole-asset pipeline, can place the node as is; it then resolves every name afresh and keeps no memory.

### Writes, retries and failures

Entity creates (one batch) and links (a second batch) are sent through `POST /entities/batch`. You never type a `batchId`,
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

### Replaced by Resolve Entities

Resolve Entities is this node under a clearer name, with identity keys (one entity per identity across assets, runs and parallel steps), a resolution policy per spec (people are reused only when a corroborating field agrees) and an outcome flag on every record. It takes the same `collect` specs. Collect Entities keeps working and is not retired.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `analysis` |  | Upstream output holding the item list (resolved via sourcePath + listPath). An LLM node's verbatim JSON string is parsed automatically. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `lookup` |  | {lookup: {<key>: {<identity>: {entity_id, entity_type_id, name, matched, unverified}}}, created, matched, skipped_unnamed, asset_edges, conflicts, item_count, asset_id, items, from_names_state, unresolved}. Each record is indexed under BOTH its external id and its case-folded name. |
| `failure` |  | Structured NodeError when a spec is malformed, the list is empty, or the Entity Service rejects a search or a create. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `collect` | Collection Specs | `json` | config | `[]` |  | Array of specs, one per kind of entity to collect. Each: {key, entityTypeId, itemsPath, namePath, aliasPaths[], externalIdKey, externalIdTemplate, metadataPaths{}, staticMetadata{}, additionalExternalIds{}, excludeMatching{itemsPath, namePath}, unverifiedWhenPath, unverifiedMetadata{}, assetEdge{relationshipType, metadata}, entityEdges[{relationshipType, targetKey, targetNamePath, metadata, metadataPaths}]}. Paths are relative to each list item; externalIdTemplate accepts {assetId} and any field of the source object. excludeMatching drops a source whose name is already carried by another list on the same item, so two overlapping lists cannot become two entities. mintKeyTemplate (1.3.0) mints a created entity by key so concurrent runs converge. Pick a preset rather than authoring this by hand. |
| `sourcePath` | Source Path | `text` | config | `analysis` |  | Dot-path into the upstream output holding the analysis object (e.g. 'analysis'). Left empty, the whole payload is used. |
| `listPath` | List Path | `text` | config | `` |  | Dot-path, relative to the source, resolving to the item array (e.g. 'interviews' or 'stories'). |
| `assetId` | Asset ID | `text` | config | `` |  | Asset the items belong to; fills {assetId} in an external-id template. Defaults to the triggering asset. |
| `pageSize` | Search Page Size | `number (integer)` | config | `50` |  | Candidates fetched per search. Verification is done in-node on exact external-id or name/alias equality, never on search rank, so a wider page only buys recall. |
| `failOnEmpty` | Fail When The List Is Empty | `boolean` | config | `true` |  | An empty list usually means the paths do not match the upstream shape. Failing loudly beats creating nothing and reporting success. |
| `resolveOnly` | Resolve Only | `boolean` | config | `false` |  | 1.3.0: create nothing and write no edge. Only entities that already exist (in the hour's names state or verified by search) are resolved; the others are listed in 'unresolved'. A shadow run uses it to bind voice evidence to existing people without minting any. |
| `requireSameName` | Require Same Name | `boolean` | config | `false` |  | 1.5.0: use a names-state entry, or a record another handle of this run resolved by name, only when the entity's name is the candidate's person (token containment against the name or an alias). Otherwise the candidate is resolved on its own, and a name is remembered only on an entity it names. Off: 1.4.0's resolution. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Walks a list of analysis items and find-or-creates every DISTINCT entity they |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
