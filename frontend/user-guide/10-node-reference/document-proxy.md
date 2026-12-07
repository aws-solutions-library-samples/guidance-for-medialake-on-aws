# Document Preview & Thumbnail (PDF)

`document-proxy` · latest **1.0.0** · runs as `lambda`

> Renders the first page of a source PDF via pdfium (pypdfium2) into a WebP preview (bounded by the max dimension) plus a square WebP thumbnail.

Renders the first page of a source PDF via pdfium (pypdfium2) into a WebP preview (bounded by the max dimension) plus a square WebP thumbnail. Both renditions are written to the managed Derived bucket with tenant-scoped keys and emitted as ready-to-register managed components for representation-register. Chains after office-to-pdf automatically (consumes the upstream produced PDF via output.pdf.uri).

## Inputs

| Handle | Types | Description |
|---|---|---|
| `source` |  | The PDF to render. Resolved from an upstream office-to-pdf output (output.pdf.uri), the ingest payload (detail.uri / location.uri / s3_uri / bucket+key), or an explicit Source URI. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `preview` |  | First-page WebP preview (managed origin) + a ready-to-register component under output.preview. |
| `thumbnail` |  | Square WebP thumbnail (managed origin) + a ready-to-register component under output.thumbnail. |
| `failure` |  | Emitted when PDF decoding or rendition generation fails. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `source_uri` | Source URI | `text` | config | `` |  | Optional explicit s3:// URI of the source PDF. Leave blank to auto-resolve from the upstream payload (office-to-pdf output.pdf.uri, detail.uri / location.uri / s3_uri / bucket+key, or the canonical asset path). |
| `asset_id` | Asset ID | `text` | config | `` |  | Asset the renditions belong to (used for the Derived key + downstream registration). Defaults to the ingest asset id resolved from the upstream payload. |
| `preview_max_dimension` | Preview Max Dimension | `number (integer)` | config | `2048` |  | Maximum width or height for the first-page preview in pixels (aspect ratio preserved). |
| `thumbnail_dimension` | Thumbnail Dimension | `number (integer)` | config | `512` |  | Width and height for the square (center-cropped) thumbnail in pixels. |
| `render_dpi` | Render DPI | `number (integer)` | config | `144` |  | Rasterization resolution for the PDF page render (dots per inch). |
| `output_quality` | Output Quality | `slider (integer)` | config | `82` |  | WebP quality (1-100). Higher = better quality, larger file. |
| `thumbnail_lossless` | Lossless thumbnail | `boolean` | config | `true` |  | Encode the thumbnail with WebP's lossless mode, so the bytes served are exactly the pixels that were rendered and no quantiser artefact can be mistaken for a defect in the asset. Default true. 'output_quality' does not apply to the thumbnail when this is on. Turning it off restores the lossy encode and a markedly smaller object; the downscale itself is lossy either way. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Renders the first page of a source PDF via pdfium (pypdfium2) into a WebP |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
