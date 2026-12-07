# Collect Song Structure

`structure-collect` · latest **1.0.0** · runs as `lambda`

> Reads a completed song-structure job after Wait For Async Job resumes the execution and emits three things (audio-intelligence B4): section_items, OTIO timeline segments ready for Update Asset…

Reads a completed song-structure job after Wait For Async Job resumes the execution and emits three things: section_items, OTIO timeline segments ready for Update Asset Metadata at grain=segments (the audio.song-structure lane); structure, the asset-grain summary of per-region BPM, section counts, the model pin and whether separation's stems were reused; and beats_artifact_uri, a POINTER to the beat grid rather than the grid itself. Beats are referenced because a three-minute track is ~360 beats and a two-hour asset with an hour of music is tens of thousands — Step Functions state caps at 256 KB and the segments route at 1,000 items per call, so inlining them would work on one clip and fail on the content this feature exists for. Section times are NOT rebased here: the serving container already converted every section, beat and downbeat to asset time, because it is the only place that knows how each region was cropped. Unrecognised labels are published with unknownLabel=true rather than dropped, since discarding sections would leave gaps in a lane that read as 'nothing happens here'. A skipped upstream yields empty lists and status=skipped so the metadata writers no-op instead of publishing an empty lane over a good one.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `completion_result` |  | Resumed payload from Wait For Async Job, carrying the structure job's id. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `structure` |  | section_items for the segments lane, the asset-grain structure summary, and beats_artifact_uri. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `assetId` | Asset ID | `text` | config | `` |  | Asset the structure belongs to. Leave blank to read it from the upstream output. |
| `label` | Label | `text` | wired |  |  | Display label on the canvas. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Reads a completed song-structure job after Wait For Async Job resumes the |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
