# Source Media Info

`source-media-info` · latest **1.0.0** · runs as `lambda`

> Extracts technical media info (container, tracks, codecs, resolution, frame rate, duration, bit rate) from every file of the source representation with MediaInfo (WASM), including a partial upload.

Extracts technical media info (container, video/audio/text tracks, codecs, resolution, frame rate, duration, bit rate) from the original/source asset using MediaInfo (WASM). Reads only the byte ranges MediaInfo needs from S3 (container header, plus the trailer when required) instead of downloading the whole file.

### Uploads still in progress (1.1.0)

From 1.1.0 (working from 1.1.1, which declares the constraint the platform needs to hand it a `receiving` asset) the node also probes an asset whose upload has not finished: a multipart upload
whose first part registered the asset (S3 connector 3.8.0 with `partIngest`, started by
**Object Ingest Started**). Its location is `receiving` and the object does not exist yet,
so the node reads the upload's first part with S3 GetPart instead.

- The output carries `partial_object: true`, `technical.upload_id` and
  `technical.available_bytes` (the first part's size). MediaInfo saw only that part, so
  file size, duration and bit rate may be estimates or missing; a container whose index
  sits at the end (non-fast-start MP4) may report little.
- A partial result is never written back to the asset and never promotes the source
  representation. Probe again after **Wait for Ingest** for the authoritative result.
- The pipeline's role needs `s3:GetIncompleteUpload` on the source bucket (granted by
  the platform).

## Inputs

| Handle | Types | Description |
|---|---|---|
| `source` |  | The original/source asset to analyze. Resolved from the upstream payload (e.g. an ingest trigger) or an explicit Source URI. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `metadata` |  | Extracted technical media info object. Also carries the resolved source_uri forward, so downstream media-processing nodes (e.g. mediaconvert-submit) can consume it as the source video/s3_uri. |
| `failure` |  | Emitted when media info extraction fails |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `source_uri` | Source URI | `text` | config | `` |  | Optional explicit s3:// URI of the source object. Leave blank to auto-resolve from the upstream payload (detail.uri / s3_uri / bucket+key, or the canonical asset path). |
| `max_head_bytes` | Max Head Bytes | `number (integer)` | config | `4194304` |  | Maximum number of bytes to read from the start of the file in a single ranged request while MediaInfo parses the container header. |
| `enable_trailer_fetch` | Enable Trailer Fetch | `boolean` | config | `true` |  | Allow reading from the end of the file when the container index/metadata lives in the trailer (e.g. non-fast-start MP4 with a trailing moov). Still never downloads the whole file. |
| `max_total_bytes` | Max Total Bytes | `number (integer)` | config | `16777216` |  | Hard cap on the total number of bytes read across all ranged requests. Acts as a safety budget so a pathological file can never be fully downloaded. |
| `write_back` | Write Back To Asset | `boolean` | config | `true` |  | Publish a SourceMediaInfoExtracted event so the extracted info is persisted onto the asset's metadata under the configured namespace. |
| `metadata_namespace` | Metadata Namespace | `text` | config | `technical` |  | Asset metadata namespace the extracted info is written to when Write Back is enabled. |
| `include_raw` | Include Raw MediaInfo | `boolean` | config | `false` |  | Include the full, unflattened MediaInfo track objects in the output (verbose). |
| `promote_source_original` | Promote Source Original | `boolean` | config | `true` |  | Add the "original" purpose to the asset's source_original representation and write the probed technical metadata onto it. Skipped when the Asset Service URL is unset or the asset id cannot be resolved. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Extracts technical media info (container, tracks, codecs, resolution, frame |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
