# Submit Sentence Split

`split-sentences-submit` · latest **1.0.0** · runs as `lambda`

> Joins the ASR word list into one string and submits it to SaT (segment-any-text) for sentence segmentation, handing a job handle to a Wait For Async Job step. Pair it with Split Sentences.

Joins the ASR word list into one string and submits it to SaT (segment-any-text) for sentence segmentation, handing a job handle to a Wait For Async Job step. Pair it with Split Sentences. The text is built from the WORD LIST rather than from the transcriber's own transcript, because the collect step has to map SaT's character offsets back to times and words are the only thing carrying both characters and timing — a transcript's punctuation, casing and spacing differ, so its offsets would refer to a string that cannot be reconstructed from words. Records the SHA-256 of exactly what it sent so the collect step can prove it rebuilt the same string.

### Inputs

- `words` — any. Timed words from transcription.

### Outputs

- `output` — any. event_source and job_id flat at the top, plus the digest of the submitted text and the path the words came from.

Runs as `lambda`.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `words` |  | Timed words from transcription. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `output` |  | event_source and job_id flat at the top, plus the digest of the submitted text and the path the words came from. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `wordsPath` | Words Path | `text` | wired | `words` |  | Dot path to the ASR word list, each row needing word (or text), start and end. Recorded in the job metadata so the collect step rebuilds the string from the same list. |
| `threshold` | Threshold | `number` | wired |  |  | Boundary probability above which a token ends a sentence. Leave null for the model's own default. A lower value splits more. |
| `wordsArtifact` | Words Artifact | `json` | wired |  |  | The aligner's word rows, as an artifact reference — normally {{nodes.<align>.output.words_artifact}}. Preferred over wordsPath, which cannot reach across the wait this node's producer sits behind. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Joins the ASR word list into one string and submits it to SaT |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
