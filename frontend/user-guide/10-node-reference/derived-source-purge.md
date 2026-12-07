# Derived Source Purge

`derived-source-purge` · latest **1.0.0** · runs as `lambda`

> Deletes a purged TAMS derived asset's own store Source and Flows, only those this deployment tagged for that asset.

The Default TAMS Pipeline's `purge` step, on `AssetPermanentlyDeleted` for a TAMS derived
asset. With the connector's write integration it recomputes the derived Source's id and
deletes its Flows, collector first, but only those whose `medialake.deployment` and
`medialake.asset_id` tags name this deployment and this asset. Media objects are never
deleted. While the store is still deleting a Flow the step raises a retryable error. A
missing Source is success; a deleted connector ends `skipped: connector_deleted` (its
derived Source stays in the store, tagged `medialake.*`).

## Inputs

| Handle | Types | Description |
|---|---|---|
| `trigger` *(required)* |  | AssetPermanentlyDeleted for a TAMS derived asset: event_params declare asset_id, connector_id, source_asset_id and connector_type. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `purged` |  | What was deleted. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Deletes a purged TAMS derived asset's own store Source and Flows, only |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
