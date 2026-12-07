# Face Detect

`face-detect` · latest **1.0.0** · runs as `lambda`

> Detects faces across one window of frames, packing them into a single grid so DetectFaces is billed once per window instead of once per frame — 3,600 sampled frames per content hour become about 120…

Detects faces across one window of frames, packing them into a single grid so DetectFaces is billed once per window instead of once per frame — 3,600 sampled frames per content hour become about 120 calls. The grid cannot be naive: DetectFaces returns at most the 100 largest faces per image and does not report when it truncated, so density is capped at 30 cells and any call returning 80 or more faces is treated as possibly truncated and the window is re-processed at half density, recursively, down to per-frame calls. Crowd scenes therefore cost more calls rather than silently losing faces, and truncation_retries is surfaced per window so hot content is visible. Every detection is un-mapped back onto its source frame and attributed to a cell by its CENTRE, so a face straddling a boundary is not credited to the neighbouring frame. A per-frame difference hash is computed while the frame is already decoded and rides in the same artifact — it is what the tracking step uses for cut detection. Pose and quality signals are carried but never thresholded here: absolute quality gates are a measured fairness liability, so ranking happens later and relatively within the asset.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `window` |  | One entry from face-plan's windows[], delivered by map-items: asset_id, bucket, frame_indices, frame_keys and frame_interval_sec. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `window_detections` |  | detections is the {uri, total_items, parts, sha256} reference to this window's immutable detect artifact — per-frame detection rows in source-frame coordinates plus the per-frame difference hashes. detection_count, detect_calls and truncation_retries describe what it cost. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `assetId` | Asset ID | `text` | config |  |  | Normally carried on the window from face-plan. Override only when driving this node directly. |
| `windowIndex` | Window Index | `number (integer)` | config |  |  | Which window this invocation is processing. Carried on the window payload; it also discriminates concurrent Map iterations writing the same artifact stage, so two windows cannot overwrite each other's manifest. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Detects faces across one window of frames, packing them into a single grid so |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
