# Metadata Trigger

Starts a pipeline when an asset's governed metadata namespace reaches **production** with values
that match. Example — run only for confident news that is a finished programme:

```json
{
  "namespace": "{{ref:schema.content.routing}}",
  "where": [
    {"field": "editorialDomain", "op": "in", "values": ["news"]},
    {"field": "editorialDomainConfidence", "op": "gte", "value": 0.9},
    {"field": "productionStage", "op": "eq", "value": "finished_program"}
  ],
  "watchFields": ["editorialDomain", "programForm", "productionStage"],
  "rerun": "once"
}
```

**Re-run policy.** `once` (default): one start per asset, ever — a later re-write never starts
it again, whatever the values. `on_change`: start again when a write changes a watched field (or
makes `where` hold again); a re-write that only moves a confidence or a model id does nothing.

**Output.** `assetId`, the pinned `metaVersion`, `current` and `previous` (the watched and
predicated fields, as this trigger last saw them), `previousVersion`, and `changed` (the watched
fields that differ) — what a cleanup step needs to undo an earlier result.

**How it fires.** One EventBridge rule on `MetadataAliasUpdated` for the namespace at
`production`. Events carry no values, so the trigger worker reads the namespace at the event's
version (a superseded event is dropped; a lagging read is retried). Built on the
asset-conditions-trigger state machine, so starts are durable and exactly-once per generation.

**Limits.** Asset-level (`whole`) namespaces only. A rollback that moves production to an
older version is not treated as a change (versions only move forward here).
