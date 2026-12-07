# Source Renditions Refresh

`source-renditions-refresh` · latest **1.0.0** · runs as `lambda`

> Reads a watched TAMS Source whole and writes its renditions on the source asset; a read that is not complete writes nothing.

The **TAMS Webhook Pipeline**'s default step. It reads the watched Source with the
connector's read integration (members, flows, timeranges), maps every rendition, picks the
playing one with the rule and writes the snapshot with
`PUT /assets/{id}/source-renditions`. Only a complete read is sent (F-48 / F-53): a read
that failed or hit a limit writes nothing, removes nothing, counts
`SourceRenditionsSkipped{Reason}` and fails the run with the reason. After a complete
snapshot it reports the source's scope (`PUT /connectors/{id}/sources/{ref}/scope`), which
the connector uses to map store notifications and to poll the playing flows.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `trigger` *(required)* |  | A TAMS catalogue event, TamsSourceWatched or TamsRenditionsRefreshDue: event_params declare connector_id, source_ref and asset_id. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `renditions` |  | What the snapshot wrote and the scope it reported. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Reads a watched TAMS Source whole and writes its renditions on the source |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
