# Submit Speech Transcription

`transcribe-speech-submit` · latest **1.0.0** · runs as `lambda`

> Queues an asynchronous SPEECH transcription and returns a job handle for Wait For Async Job to park on.

Queues an asynchronous SPEECH transcription and returns a job handle for Wait For Async Job to park on. This is Media2Cloud V6's 'Run whisper, align, sentence splitting models' state, and it is the transcribe half of the diarization chain: Submit Speech Transcription, then Wait For Async Job, then Collect Speech Transcription. It exists as its own node rather than borrowing the lyrics pair because the two callers want opposite treatment of the spans they pass. A music detector emits milliseconds and its spans are already the size it chose, so widening them would transcribe speech either side of a song. The speech segmenter emits SECONDS and its spans are turn boundaries, a diarization answer that can be a fraction of a second long and is not decodable as it stands. Serving both from one node meant inferring the caller from the region shape at runtime and gating the widening on that guess, which is one silent flip away from either mistake. So this node takes seconds only, states the contract instead of detecting it, and owns the decode-window planning: regions closer than the merge gap become one contiguous window, and a window still under the floor is padded up to it. Neither operation can drop audio, since a window is only ever the same size or larger. Clamping, cue merging and summarising all need the result, so they belong to Collect Speech Transcription — putting the region arithmetic in both halves is exactly what makes a double-applied offset invisible in the output.

### Inputs

- `audio` — audio, s3_uri, any. Output of Diarize Segment, carrying speech_regions in seconds, plus Audio Normalize's 16 kHz mono asr_derivative and the asset id.

### Outputs

- `job_handle` — async_job_handle. Flat job_id and event_source for Wait For Async Job, plus the language, translate flag, decode windows and duration that Collect Speech Transcription needs on the far side of the wait.
- `failure` — error. Emitted when the transcription could not be submitted.

Runs as `lambda`.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `audio` |  | Output of Diarize Segment, carrying speech_regions in seconds, plus Audio Normalize's 16 kHz mono asr_derivative and the asset id. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `job_handle` |  | Flat job_id and event_source for Wait For Async Job, plus the language, translate flag, decode windows and duration that Collect Speech Transcription needs on the far side of the wait. |
| `failure` |  | Emitted when the transcription could not be submitted. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `model` | Speech Model | `text` | config | `speech-transcribe-default` |  | Models Service alias for the speech transcription capability. |
| `audioS3Uri` | ASR Audio URI | `text` | config | `` |  | s3:// URI of the 16 kHz mono audio. Blank takes Audio Normalize's asr_derivative. |
| `assetId` | Asset ID | `text` | config | `` |  | Asset the transcript belongs to. |
| `language` | Language | `text` | config | `` |  | Optional ISO 639-1 hint. |
| `translate` | Translate To English | `boolean` | config | `false` |  |  |
| `durationSeconds` | Duration Override (s) | `text` | config | `` |  | Explicit media duration, carried across the wait for clamping. Blank probes the asset. |
| `beamSize` | Beam size | `number` | config |  |  | Decoder beam width (m2cv6's asr_cfg.beam_size, which it runs at 2). Leave blank for the model's own default — the internal ONNX ASR decodes greedily at 1. Beam search costs one forward pass per beam per token, so 2 roughly DOUBLES decode time: m2cv6 can afford it because it fans out over 6-minute chunks, while this path decodes the whole asset and a 10-minute programme already uses most of the Lambda wall at width 1. Range 1-5, the same bound m2cv6 validates. |
| `initialPrompt` | Initial prompt | `text` | config |  |  | Prior text to condition the decoder on (m2cv6's asr_cfg.initial_prompt, default empty). Use it to inject domain vocabulary — names, product terms, spellings — that the model would otherwise get consistently wrong. It is placed before the transcript prompt as prior text: it is not transcribed and does not appear in the output. Keep it short; the prompt shares the decoder's positional budget with the transcript. |
| `audioUrl` | Audio Url | `text` | wired |  |  | Optional presigned URL for the same audio, used only by external providers. Internal models read the s3:// URI under their own role. |
| `regions` | Regions | `array` | wired |  |  | Speech spans to transcribe as [{start, end}] in SECONDS — the unit the segmenter's frame arithmetic works in. Normally a reference such as {{nodes.segment.output.speech_regions}}. A millisecond span is REFUSED rather than guessed at; that shape belongs to the lyrics path. An unresolved reference is also refused, because falling back to the whole file would transcribe the entire asset and report success. Empty means no speech was found, which self-skips rather than becoming a whole-file pass. |
| `mergeGapSeconds` | Merge Gap Seconds | `number` | wired |  |  | Regions closer than this are decoded as ONE contiguous window (default 2.0). Coarser than the segmenter's speech_group_max_gap_sec on purpose: that decides what is one speaker turn, this decides what is worth a separate decoder invocation, and a decoder wants context more than tight boundaries. |
| `minWindowSeconds` | Min Window Seconds | `number` | wired |  |  | A decode window shorter than this is padded up to it (default 5.0). Whisper does not return nothing on a fragment, it repeats: measured, one short region produced ninety-odd repetitions of 'Okay.'. This is a FLOOR and not a target — padding a fragment out to a long window makes a window that is mostly silence, which is the other way to make the model loop. |
| `padSeconds` | Pad Seconds | `number` | wired |  |  | Lead-in and tail added to every window (default 0.5). Tested as a suspected cause of lost speech at the head of each window and kept: making it conditional took the sentence count from 21/21/17 across three runs to 10/10. Do not change it without deploying and measuring, with repeats — the decoder is not deterministic. |
| `label` | Label | `text` | wired |  |  | Display label on the canvas. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Queues an asynchronous SPEECH transcription and returns a job handle for Wait |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
