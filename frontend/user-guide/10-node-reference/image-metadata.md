# Extract Image Metadata (libvips + OpenEXR + Pillow)

`image-metadata` · latest **1.0.0** · runs as `lambda`

> Reads technical and descriptive metadata from image sources without decoding full pixel data.

Reads technical and descriptive metadata from image sources without decoding full pixel data. Uses libvips for JPEG/PNG/WebP/TIFF/GIF/HEIF/AVIF/SVG; the OpenEXR bindings for EXR (header-only, so cost is independent of file size: reports every part's name/storage/size/channels, multi-part and AOV layer inventory, deep scanline/tile detection, compression, pixel types and data-vs-display window overscan); native header parsers for Radiance HDR and DPX (bit depth, component order, transfer characteristic including log encoding, plus creator/project/copyright fields); psd-tools for Photoshop PSD and PSB (header, colour mode, bit depth, layer inventory and embedded-composite detection); and Pillow for JPEG 2000, JPEG XL, BMP, TGA, DDS, SGI, PCX, ICO and the Netpbm family. Technical: dimensions, bands, colour interpretation, resolution (DPI), alpha, orientation, page count and source loader. Descriptive: embedded EXIF (camera make/model, exposure, GPS, timestamps), plus IPTC and XMP presence, and photoshop (layer names) for PSD/PSB. If no reader can parse the source it degrades to a minimal record instead of failing, so a downstream proxy/thumbnail node still runs. Emits a structured metadata payload for update-asset-metadata.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `source` |  | The original/source image to inspect. Resolved from the upstream ingest payload (detail.uri / location.uri / s3_uri / bucket+key) or an explicit Source URI. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `metadata` |  | Structured metadata: output.technical (including metadata_backend, and metadata_available=false when degraded), output.descriptive (exif/iptc/xmp/exr_attributes/dpx_header/radiance_variables/photoshop), and output.asset_id. |
| `failure` |  | Emitted when metadata extraction fails. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `source_uri` | Source URI | `text` | config | `` |  | Optional explicit s3:// URI of the source image. Leave blank to auto-resolve from the upstream payload. |
| `asset_id` | Asset ID | `text` | config | `` |  | Asset the metadata belongs to. Defaults to the ingest asset id resolved from the upstream payload. |
| `include_gps` | Include GPS | `boolean` | config | `true` |  | Include embedded GPS EXIF tags in the descriptive metadata output. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Reads technical and descriptive metadata from image sources without decoding |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
