# Text Proxy & Thumbnail

`text-proxy` · latest **1.0.0** · runs as `lambda`

> Publishes a plain-text source (txt, markdown, csv, html, xml, json, captions) as a viewable asset: copies the source bytes verbatim to the managed Derived bucket as the viewing proxy (only managed…

Publishes a plain-text source (txt, markdown, csv, html, xml, json, captions) as a viewable asset: copies the source bytes verbatim to the managed Derived bucket as the viewing proxy (only managed bytes ride the /media/proxy/* behavior), and renders the first lines onto a square WebP thumbnail for search cards. Binary bytes are refused rather than proxied. Both outputs are emitted as ready-to-register managed components for representation-register.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `source` |  | The text file to proxy. Resolved from the run's subject (source/original) or an explicit Source URI. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `proxy` |  | The source text copied verbatim to the managed Derived bucket + a ready-to-register component under output.proxy (register as proxy/viewing). |
| `thumbnail` |  | Square WebP rendering of the document's first lines (managed origin) + a ready-to-register component under output.thumbnail. |
| `failure` |  | Emitted when the source is missing, binary, oversized, or thumbnail rendering fails. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `source_uri` | Source URI | `text` | config | `` |  | Optional explicit s3:// URI of the source text file. Leave blank to auto-resolve from the run's subject (source/original). |
| `asset_id` | Asset ID | `text` | config | `` |  | Asset the proxy and thumbnail belong to (used for the Derived key + downstream registration). Defaults to the ingest asset id resolved from the upstream payload. |
| `format` | Format Override | `text` | config | `` |  | Optional canonical text format for the proxy component (md, txt, csv, json, vtt, ...). Defaults to the source key's extension, normalized (plain->txt, markdown->md). |
| `thumbnail_dimension` | Thumbnail Dimension | `number (integer)` | config | `512` |  | Width and height for the square thumbnail in pixels. |
| `thumbnail_lines` | Thumbnail Lines | `number (integer)` | config | `28` |  | How many leading lines of the document to draw onto the thumbnail. |
| `max_source_bytes` | Max Source Bytes | `number (integer)` | config | `26214400` |  | Refuse sources above this size. A text viewing proxy is fetched whole by the browser viewer, so the ceiling protects the reader, not storage. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Publishes a plain-text source (txt, markdown, csv, html, xml, json, captions) |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
