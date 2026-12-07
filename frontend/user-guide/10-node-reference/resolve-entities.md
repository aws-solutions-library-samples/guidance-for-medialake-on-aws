# Resolve Entities

`resolve-entities` · latest **1.0.0** · runs as `lambda`

> Finds or creates every distinct entity a list of analysis items refers to, once per identity, before any fan-out; emits a lookup map and an outcome per entity.

Finds or creates every distinct entity a list of analysis items refers to (the people, topics, organisations and places in a programme's interviews, the subjects of a bulletin's stories), once, before any fan-out, and emits a lookup map the per-item step reads. It replaces Collect Entities: the `collect` specs are the same, so moving over is choosing this node and keeping its configuration.

### One entity per identity

Every create carries an identity key built from the spec's **resolution** policy. The Entity Service returns the existing entity when the key was used before (by another asset, another run or a parallel step) and returns the survivor when that entity was merged, so the node no longer depends on the search index having caught up.

| `resolution` | Reuses an existing entity when | Default for |
|---|---|---|
| `resolve` | its external id, name or alias is equal | topics, organisations, places |
| `corroborate` | its external id is equal, or its name or alias is equal **and** a `corroborateWith` field agrees | people |
| `create` | never | — |

Under `corroborate`, a person with no corroborating value (for example someone only named aloud) is created on its own and flagged `uncorroborated`: two people who share a name are never merged on the name alone. That create is keyed to the asset (`name+asset`), so a re-run of the same asset converges on the person the first run created; the same name in another asset is still a different person. The `corroborateWith` values are also written to the entity's metadata, so later runs can corroborate against them. Use Find & Match Entity (scored) when fuzzy candidates should go to review.

### Outcomes

Every lookup record carries `resolution`:

- `outcome`: `matched_exact` (found by search), `created`, `converged` (the identity key already existed), `merged_redirect` (with `resolvedFrom`) or `uncorroborated`.
- `resolved`: true when the record points at an entity that already existed.
- `basis` and `identityKey`: what the identity was keyed on.

`resolution_counts` totals the outcomes for the run.

### Contested speaker ids and excluded names

- `claimEvidencePaths` on a spec: when two people claim one external id, the one whose source has a value at any of those paths keeps it; the other is created by name and reported with `resolved_by`.
- `excludeMatching.resolveExcluded`: a name dropped because another list carries it is indexed under that list's entity, so an edge naming it still resolves. Nothing is created.

Both are opt-in; without them, the first claimant keeps a contested id and an excluded name is not indexed.

### Merge reviews

When the Entity Service cannot tell two same-name people apart (a disagreeing affiliation and no other evidence), it creates the second and flags the pair `review`. The node opens one `identity_merge` review per pair with no configuration; it waits unassigned in the **Identity** queue until a member of that queue claims it. `mergeReviewQueueId` sends the reviews to another queue, `mergeReviewAssignees` names reviewers, and an empty `mergeReviewType` opens none. The output's `merge_reviews` counts what was opened, already open, or refused; a refusal never fails the step. An admin staffs the Identity queue under Review settings.

### Resolve only

`edges: skip` returns the lookup without writing any asset or entity edge, for a pipeline that links in a later step (Materialize Entity Graph, Build Entity Relationship).

### Migrating from Collect Entities

People now default to `corroborate`. A pipeline that relied on Collect Entities reusing any same-name person should set `resolution: resolve` on its person specs, or add `corroborateWith` (the shipped news-interview preset uses `affiliation`). The first run after migrating may create a second record for a person whose existing entity has no stored affiliation; later runs converge on the new one through its identity key.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `analysis` |  | Upstream output holding the item list (resolved via sourcePath + listPath). An LLM node's verbatim JSON string is parsed automatically. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `lookup` |  | {lookup: {<key>: {<identity>: {entity_id, entity_type_id, name, matched, unverified, resolution}}}, resolution_counts, created, matched, skipped_unnamed, asset_edges, conflicts, item_count, asset_id, items}. Each record is indexed under BOTH its external id and its case-folded name. A spec that declares claimEvidencePaths adds resolved_by (transcript_evidence or first_claim) to its conflicts entries. |
| `failure` |  | Structured NodeError when a spec is malformed, the list is empty, or the Entity Service rejects a search or a create. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `collect` | Collection Specs | `json` | config | `[]` |  | Array of specs, one per kind of entity to collect. Each: {key, entityTypeId, itemsPath, namePath, aliasPaths[], externalIdKey, externalIdTemplate, metadataPaths{}, staticMetadata{}, additionalExternalIds{}, claimEvidencePaths[], excludeMatching{itemsPath, namePath, resolveExcluded}, unverifiedWhenPath, unverifiedMetadata{}, assetEdge{relationshipType, metadata}, entityEdges[{relationshipType, targetKey, targetNamePath, metadata, metadataPaths}]}. Paths are relative to each list item; externalIdTemplate accepts {assetId} and any field of the source object. excludeMatching drops a source whose name is already carried by another list on the same item, so two overlapping lists cannot become two entities. Pick a preset rather than authoring this by hand. Each spec also takes resolution (auto\|resolve\|corroborate\|create; auto is corroborate for person types) and corroborateWith[] (source fields that confirm a same-name person, also written to the entity's metadata). |
| `sourcePath` | Source Path | `text` | config | `analysis` |  | Dot-path into the upstream output holding the analysis object (e.g. 'analysis'). Left empty, the whole payload is used. |
| `listPath` | List Path | `text` | config | `` |  | Dot-path, relative to the source, resolving to the item array (e.g. 'interviews' or 'stories'). |
| `assetId` | Asset ID | `text` | config | `` |  | Asset the items belong to; fills {assetId} in an external-id template. Defaults to the triggering asset. |
| `pageSize` | Search Page Size | `number (integer)` | config | `50` |  | Candidates fetched per search. Verification is done in-node on exact external-id or name/alias equality, never on search rank, so a wider page only buys recall. |
| `failOnEmpty` | Fail When The List Is Empty | `boolean` | config | `true` |  | An empty list usually means the paths do not match the upstream shape. Failing loudly beats creating nothing and reporting success. |
| `edges` | Edges | `select` | config | `write` |  | Write: create the declared asset and entity edges (as Collect Entities does). Skip: return the lookup only, for a pipeline that links in a later step. |
| `mergeReviewType` | Merge Review Type | `text` | config | `identity_merge` |  | Review type id (typeId) for an identity.merge review per pair of people the Entity Service could not tell apart: the same name with a disagreeing affiliation and no other evidence. Default identity_merge, the built-in type, whose reviews wait in the Identity queue. Empty: no reviews are opened; the pairs stay on the people as duplicate candidates. |
| `mergeReviewQueueId` | Merge Review Queue | `text` | config | `` |  | Queue the merge reviews go to. Empty: the review type's default queue (Identity for identity_merge). The reviews wait there unassigned until a member of the queue claims one. |
| `mergeReviewAssignees` | Merge Review Assignees | `json` | config | `[]` |  | Optional user ids the merge reviews are assigned to directly. Empty: the reviews wait in their queue for a member to claim. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Finds or creates every distinct entity a list of analysis items refers to, |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
