# Office to PDF (LibreOffice)

`office-to-pdf` · latest **1.0.0** · runs as `lambda`

> Converts a source office document (DOC/DOCX, XLS/XLSX, PPT/PPTX, ODT/ODS/ODP, RTF, TXT, CSV) to PDF via headless LibreOffice.

Converts a source office document (DOC/DOCX, XLS/XLSX, PPT/PPTX, ODT/ODS/ODP, RTF, TXT, CSV) to PDF via headless LibreOffice. The PDF is written to the managed Derived bucket with a tenant-scoped key and emitted as a ready-to-register managed component under output.pdf — which document-proxy consumes automatically for thumbnail generation.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `source` |  | The original/source office document to convert: the run's subject asset (its source/original representation, resolved by the Asset Service), or an explicit Source URI. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `pdf` |  | Converted PDF (managed origin) + a ready-to-register component under output.pdf. |
| `failure` |  | Emitted when the document cannot be converted. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `source_uri` | Source URI | `text` | config | `` |  | Optional explicit s3:// URI of the source document. Leave blank to use the source/original representation of the run's subject asset (or of Asset ID when set), resolved by the Asset Service. |
| `asset_id` | Asset ID | `text` | config | `` |  | Asset the PDF belongs to (used for the Derived key + downstream registration). Defaults to the ingest asset id resolved from the upstream payload. |
| `conversion_timeout_seconds` | Conversion Timeout (s) | `number (integer)` | config | `480` |  | Maximum time allowed for the LibreOffice conversion subprocess. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Converts a source office document (DOC/DOCX, XLS/XLSX, PPT/PPTX, ODT/ODS/ODP, |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
