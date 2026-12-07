# Extract Image Metadata

`image-metadata-extract` · latest **1.0.0** · runs as `lambda`

> Extracts embedded EXIF, IPTC, and XMP metadata from images using Sharp. Returns structured metadata including dimensions, color space, format, density, and all embedded tags.

Extracts embedded EXIF, IPTC, and XMP metadata from images using Sharp. Returns structured metadata including dimensions, color space, format, density, and all embedded tags.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `image` |  | Image to extract metadata from |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `metadata` |  | Extracted metadata object |
| `failure` |  | Emitted when metadata extraction fails |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `source_uri` | Source URI | `text` | config | `` |  | Optional explicit s3:// URI of the source image. Leave blank to resolve it from the upstream node's output. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Extracts embedded EXIF, IPTC, and XMP metadata from images using Sharp. |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
