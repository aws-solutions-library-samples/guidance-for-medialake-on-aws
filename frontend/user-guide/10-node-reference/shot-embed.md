# Shot Embed

`shot-embed` · latest **1.0.0** · runs as `lambda`

> Embeds one batch of coarse frames through the Models Service (PersonaIdentity §4.1, §11.3).

Embeds one batch of coarse frames through the Models Service. This node does NOT load the model: it names frames by S3 reference and asks POST /models/embed with the DINOv2 media-embedding capability, so the ONNX runtime stays a platform capability with one image serving every model. The preprocessing geometry is letterbox and is NOT configurable here — the route accepts crop and squeeze (it warns and proceeds, because a caller may be embedding for something other than shot comparison), so this node is the only place that can stop a shot pipeline from silently de-calibrating every threshold in the algorithm. Embeddings are reassembled by item id rather than by position, which makes a misalignment unrepresentable instead of merely unlikely.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `batch` |  | One batch descriptor from shot-plan: frame keys, bucket, and the global first coarse index. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `embeddings` |  | The {uri, total_items, sha256} reference to this batch's embedding rows, each stamped with its GLOBAL coarse index. black_frames and model_version ride the metadata so shot-detect need not re-derive either. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `frameKeys` | Frame Keys | `json` | config |  |  | The batch's ordered S3 keys. Supplied by shot-plan through map-items; one batch per invocation. |
| `bucket` | Frames Bucket | `text` | config |  |  | Bucket the frame keys live in. Carried on every shot-plan batch — a batch without one has been reshaped in between. |
| `firstCoarseIndex` | First Coarse Index | `number (integer)` | config |  |  | The global coarse index of this batch's first frame, stamped onto every output row so shot-detect can reassemble an unordered fan-out. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Embeds one batch of coarse frames through the Models Service. |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
