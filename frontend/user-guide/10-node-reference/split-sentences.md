# Split Sentences

`split-sentences` · latest **1.0.0** · runs as `lambda`

> Reads a finished SaT job and turns its character spans into TIMED sentences — the unit everything downstream works in: one voiceprint per sentence, one speaker label per sentence, one row per…

Reads a finished SaT job and turns its character spans into TIMED sentences — the unit everything downstream works in: one voiceprint per sentence, one speaker label per sentence, one row per sentence in the transcript. That the unit is the sentence is not a guess: Media2Cloud V6's observed run trimmed 7 outliers from 263 sentences, and floor(263 x 0.03) = 7 matches its 97th percentile exactly. A sentence's time comes from the first and last ASR word its character span overlaps, never from interpolating the offset across the duration — speech rate varies and silence occupies time but no characters. Rebuilds the submitted string from the word list and REFUSES to continue if the digest differs, because character offsets are meaningless without the exact string they index and a changed word list would give every sentence a slightly wrong time with nothing raising.

### Inputs

- `job` — any. The resumed Wait For Async Job payload, plus the ASR word list the offsets index.

### Outputs

- `output` — any. sentences with start, end, text and word_id_range, plus any span no word anchored. Consumed by Submit Voiceprints.

Runs as `lambda`.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `job` |  | The resumed Wait For Async Job payload, plus the ASR word list the offsets index. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `output` |  | sentences with start, end, text and word_id_range, plus any span no word anchored. Consumed by Submit Voiceprints. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `words` | Timed words | `text` | config | `` |  | The SAME word list that was submitted, as a whole-value reference. Required whenever this node sits across a Wait For Async Job step from its producer: SaT returns CHARACTER OFFSETS into the joined word string, so the offsets are meaningless without the words they index — and a paused execution's resume payload carries only the job handle, not the upstream data. Leave blank only when the word list is genuinely present in this node's own input payload. |
| `wordsPath` | Words path | `text` | config | `` |  | Dotted path to the word list within this node's input payload, used when 'words' is not set. Defaults to the path the submit step recorded, then to 'words'. |
| `wordsArtifact` | Words Artifact | `json` | wired |  |  | The SAME word rows that were submitted, as an artifact reference — normally {{nodes.<align>.output.words_artifact}}. SaT's character offsets index that exact list, and the digest check proves the bytes match. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Reads a finished SaT job and turns its character spans into TIMED sentences — |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
