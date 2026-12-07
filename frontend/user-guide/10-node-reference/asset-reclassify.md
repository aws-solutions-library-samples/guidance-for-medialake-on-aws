# Reclassify Asset

`asset-reclassify` · latest **1.0.0** · runs as `lambda`

> Corrects an asset's closed mediaType after ingest by calling PATCH /v1/assets/{assetId}/classification.

Corrects an asset's closed mediaType after ingest by calling PATCH /v1/assets/{assetId}/classification. Ingest classification is a best guess — the connector derives mediaType from magic bytes with a filename-extension fallback — so an extensionless object, an octet-stream upload or a mislabelled file lands as 'other' and matches no pipeline at all. Because mediaType was written once at registration, that used to be terminal. This node lets a pipeline that has actually inspected the content write the verdict back, which also reprojects the search read model (mediaType is a search filter and facet). The new type can be a literal, or resolved from an upstream node's output via mediaTypeSourcePath — so a preceding probe or model-judgement node supplies the decision and this node applies it. 'reason' and 'confidence' are carried into the emitted AssetReclassified event so an automated verdict stays auditable. The call is idempotent: reclassifying to the type the asset already has reports changed=false and emits no event, so pipeline retries are free. Only the closed mediaType axis is settable here; the open format axis belongs to the representation and is owned by update-asset-metadata / representation reclassification.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `upstream_result` |  | Output from the upstream node. May carry asset_id and the judged media type, reachable via mediaTypeSourcePath. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `reclassified` |  | Result of the reclassification: {asset_id, media_type, previous_media_type, changed}. 'changed' is false when the asset already had that media type. |
| `failure` |  | Emitted when the asset does not exist or the media type is invalid. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `assetId` | Asset ID | `text` | config | `` |  | The asset to reclassify. Supports {{nodes.*}} / {{assets.*}} expressions. If absent, falls back to inputs.data.detail.asset_id then inputs.data.asset_id. |
| `mediaType` | Media Type | `select` | config | `` |  | The corrected mediaType to write. Leave blank and set 'Media Type Source Path' instead to take the value from an upstream node's output. |
| `mediaTypeSourcePath` | Media Type Source Path | `text` | config | `` |  | Dot-path into inputs.data to read the media type from (e.g. 'verdict.media_type'). Takes precedence over the literal 'mediaType' when it resolves to a value, so an upstream probe or model-judgement node can decide. |
| `reason` | Reason | `text` | config | `` |  | Why the asset was reclassified. Carried into the AssetReclassified event for auditability. |
| `reasonSourcePath` | Reason Source Path | `text` | config | `` |  | Dot-path into inputs.data to read the reason from. Takes precedence over the literal 'reason'. |
| `confidenceSourcePath` | Confidence Source Path | `text` | config | `` |  | Dot-path into inputs.data to read a 0-1 confidence score from. Meaningful when the verdict came from a model rather than from file structure. |
| `onlyIfCurrentlyOther` | Only If Currently 'other' | `boolean` | config | `true` |  | Safety guard: skip the write unless the asset's current mediaType is 'other'. On by default so a broad pipeline cannot silently retype assets the connector already classified confidently. Turn off to allow correcting any mediaType. |
| `failOnInvalid` | Fail On Invalid | `boolean` | config | `false` |  | When on, an unresolvable or invalid media type fails the node. When off (default) the node skips the write and reports skipped=true, so an inconclusive judgement does not break the pipeline. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Corrects an asset's closed mediaType after ingest by calling PATCH |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
