# Prepare Video Embedding Segments

`prepare-video-embedding-segments` · latest **1.0.0** · runs as `lambda`

> Plans time-range-native model input for long-form video embedding (Playback spec section 7).

Plans time-range-native model input for long-form video embedding (Playback spec section 7). Emits logical range descriptors with GLOBAL source time offsets, each bounded by the model's maximum input duration — it never creates physical clips. Also validates segment coverage on the way back (gaps, duplicate canonical windows, model/version mismatch, invalid source-time coverage) via the validate phase.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `input` |  | Upstream payload carrying the source duration (duration_seconds) and asset identity |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `output` |  | Logical time-range descriptors under 'items' (global source offsets), plus model + sampling provenance |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `max_segment_seconds` | Max segment seconds | `number (integer)` | wired | `10800` |  | Maximum model input duration per range descriptor (default 3 hours) |
| `duration_path` | Duration path | `text` | wired | `duration_seconds` |  | Dot path to the source duration (seconds) in the upstream payload |
| `model_id` | Model id | `text` | wired |  |  | Embedding model identifier (provenance; rides every descriptor) |
| `model_version` | Model version | `text` | wired |  |  | Embedding model version (provenance; a version change is a NEW embedding set) |
| `sampling` | Sampling | `json` | wired | `{}` |  | Sampling descriptor (window_ms, stride_ms, kinds, ...) — canonicalized into the EmbeddingSet identity |
| `register_embedding_set` | Register embedding set | `boolean` | wired | `true` |  | Register the pending EmbeddingSet at plan time (section 7.1 lineage). Pairs with map-items at chunk_size 1 so expected chunks == segments. |
| `asset_id_path` | Asset id path | `text` | wired | `asset_id` |  | Dot path to the source asset id in the upstream payload (required when registering) |
| `representation_id_path` | Representation id path | `text` | wired | `representation_id` |  | Dot path to the embedded representation id in the upstream payload (optional) |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Plans time-range-native model input for long-form video embedding (Playback |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
