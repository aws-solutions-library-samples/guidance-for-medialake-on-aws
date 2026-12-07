# Transcribe (Collect)

`transcribe-collect` · latest **1.0.0** · runs as `lambda`

> Reads a transcript from a speech-to-text job that has ALREADY finished, and emits it as node outputs — the full text, OpenTimelineIO-timed cues ready for a timeline write, and an asset-whole summary…

Reads a transcript from a speech-to-text job that has already finished, and emits it as node
outputs: the full text, OpenTimelineIO-timed cues ready for a timeline write, and an asset-whole
summary block. It never calls the provider and never polls: by the time it runs there is nothing
left to wait for.

It is the last step of an asynchronous transcription:

```
presign-url → transcribe-submit → wait-for-async-job → transcribe-collect → update-asset-metadata ×2
```

`transcribe-submit` starts the provider job (for example Amazon Transcribe), `wait-for-async-job`
parks the execution until the provider's completion event resumes it, and this node makes exactly
one read through the Models Service, which owns the provider credential and response shape. Leave
**Transcription Job ID** blank to take the job from the upstream Wait For Async Job node; set it
only to re-read a specific job.

Its outputs match [Transcribe Audio](../transcribe-audio/README.md), the node that transcribes
inline with a synchronous provider, apart from an added `job_id`. Both therefore feed the same two
`update-asset-metadata` steps (`itemsSourcePath: segments` and `sourcePath: transcript_summary`).
Like Transcribe Audio, it writes no metadata itself: pair it with one `update-asset-metadata` at
`grain=segments` and one at `grain=asset`.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `completion` |  | Output of the upstream Wait For Async Job node. Supplies the transcription job id (inputs.data.job_handle.job_id) when 'jobId' is not configured, and the asset id and model id from the job handle's metadata block. The metadata is the only channel that survives the pause — the pipeline's trigger payload is out of scope by the time this node runs — so the asset id is read from there before any fallback. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `transcript` |  | Carries output.text (the full transcript), output.language (detected or requested), output.segments (write-ready items — each {timeRange, payload} with OTIO start_time/duration in the range and label / speaker / confidence / language / translated in the payload — hand the list to an Update Asset Metadata step at grain=segments via itemsSourcePath), output.segment_count, output.character_count, output.asset_id, output.model_id, output.job_id, output.duration_seconds, output.clamped_count, output.dropped_count, output.slice_trimmed_count (cues cut to, or removed for having no, words the slice owns), output.skipped and output.status ('completed' \| 'empty'). Every one of those keys is present on EVERY outcome, including an empty transcript, so a downstream step never has to know which branch produced its input. output.transcript_summary is the asset-whole report pre-shaped in the field names of the governed sch-system-asset-transcript namespace, ready to hand to an Update Asset Metadata step at grain=asset via sourcePath — reference the block, not eight separate placeholders, because an unresolved placeholder is substituted as literal '{{...}}' text that a governed namespace will either store verbatim or reject with a 422. (The summary deliberately omits transcriptLayer: a pure producer cannot know which lane the pipeline's segment-writer step targets, so supply it statically on that step's metadata.) Downstream steps reference {{nodes.<alias>.output.text}} or iterate output.segments. |
| `failure` |  | Emitted when no job id can be resolved, the provider job failed (the provider's own reason is carried through), the job is somehow not yet complete — which would mean the execution was resumed too early, and is failed loudly rather than writing an empty transcript over a real one — or the transcript is empty while 'failOnEmpty' is on. This node performs no writes, so there are no write failures here: a rejected segment batch or summary write fails the downstream Update Asset Metadata step instead, where the target namespace is configured. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `jobId` | Transcription Job ID | `text` | config | `` |  | The provider job to read. Leave blank to take it from the upstream Wait For Async Job node's output, which is the normal wiring. Set it only to re-read a specific job — for example to reprocess a transcript without re-running the provider, since the job's result stays readable for as long as the provider retains it. |
| `assetId` | Asset ID | `text` | config | `` |  | The asset the audio belongs to. Optional for this node (it writes nothing); used to read the asset's probed duration for the cue-end clamp and carried on the outputs so downstream metadata steps can target it. Leave blank to take it from the job handle's metadata, which is where the submit step recorded it. |
| `durationSeconds` | Media Duration (seconds) | `text` | config | `` |  | Upper bound used to clamp cue ends. Models routinely report a final cue that ends a few hundredths of a second past the media, and the segment write is validated all-or-nothing, so one overshooting cue would discard the whole transcript. Leave blank and the node reads the asset's own probed duration, which is the value the write path validates against; set it (literal or an upstream reference) only to override that. |
| `sliceStartSeconds` | Slice Start (seconds) | `text` | config | `` |  | With Slice End: the slice of the asset's timeline this transcript is published as, for media staged with padding (a live-source window). A cue the model times word by word keeps only the words that start inside the slice, so a word in the padding is published once, by the slice it starts in. Leave both blank to keep every cue whole. |
| `sliceEndSeconds` | Slice End (seconds) | `text` | config | `` |  | With Slice Start: where the slice ends on the asset's timeline (exclusive). A word that starts at or after it belongs to the next slice. |
| `timeOffsetSeconds` | Media Offset (seconds) | `text` | config | `` |  | Where the transcribed media starts on the asset's timeline, so its word times can be compared with the slice. The same value the segment write takes as its time offset. Negative when the media starts before the asset (a cut's first window). Blank is 0. |
| `failOnEmpty` | Fail On Empty Transcript | `boolean` | config | `false` |  | Treat 'no speech found' as a failure. Off by default because silence is a legitimate answer — a music bed or room tone should not break a run that also does other work. Turn it on in a transcription-only pipeline where an empty result means something went wrong upstream. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Reads a transcript from a speech-to-text job that has ALREADY finished, and |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
