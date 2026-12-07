# Audio Analysis (submit)

`audio-analysis-submit` · latest **1.0.0** · runs as `lambda`

> Submits a speaker diarization, music detection, music identification, lyric transcription or lyric alignment job to the Models Service and hands back a job handle.

Submits one audio analysis job to the Models Service and returns a job handle for a downstream Wait For Async Job step. Pick the analysis: speaker diarization (who speaks when), music detection (where music plays), music identification (which recording plays, and when), lyric transcription (what is sung, as text) or lyric alignment (what is sung, line by line and word by word, timed). Each is one provider task over the whole file, so the node never waits; a Wait For Async Job step resumes the pipeline when the job finishes, and Audio Analysis (collect) turns the result into timeline rows.

The model defaults to AudioShake's model for the chosen analysis (`audioshake/diarization`, `audioshake/music_detection`, `audioshake/music_identification`, `audioshake/transcription`, `audioshake/alignment`). AudioShake needs its provider onboarded with an API key, and it bills credits per minute of audio analysed. An alias or any other `providerId/providerModelId` reference works too, as long as the model serves the chosen analysis; the Models Service refuses a model reached through the wrong analysis before any job exists.

The lyric analyses take an optional Language (an ISO 639-1 code such as `en`; a region such as `en-US` is accepted and cut to its language). Blank or `auto` lets AudioShake detect it. Lyric alignment also takes an optional Transcript: the lyrics to place in time. Without one, AudioShake transcribes the audio first and aligns its own transcription. Either setting on an analysis that has no use for it fails the step instead of being dropped, so an alignment is never billed against AudioShake's transcription while you believed yours was used. AudioShake's transcription returns plain text with no timing, so use the alignment when you want a Lyrics lane.

The audio is sent as an `s3://` location, never as a link: set Audio URI, or place the node after a Presigned URL step (its `uri`, not its `url`) or Audio Normalize. The Models Service presigns the location when it submits the provider task, so a queued job never holds a link that can expire while it waits. The whole file is analysed; there are no region or stem options.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `audio` |  | Any upstream step. The audio is read from Audio URI when set, else from the upstream output's uri (Presigned URL), normalized.uri (Audio Normalize), audio_uri or s3_uri — always an s3:// location. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `job_handle` |  | Models Service job reference ({event_source, job_id}) for Wait For Async Job, plus the analysis and asset the collect step reads back from metadata. |
| `failure` |  | Emitted when the job could not be submitted. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `analysis` | Analysis | `select` | config |  |  | What to find. Speaker diarization: who speaks when, written as speaker turns. Music detection: where music plays. Music identification: which recording plays, and when. Lyric transcription: the lyrics as text, untimed. Lyric alignment: the lyrics line by line and word by word, timed. |
| `model` | Model | `text` | config | `` |  | Models Service alias, or a providerId/providerModelId reference, for the chosen analysis. Leave blank for AudioShake's model: audioshake/diarization, audioshake/music_detection, audioshake/music_identification, audioshake/transcription or audioshake/alignment. AudioShake needs its provider onboarded with an API key and bills credits per minute of audio analysed. |
| `audioUri` | Audio URI | `text` | config | `` |  | Optional explicit s3:// URI of the audio to analyse. Leave blank to read it from the upstream output. Sent as an S3 location; the Models Service presigns it when it submits the task, so a queued job never holds a link that can expire. |
| `language` | Language | `text` | config | `` |  | Lyric analyses only, optional: the language of the lyrics as an ISO 639-1 code such as en, or with a region such as en-US (sent as en). Leave blank, or auto, to let AudioShake detect it. |
| `transcript` | Transcript | `text` | config | `` |  | Lyric alignment only, optional: the lyrics to place in time, one line per line, or a reference to an upstream step's text. Leave blank to let AudioShake transcribe the audio before it aligns. |
| `assetId` | Asset ID | `text` | config | `` |  | Asset the analysis belongs to. Defaults to the upstream asset id. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Submits a speaker diarization, music detection, music identification, lyric |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
