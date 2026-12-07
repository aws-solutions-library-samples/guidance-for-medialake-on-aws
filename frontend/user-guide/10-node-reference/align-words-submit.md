# Submit Word Alignment

`align-words-submit` · latest **1.0.0** · runs as `lambda`

> Submits a transcript and the audio it was transcribed from to wav2vec2 CTC forced alignment, handing a job handle to a Wait For Async Job step. Pair it with Align Words.

Submits a transcript and the audio it was transcribed from to wav2vec2 CTC forced alignment, handing a job handle to a Wait For Async Job step. Pair it with Align Words. This is the step m2cv6 performs between transcription and sentence splitting — its speech-diarization workflow runs one operation named 'Run whisper, align, sentence splitting models' per chunk. Alignment is what turns an ASR transcript's SEGMENT bounds into WORD timings, and word timings are the only thing carrying both characters and time, which is what SaT's character offsets have to be mapped back onto. Nothing here decodes: the transcript is an input and the answer is where each of its words sits.

### Inputs

- `transcript` — any. The transcription step's output, carrying the text to place in time.

### Outputs

- `output` — any. event_source and job_id flat at the top, plus the digest of the submitted transcript and the audio URI it was aligned against.

Runs as `lambda`.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `transcript` |  | The transcription step's output, carrying the text to place in time. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `output` |  | event_source and job_id flat at the top, plus the digest of the submitted transcript and the audio URI it was aligned against. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `audioUri` | Audio (s3:// URI) | `text` | config | `` |  | The 16 kHz mono WAV the transcript was produced from — normally audio-normalize's asr_derivative. It must be the SAME audio the transcript came from: aligning a transcript against different audio returns timings that are confidently wrong rather than an error. Leave blank to take the upstream payload's audio_uri. |
| `transcriptPath` | Transcript path | `text` | config | `text` |  | Dotted path to the transcript text within the upstream payload. Defaults to 'text', which is what the transcription collect step emits. |
| `spanSeconds` | Alignment span budget (seconds) | `number` | config | `60` |  | Only used when the transcript covers more than 120 s, which is the longest audio the aligner can encode in one forward pass. Above that the transcript is split into spans of roughly this length, cut at ASR cue boundaries so each crop lands in a pause, and each span is aligned separately with its times offset back into asset time. Assets short enough for a single pass ignore this. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Submits a transcript and the audio it was transcribed from to wav2vec2 CTC |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
