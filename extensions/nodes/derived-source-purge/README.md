# Derived Source Purge

The Default TAMS Pipeline's `purge` step, on `AssetPermanentlyDeleted` for a TAMS derived
asset. With the connector's write integration it recomputes the derived Source's id and
deletes its Flows, collector first, but only those whose `medialake.deployment` and
`medialake.asset_id` tags name this deployment and this asset. Media objects are never
deleted. While the store is still deleting a Flow the step raises a retryable error. A
missing Source is success; a deleted connector ends `skipped: connector_deleted` (its
derived Source stays in the store, tagged `medialake.*`).
