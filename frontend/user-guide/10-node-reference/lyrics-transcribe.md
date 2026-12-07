# Transcribe Lyrics

`lyrics-transcribe` · latest **1.0.0** · runs as `lambda`

> Transcribes sung lyrics from an asset's music regions and emits timestamped cues (audio-intelligence B5).

Transcribes sung lyrics from an asset's music regions and emits timestamped cues. The lyrics twin of Transcribe Audio: identical output surface, so the same pipeline template and the same transcript viewer work against either, and the same pure-producer rule — it writes no metadata, and every mutation stays visible in the DAG as an Update Asset Metadata step (AR-5). Three things make it a lyrics node rather than a speech one. It reads Audio Normalize's 16 kHz mono asr_derivative, not the 44.1 kHz analysis master, and REFUSES the master rather than resampling: 44100 to 16000 is a non-integer ratio whose aliasing costs word error rate silently, and the derivative already exists — it just needs emit_asr_derivative turned on. It passes the audio's s3:// URI alongside any presigned URL, because an internal model runs in this account under its own role and reading the object beats minting a credential that can expire while the job queues. And it passes REGIONS rather than cropping: the serving runner holds the decoded samples, so a region is a slice there, and whoever crops must rebase — a double-applied offset is invisible in the output. Region times are carried through from upstream rather than re-derived, because two components deriving 'where the music is' from the same audio will eventually disagree, and the disagreement surfaces as cues attributed to the wrong span. Cue ends are clamped to the asset's probed duration: Whisper-family models routinely overshoot the media by hundredths of a second and the segment plane validates a batch all-or-nothing, so trimming one cue is the alternative to discarding the whole transcript. A repetitive transcript is flagged as a probable decode loop and REPORTED, never acted on — sung audio triggers loops far more than speech, but repeated lyrics are also just repeated lyrics.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `audio` |  | Output of Audio Normalize with emit_asr_derivative enabled — supplies the 16 kHz mono asr_derivative, the asset id, and any music regions the upstream detector found. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `transcript` |  | Timestamped lyric cues plus the asset-grain summary. Wire `segments` into Update Asset Metadata at grain=segments (itemsSourcePath) and `transcript_summary` into one at grain=asset (sourcePath). |
| `failure` |  | Emitted when transcription could not be attempted or the model failed. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `model` | Lyrics Model | `text` | config | `lyrics-transcribe-default` |  | Models Service alias for the lyrics transcription capability. |
| `audioS3Uri` | ASR Audio URI | `text` | config | `` |  | s3:// URI of the 16 kHz mono audio. Blank takes Audio Normalize's asr_derivative. |
| `assetId` | Asset ID | `text` | config | `` |  | Asset the lyrics belong to. |
| `language` | Language | `text` | config | `` |  | Optional ISO 639-1 hint; blank auto-detects. |
| `translate` | Translate To English | `boolean` | config | `false` |  |  |
| `durationSeconds` | Duration Override (s) | `text` | config | `` |  | Explicit media duration for clamping cue ends. Blank probes the asset. |
| `failOnEmpty` | Fail When No Lyrics | `boolean` | config | `false` |  | Off by default — an instrumental track legitimately has no lyrics. |
| `audioUrl` | Audio Url | `text` | wired | `` |  | Optional presigned URL for the same audio, used only by external providers. Internal models read the s3:// URI under their own role. |
| `regions` | Regions | `array` | wired |  |  | Optional explicit music spans as [{startMs, endMs}] in asset time; endMs 0 means to the end of the file. Leave empty to take them from upstream, or to transcribe the whole file when no detector has run. |
| `label` | Label | `text` | wired |  |  | Display label on the canvas. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Transcribes sung lyrics from an asset's music regions and emits timestamped |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
