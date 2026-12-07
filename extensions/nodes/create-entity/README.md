# Create Entity

Creates a canonical entity through the Entity Service (POST /v1/entities). The entity type must be a published scope=entity schema (the type catalog is projected from the Schema Service). Carries optional aliases, external ids, and loose V1 metadata; schema-governed versioned metadata is written separately by the update-entity-metadata node. Emits the new entity_id at the top level of its output so downstream entity nodes resolve it automatically. Server-side, creation emits EntityCreated (identity resolution + graph sync + search indexing follow asynchronously).

## One entity per identity

Every create sends an identity key, and the Entity Service returns the existing entity when the key was used before: a retry, a parallel Map Items item or another run never creates a duplicate. A key that belongs to a merged entity returns the entity it was merged into.

**Resolution** decides the key:

| Resolution | Key | Use for |
|---|---|---|
| Resolve | the external id, else the name | topics, organisations, places (the default for non-person types) |
| Corroborate | the external id, else the name plus the first **Corroborate With** field that has a value | people (the default for person types) |
| Always create | none: every mention is its own entity | types where duplicates are expected |

A person with neither an external id nor a corroborating value is created on its own and flagged `uncorroborated`, so two people who share a name are never merged on the name alone. Fuzzy matching against existing entities is not done here: use Find Match Entity (scored) before this step.

Every result carries `resolution`: `outcome` (`created`, `converged` when the entity already existed, `merged_redirect` with `resolvedFrom`, `uncorroborated`, or `skipped` for a chunk item with no name), `resolved`, `basis` and `identityKey`.

As a Map Items processor it creates one entity per chunk item (paths are read relative to the item) and returns `results` in item order plus `counts` per outcome; use a `concat` reduce. Keep chunks at 50 items or fewer.
