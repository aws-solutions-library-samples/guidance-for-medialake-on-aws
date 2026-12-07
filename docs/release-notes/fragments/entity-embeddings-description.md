- **entities:** Semantic entity search vectors now include the entity type's own
  `description` metadata, such as an interview's or a story's summary, so a search finds an
  entity by what its summary says. A vector picks up the description the next time that
  entity's metadata is written; existing vectors are not backfilled.
- **entities:** `GET /entities/search/semantic` accepts an optional `entityType` to search one
  entity type, and refuses an invalid one with 400.
