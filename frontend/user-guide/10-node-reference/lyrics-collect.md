# Collect Lyrics

`lyrics-collect` · latest **1.0.0** · runs as `lambda`

> Reads a finished asynchronous lyrics transcription and emits timestamped cues (audio-intelligence B5). The second half of the chain Submit Lyrics Transcription, Wait For Async Job, Collect Lyrics.

Reads a finished asynchronous lyrics transcription and emits timestamped cues. The second half of the chain Submit Lyrics Transcription, Wait For Async Job, Collect Lyrics. Its output is the same sixteen keys Transcribe Lyrics emits, in the same shape, so a pipeline can swap the inline node for this pair without touching the metadata steps downstream and the transcript viewer never learns a second format. All of the arithmetic lives here rather than being split across the wait: clamping needs the result and the duration together, and putting the region bound in both halves is exactly what makes a double-applied offset invisible in the output. The media duration is carried across the wait from the submit node rather than re-probed, so both halves agree on one number even if the asset record changes in between. Cue ends are clamped to that duration because Whisper-family models routinely overshoot the media by hundredths of a second and the segment plane validates a batch all-or-nothing, so trimming one cue is the alternative to discarding the whole transcript. An upstream that self-skipped for lack of music arrives here with no job, which is answered with the ordinary empty result rather than an error. A repetitive transcript is flagged as a probable decode loop and REPORTED, never acted on — sung audio triggers loops far more than speech, but repeated lyrics are also just repeated lyrics. Pure producer: it writes no metadata, so wire segments into Update Asset Metadata at grain=segments and transcript_summary into one at grain=asset.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `completion_result` |  | Output of Wait For Async Job, carrying the job_id from Submit Lyrics Transcription plus the language, translate flag, regions and duration it forwarded. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `transcript` |  | Timestamped lyric cues plus the asset-grain summary. Wire `segments` into Update Asset Metadata at grain=segments (itemsSourcePath) and `transcript_summary` into one at grain=asset (sourcePath). |
| `failure` |  | Emitted when the job failed, or when no job handle reached this node. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `assetId` | Asset ID | `text` | config | `` |  | Optional override; normally carried from the submit node. |
| `failOnEmpty` | Fail When No Lyrics | `boolean` | config | `false` |  | Off by default — an instrumental track legitimately has no lyrics. |
| `label` | Label | `text` | wired |  |  | Display label on the canvas. |
| `regionStartMs` | Region Start Ms | `number` | wired | `0` |  | How far into the asset the transcribed audio began, in milliseconds. Non-zero only when the upstream fed a region-cropped stem, whose own timeline starts at zero. Every cue is shifted by this before being clamped, and this is the only place that rebase happens. |
| `durationSeconds` | Duration Seconds | `number` | wired |  |  | The ASSET's duration in seconds, used to clamp cue ends to the media. Supplied as a template ref because wait-for-async-job does not forward the submit node's data, so a duration 'carried across the wait' never arrives and the clamp runs unbounded. Falls back to the input payload, then to the transcript's own extent. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Reads a finished asynchronous lyrics transcription and emits timestamped cues |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
