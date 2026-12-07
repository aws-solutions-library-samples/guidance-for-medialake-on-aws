# Blend to GLB (Blender)

`blend-to-glb` · latest **1.0.0** · runs as `lambda`

> Converts a Blender .blend scene to GLB (binary glTF 2.0) via headless Blender.

Converts a Blender .blend scene to GLB (binary glTF 2.0) via headless Blender. The GLB is written as an execution-scoped intermediate artifact and forwarded as source_uri — chain model-proxy after this node to normalize it and register the viewing_proxy GLB + thumbnail representations.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `source` |  | The original/source Blender scene to convert. Resolved from the upstream ingest payload (detail.uri / location.uri / s3_uri / bucket+key) or an explicit Source URI. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `glb` |  | Binary glTF 2.0 conversion of the scene (execution artifact) + forwarded source_uri for chaining into model-proxy. |
| `failure` |  | Emitted when the scene cannot be converted. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `source_uri` | Source URI | `text` | config | `` |  | Optional explicit s3:// URI of the source .blend. Leave blank to auto-resolve from the upstream payload (detail.uri / location.uri / s3_uri / bucket+key, or the canonical asset path). |
| `asset_id` | Asset ID | `text` | config | `` |  | Asset the conversion belongs to (used for downstream registration). Defaults to the ingest asset id resolved from the upstream payload. |
| `conversion_timeout_seconds` | Conversion Timeout (s) | `number (integer)` | config | `720` |  | Maximum time allowed for the headless Blender subprocess. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Converts a Blender .blend scene to GLB (binary glTF 2.0) via headless |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
