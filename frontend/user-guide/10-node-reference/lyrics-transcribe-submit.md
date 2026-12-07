# Submit Lyrics Transcription

`lyrics-transcribe-submit` · latest **1.0.0** · runs as `lambda`

> Queues an asynchronous lyrics transcription and returns a job handle for Wait For Async Job to park on (audio-intelligence B5).

Queues an asynchronous lyrics transcription and returns a job handle for Wait For Async Job to park on. Use this, followed by Wait For Async Job and Collect Lyrics, whenever the lyrics model runs locally or the audio is long. The reason is a service limit rather than a preference: API Gateway terminates a connection at 29 seconds, and the pinned Whisper model decodes at roughly a quarter of real time on its arm64 Lambda, so two minutes of audio needs about thirty seconds and the inline call simply times out with an error that names nothing about the cause. At that rate anything over about a hundred seconds of audio excludes the inline route, which is most music. Transcribe Lyrics remains the right node for an external provider that answers in a second or two, where a queue, a wait state and a second Lambda would all be overhead — which of the two fits is a property of the alias, and the pipeline author knows it where neither node can infer it. This node resolves the audio and the music regions and does nothing else: it reads Audio Normalize's 16 kHz mono asr_derivative and REFUSES the 44.1 kHz analysis master rather than resampling at a non-integer ratio that costs word error rate silently, it passes the s3:// URI alongside any presigned URL because an internal model reads the object under its own role, and it passes regions rather than cropping because the serving runner holds the decoded samples. Clamping, rebasing and summarising all need the result, so they belong to Collect Lyrics — putting the region bound in both halves is exactly the mistake that makes a double-applied offset invisible in the output. The media duration is resolved here and carried across the wait so both halves clamp against one number even if the asset record changes in between.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `audio` |  | Output of Audio Normalize with emit_asr_derivative enabled — supplies the 16 kHz mono asr_derivative, the asset id, and any music regions the upstream detector found. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `job_handle` |  | Flat job_id and event_source for Wait For Async Job, plus the language, translate flag, regions and duration that Collect Lyrics needs on the far side of the wait. |
| `failure` |  | Emitted when the transcription could not be submitted. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `model` | Lyrics Model | `text` | config | `lyrics-transcribe-default` |  | Models Service alias for the lyrics transcription capability. |
| `audioS3Uri` | ASR Audio URI | `text` | config | `` |  | s3:// URI of the 16 kHz mono audio. Blank takes Audio Normalize's asr_derivative. |
| `assetId` | Asset ID | `text` | config | `` |  | Asset the lyrics belong to. |
| `language` | Language | `text` | config | `` |  | Optional ISO 639-1 hint; blank auto-detects. |
| `translate` | Translate To English | `boolean` | config | `false` |  |  |
| `durationSeconds` | Duration Override (s) | `text` | config | `` |  | Explicit media duration, carried across the wait for clamping. Blank probes the asset. |
| `audioUrl` | Audio Url | `text` | wired | `` |  | Optional presigned URL for the same audio, used only by external providers. Internal models read the s3:// URI under their own role. |
| `regions` | Regions | `array` | wired |  |  | Music spans to transcribe as [{startMs, endMs}] in milliseconds, normally carried from an upstream detector. endMs 0 or absent means to the end of the file. An empty list means the whole file, which is every asset today because there is no music detector yet. An unresolved {{...}} reference is REFUSED rather than read as 'no regions', because an empty list means the whole file and falling through would transcribe the entire asset and report success. Speech regions in SECONDS belong to Submit Speech Transcription, which states that contract instead of inferring it. |
| `label` | Label | `text` | wired |  |  | Display label on the canvas. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Queues an asynchronous lyrics transcription and returns a job handle for Wait |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
