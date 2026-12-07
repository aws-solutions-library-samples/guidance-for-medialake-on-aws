# Derived Source Attach

`derived-source-attach` · latest **1.0.0** · runs as `lambda`

> Registers a covered derived asset's own TAMS Source as its one rendition, so it plays from its own Source.

After **Derived Source Write**, for each derived asset whose own store Source now covers
its range: `POST /assets` with the derivation and the `source://` location of its own
Source (the assets service writes its one `derived_source` rendition, `source/original` and
`proxy/viewing`, and publishes only `AssetSourceRenditionsChanged`), then
`PUT /assets/{id}/source-renditions` with that rendition as the store describes it. Both
calls are idempotent. It reads the store with the connector's read integration.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `written` *(required)* |  | derived-source-write's output. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `attached` |  | The derived assets attached this run. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Registers a covered derived asset's own TAMS Source as its one rendition, |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
