# Live Source Availability

`live-source-availability` · latest **1.0.1** · runs as `lambda`

> Writes where a TAMS source's stored media now starts onto its timeline and onto the derived assets that lost media.

The **TAMS Webhook Pipeline**'s `availability` step, on `TamsFlowSegmentsDeleted` with
`available_from_moved`. It writes the event's `available_from` on the source timeline and
on every registered derived asset whose range lies in `[stored availableFrom, new)`,
skipping one that has its own store Source attached (that Source holds the media). It
reads nothing from the store.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `trigger` *(required)* |  | TamsFlowSegmentsDeleted with available_from_moved: event_params declare connector_id, source_ref, asset_id and available_from. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `availability` |  | The availableFrom written and the derived assets updated. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.1` | 2026-12-20 | fix | Finds the hours that lost media with the watched source's own clock, so it names the |
| `1.0.0` | 2026-11-30 | feature | Initial release. Writes where a TAMS source's stored media now starts onto its timeline |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
