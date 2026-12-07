# 3D Model Proxy & Thumbnail (GLB)

`model-proxy` · latest **1.0.0** · runs as `lambda`

> Loads a source 3D model (OBJ, glTF, GLB, PLY, STL, OFF) via trimesh and produces a normalized GLB (binary glTF 2.0) delivery proxy — the web-native format for <model-viewer>/three.js — plus a square…

Loads a source 3D model (OBJ, glTF, GLB, PLY, STL, OFF) via trimesh and produces a normalized GLB (binary glTF 2.0) delivery proxy — the web-native format for <model-viewer>/three.js — plus a square WebP thumbnail rendered with a headless software rasterizer (no GPU). Both renditions are written to the managed Derived bucket with tenant-scoped keys and emitted as ready-to-register managed components for representation-register. Proprietary authoring formats (FBX, USD/USDZ, BLEND) fail with a clear error.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `source` |  | The original/source 3D model to normalize. Resolved from the upstream ingest payload (detail.uri / location.uri / s3_uri / bucket+key) or an explicit Source URI. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `model` |  | Normalized GLB delivery proxy (managed origin) + a ready-to-register component under output.model. |
| `thumbnail` |  | Square WebP thumbnail render (managed origin) + a ready-to-register component under output.thumbnail. |
| `technical_metadata` |  | The technical.model namespace value, measured on the loaded scene: counts, bounds, units and watertightness. For update-asset-metadata at grain=asset. |
| `failure` |  | Emitted when the model cannot be loaded, converted, or rendered. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `source_uri` | Source URI | `text` | config | `` |  | Optional explicit s3:// URI of the source model. Leave blank to auto-resolve from the upstream payload (detail.uri / location.uri / s3_uri / bucket+key, or the canonical asset path). |
| `asset_id` | Asset ID | `text` | config | `` |  | Asset the renditions belong to (used for the Derived key + downstream registration). Defaults to the ingest asset id resolved from the upstream payload. |
| `source_format` | Source Format | `text` | config | `` |  | Optional. Recorded as technical_metadata.sourceFormat instead of the input file's extension, for chains that convert first (blend-to-glb then model-proxy), so the facts name the original format. |
| `thumbnail_dimension` | Thumbnail Dimension | `number (integer)` | config | `512` |  | Width and height for the square thumbnail render in pixels. |
| `output_quality` | Thumbnail Quality | `slider (integer)` | config | `82` |  | WebP quality (1-100) for the thumbnail. Higher = better quality, larger file. |
| `thumbnail_lossless` | Lossless thumbnail | `boolean` | config | `true` |  | Encode the thumbnail with WebP's lossless mode, so the bytes served are exactly the pixels that were rendered and no quantiser artefact can be mistaken for a defect in the asset. Default true. 'output_quality' does not apply to the thumbnail when this is on. Turning it off restores the lossy encode and a markedly smaller object; the downscale itself is lossy either way. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Loads a source 3D model (OBJ, glTF, GLB, PLY, STL, OFF) via trimesh and |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
