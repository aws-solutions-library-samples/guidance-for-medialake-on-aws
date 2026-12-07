# Image Proxy & Thumbnail (libvips + LibRaw + OpenEXR + Pillow)

`image-proxy` · latest **1.0.0** · runs as `lambda`

> Decodes essentially any raster image and produces a standardized web-delivery proxy (WebP, bounded by the max dimension) plus an aspect-preserving thumbnail LADDER (WebP at 400 and 800 long-edge…

Decodes essentially any raster image and produces a standardized web-delivery proxy (WebP, bounded by the max dimension) plus an aspect-preserving thumbnail LADDER (WebP at 400 and 800 long-edge tiers, named {width}.webp for the card grid's srcset, never upscaled and never square-cropped, so the UI's fit/fill preference can box-fit it client-side). Four decode backends are selected by extension and confirmed by magic bytes: libvips for JPEG/PNG/WebP/TIFF/GIF/HEIF/HEIC/AVIF/SVG (shrink-on-load); rawpy/LibRaw for camera RAW (CR2, CR3, NEF, ARW, DNG, ORF, RAF, RW2, IIQ, and more) with a proper demosaic; OpenEXR for EXR — including multi-part/AOV files (the beauty layer is chosen and data passes such as depth, normals and cryptomattes are skipped) and DEEP images (deepscanline/deeptile, flattened by front-to-back over compositing); and Pillow for JPEG 2000, JPEG XL, BMP, TGA, PSD, DDS, SGI, PCX, ICO and the Netpbm family. Radiance HDR and DPX are decoded natively by the node. HDR sources are tone-mapped from scene-linear to display-referred sRGB (ACES by default) so highlights roll off instead of clipping to white. Both renditions are written to the managed Derived bucket with tenant-scoped keys and emitted as ready-to-register managed components for representation-register.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `source` |  | The original/source image to render. Resolved from the upstream ingest payload (detail.uri / location.uri / s3_uri / bucket+key) or an explicit Source URI. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `proxy` |  | Web-resolution WebP proxy (managed origin) + a ready-to-register component under output.proxy. |
| `thumbnail` |  | Aspect-preserving WebP thumbnail LADDER (managed origin; 400 + 800 long-edge tiers named {width}.webp, never upscaled) + a ready-to-register multi-component entry under output.thumbnail. The srcset-consuming card grid keys on the {width}.webp filenames. |
| `failure` |  | Emitted when image decoding or rendition generation fails. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `source_uri` | Source URI | `text` | config | `` |  | Optional explicit s3:// URI of the source image. Leave blank to auto-resolve from the upstream payload (detail.uri / location.uri / s3_uri / bucket+key, or the canonical asset path). |
| `asset_id` | Asset ID | `text` | config | `` |  | Asset the renditions belong to (used for the Derived key + downstream registration). Defaults to the ingest asset id resolved from the upstream payload. |
| `proxy_max_dimension` | Proxy Max Dimension | `number (integer)` | config | `2048` |  | Maximum width or height for the proxy image in pixels (aspect ratio preserved). |
| `output_quality` | Output Quality | `slider (integer)` | config | `82` |  | WebP quality (1-100). Higher = better quality, larger file. |
| `tone_mapping` | HDR Tone Mapping | `select` | config | `aces` |  | Curve used to bring unbounded scene-linear values (EXR, Radiance HDR, log/linear DPX) into display range. ACES rolls highlights off filmically and is the right default for renders; Reinhard is gentler but desaturates highlights; None simply clips at 1.0 and suits EXRs that are already display-referred. Ignored for ordinary 8-bit sources. |
| `exposure_stops` | Exposure (stops) | `number` | config | `0` |  | Exposure adjustment in stops applied to HDR sources before tone mapping. 0 leaves the source untouched; +1 doubles the linear values. Ignored for ordinary 8-bit sources. |
| `max_deep_megapixels` | Max Deep EXR Megapixels | `number` | config | `8.9` |  | Refuse to flatten a DEEP EXR larger than this, in megapixels. Deep flattening materialises every per-pixel sample in memory, so this converts a would-be out-of-memory kill into an explicit, actionable error. Only applies to deep EXRs. |
| `max_deep_samples` | Max Deep EXR Samples | `number (integer)` | config | `80000000` |  | Refuse to flatten a DEEP EXR carrying more than this many per-pixel samples in total. The second half of the deep memory budget: a small but very dense deep image passes the megapixel bound yet still materialises every sample. Raise it when a legitimately dense deep file is rejected. Only applies to deep EXRs. |
| `thumbnail_lossless` | Lossless thumbnail | `boolean` | config | `false` |  | Encode the thumbnail with WebP's lossless mode. Default FALSE on this node, unlike document-proxy and model-proxy. These thumbnails are photographs, where lossless costs about 8x (800px tier: 63KB -> 510KB) and there is no useful middle setting: Q82 to Q100 costs 3.4x while the worst pixel error does not move, because it sits on hard edges rather than in the average. At 400-800px that floor is not visible for navigating a grid, while the page weight is. Turn this on for a pipeline whose thumbnails are used to JUDGE an asset rather than find it, where a quantiser artefact could be mistaken for a defect in the material. 'output_quality' does not apply when this is on; the downscale is lossy either way. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Decodes essentially any raster image and produces a standardized web-delivery |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
