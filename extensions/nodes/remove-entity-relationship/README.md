# Remove Entity Relationship

Deletes relationships of one entity. Each delete removes both copies of the link, from either
end.

## What goes

Name the links one of two ways, never both:

| Setting | What is removed |
|---|---|
| `relationship_ids` | Exactly these ids, for example wired from Get Entity's `relationships`. |
| `type` plus `target_entity_id` | Every relationship of that type between the entity and that other end (an entity or an asset). They are listed first with `GET /entities/{id}/relationships`. |

`type` alone is refused: it would remove every link of a type. With **Entity ID** empty the node
uses the run's entity subject; with none, or several, the step fails.

A link listed from an entity merged into this one is stored under that entity, so it is deleted
through that entity.

## Guards

- **Cap.** The tenant's `maxItemsPerStateChange` (1 to 500, default 100); `max_items` can only
  lower it. More ids, or more matching links, fail the step before any delete.
- **Same input, same result.** A link already gone (404) is `unchanged`, so a second run writes
  nothing. A type and other end with no match is one `unchanged` entry with an empty
  `relationship_id`.
- **`dry_run`** deletes nothing. In type mode it lists the matches; with `relationship_ids` it
  does not check that the ids exist.
- **Empty.** `relationship_ids` given but empty fails the step unless `fail_when_empty` is off.

## Result

The `result` output holds `changed`, `unchanged` and `refused`, each entry with
`relationship_id`, `code` and `reason`, plus the three counts, `entity_id`, `dry_run` and
`relationship_ids` (removed or already gone). A refused delete (for example 409
`ENTITY_MERGED`) is reported with the service's code and does not fail the step unless
`fail_on_refused` is on. A denied call (403) fails the step.

Deletes are made as the service identity (`pipeline-node`), which holds `entities:read` and
`entities:link`.
