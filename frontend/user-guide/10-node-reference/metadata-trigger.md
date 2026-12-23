# Metadata Trigger

`metadata-trigger` · latest **1.0.0** · runs as `eventbridge`

> Starts the pipeline when an asset's governed metadata namespace reaches production with values that match — e.g. editorialDomain in [news]. Runs once per asset, or on change.

Starts a pipeline when an asset's governed metadata namespace reaches **production** with values
that match. Example — run only for confident news that is a finished programme:

```json
{
  "namespace": "analysis.content-routing",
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

## Outputs

| Handle | Types | Description |
|---|---|---|
| `trigger` |  | Emitted when the namespace's production value satisfies 'where' and the re-run policy allows a start. Carries assetId, the pinned metaVersion, current and previous watched values, and the list of changed fields. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `namespace` | Namespace | `text` | config | `` |  | The governed namespace to watch, by the name its schema block claims, e.g. analysis.content-routing. Not a {{ref:...}}: a ref resolves to the block id, which is not a namespace. Fires on production alias moves of this namespace only. |
| `where` | Where | `json` | config | `[]` |  | Predicates ALL of which must hold on the production value: [{field, op, value\|values}]. ops: eq, ne, in, not_in, gt, gte, lt, lte, exists, absent. Non-numbers fail numeric ops closed. |
| `watchFields` | Watched Fields | `json` | config | `[]` |  | Fields whose change counts (for on_change, and for 'changed'/'previous' in the output). Empty: the predicated fields. List only the labels — a confidence or model id moving is not a change. |
| `rerun` | Re-run | `select` | config | `once` |  | once: one start per asset, ever — later writes never start it again. on_change: start again when a write changes a watched field, or makes 'where' hold again. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Starts the pipeline when an asset's governed metadata namespace reaches |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
