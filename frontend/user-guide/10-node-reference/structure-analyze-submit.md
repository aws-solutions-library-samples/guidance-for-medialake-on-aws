# Analyze Song Structure (submit)

`structure-analyze-submit` · latest **1.0.0** · runs as `lambda`

> Submits a song-structure analysis job to the Models Service asynchronously and emits a job handle for Wait For Async Job (audio-intelligence B4).

Submits a song-structure analysis job to the Models Service asynchronously and emits a job handle for Wait For Async Job. The structure twin of Separate Stems (submit): same self-skip on no music, same region hints, same alias indirection, same flat {event_source, job_id} handle. What differs is stemsManifestUri — All-In-One runs HTDemucs itself, separation has already done that work, and Demucs is the dominant cost in the pipeline, so the separation result's manifest rides the request and the serving container reuses those stems instead of re-separating. Passing it is a v1 requirement rather than an optimization: without it every structure job silently pays for a second full separation and still returns a correct-looking answer. That reuse is also the only reason structure waits on separation at all. Regions are carried through from upstream rather than re-derived, because the serving container pairs them with the manifest's regions by index and refuses to reuse a span that does not match.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `audio` |  | Output of Collect Stems — the analysis master's URI, the regions separation used, and stems_manifest_uri for reuse. Also accepts Audio Normalize output directly, in which case structure separates for itself. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `job_handle` |  | Models Service job reference ({event_source, job_id}) for Wait For Async Job. Null when the node self-skipped. |
| `failure` |  | Emitted when the job could not be submitted. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `model` | Structure Model | `text` | config | `audio-structure-default` |  | Models Service alias for the structure capability. |
| `stemsManifestUri` | Stems Manifest URI | `text` | config | `` |  | Separation result manifest to reuse stems from. Leave blank to take it from the upstream Collect Stems output. |
| `audioUri` | Audio URI | `text` | config | `` |  | Optional explicit s3:// URI of the analysis master. |
| `assetId` | Asset ID | `text` | config | `` |  | Asset the analysis belongs to. |
| `requireMusic` | Only When Music Detected | `boolean` | config | `true` |  | Skip this node when the upstream detector reports no music. |
| `label` | Label | `text` | wired |  |  | Display label on the canvas. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Submits a song-structure analysis job to the Models Service asynchronously |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
