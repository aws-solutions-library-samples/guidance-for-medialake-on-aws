# Resolve Entities

Finds or creates every distinct entity a list of analysis items refers to (the people, topics, organisations and places in a programme's interviews, the subjects of a bulletin's stories), once, before any fan-out, and emits a lookup map the per-item step reads. It replaces Collect Entities: the `collect` specs are the same, so moving over is choosing this node and keeping its configuration.

## One entity per identity

Every create carries an identity key built from the spec's **resolution** policy. The Entity Service returns the existing entity when the key was used before (by another asset, another run or a parallel step) and returns the survivor when that entity was merged, so the node no longer depends on the search index having caught up.

| `resolution` | Reuses an existing entity when | Default for |
|---|---|---|
| `resolve` | its external id, name or alias is equal | topics, organisations, places |
| `corroborate` | its external id is equal, or its name or alias is equal **and** a `corroborateWith` field agrees | people |
| `create` | never | — |

Under `corroborate`, a person with no corroborating value (for example someone only named aloud) is created on its own and flagged `uncorroborated`: two people who share a name are never merged on the name alone. That create is keyed to the asset (`name+asset`), so a re-run of the same asset converges on the person the first run created; the same name in another asset is still a different person. The `corroborateWith` values are also written to the entity's metadata, so later runs can corroborate against them. Use Find & Match Entity (scored) when fuzzy candidates should go to review.

## Outcomes

Every lookup record carries `resolution`:

- `outcome`: `matched_exact` (found by search), `created`, `converged` (the identity key already existed), `merged_redirect` (with `resolvedFrom`) or `uncorroborated`.
- `resolved`: true when the record points at an entity that already existed.
- `basis` and `identityKey`: what the identity was keyed on.

`resolution_counts` totals the outcomes for the run.

## Contested speaker ids and excluded names

- `claimEvidencePaths` on a spec: when two people claim one external id, the one whose source has a value at any of those paths keeps it; the other is created by name and reported with `resolved_by`.
- `excludeMatching.resolveExcluded`: a name dropped because another list carries it is indexed under that list's entity, so an edge naming it still resolves. Nothing is created.

Both are opt-in; without them, the first claimant keeps a contested id and an excluded name is not indexed.

## Merge reviews

When the Entity Service cannot tell two same-name people apart (a disagreeing affiliation and no other evidence), it creates the second and flags the pair `review`. The node opens one `identity_merge` review per pair with no configuration; it waits unassigned in the **Identity** queue until a member of that queue claims it. `mergeReviewQueueId` sends the reviews to another queue, `mergeReviewAssignees` names reviewers, and an empty `mergeReviewType` opens none. The output's `merge_reviews` counts what was opened, already open, or refused; a refusal never fails the step. An admin staffs the Identity queue under Review settings.

## Resolve only

`edges: skip` returns the lookup without writing any asset or entity edge, for a pipeline that links in a later step (Materialize Entity Graph, Build Entity Relationship).

## Migrating from Collect Entities

People now default to `corroborate`. A pipeline that relied on Collect Entities reusing any same-name person should set `resolution: resolve` on its person specs, or add `corroborateWith` (the shipped news-interview preset uses `affiliation`). The first run after migrating may create a second record for a person whose existing entity has no stored affiliation; later runs converge on the new one through its identity key.
