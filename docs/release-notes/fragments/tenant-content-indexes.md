- **search:** Redeploy from scratch. Each tenant now has its own content indexes
  (`assets_{tenant}`, `segments_{tenant}`, `entities_{tenant}`), created and mapped by the indexes
  service. The shared `asset-search`, `segment-search` and `entity-search` projections are
  removed and nothing copies their documents across; re-ingest assets after the redeploy.
- **search:** Every entity relationship, including a link from an asset to an entity, is a
  `relationship` document in the tenant's entities index. Readers outside Media Lake that queried
  the shared projections must read the tenant read aliases (`assets_{t}_read`,
  `segments_{t}_read`, `entities_{t}_read`) instead.
- **schema:** Publishing a block version applies its mapping to every tenant's content indexes
  directly. The per-tenant mapping rollout is removed: the `BlockMappingStaged` and
  `BlockMappingRollout` events, the `mappingReady` field and
  `GET /schemas/blocks/{blockId}/versions/{major}/rollout` no longer exist. Follow
  `ContentIndexReconciled` to see when a mapping is live.
- **entities:** `GET /entities/{entityId}/sections/assets` accepts `search`, a word search over
  each linked asset's title and its string relationship values.
