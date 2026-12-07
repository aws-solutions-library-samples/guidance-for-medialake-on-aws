# Align Words

`align-words` · latest **1.0.0** · runs as `lambda`

> Collects a finished wav2vec2 forced-alignment job and emits the timed WORD LIST the sentence splitter consumes. Pair it with Submit Word Alignment across a Wait For Async Job step.

Collects a finished wav2vec2 forced-alignment job and emits the timed WORD LIST the sentence splitter consumes. Pair it with Submit Word Alignment across a Wait For Async Job step. Emits words as {word, start, end} in seconds — the shape Submit Sentence Split reads — alongside the transcript it aligned, so the pair downstream can rebuild the same string the splitter's character offsets index. Refuses if the transcript it holds no longer matches the one that was submitted, because word timings mapped onto different words would give every sentence a slightly wrong time and carry the wrong audio into its voiceprint.

### Inputs

- `completion_result` — async_job_result, any. Output of the upstream Wait For Async Job node. Supplies the alignment job id and, from the job handle's metadata, the digest of the transcript that was submitted.

### Outputs

- `words` — any. output.words is [{word, start, end}] in seconds — point Submit Sentence Split's 'words' config at it (a whole-value reference), since across a Wait For Async Job step the resume payload carries only the job handle. Also carries output.word_count, output.audio_uri, output.audio_duration_sec and output.job_id.
- `failure` — error. Emitted when no job id can be resolved, the job did not succeed, the job returned no words list, a word row has no usable start/end, or nothing aligned while failOnEmpty is on.

Runs as `lambda`.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `completion_result` |  | Output of the upstream Wait For Async Job node. Supplies the alignment job id and, from the job handle's metadata, the digest of the transcript that was submitted. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `words` |  | words_artifact points to globally aligned timed words. asr_probability_coverage and asr_probability_matches report how much Whisper confidence landed; sparse coverage is refused by default. |
| `failure` |  | Emitted when no job id can be resolved, the job did not succeed, the job returned no words list, a word row has no usable start/end, or nothing aligned while failOnEmpty is on. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `failOnEmpty` | Fail when nothing aligned | `boolean` | config | `true` |  | Fail rather than emit an empty word list. On by default: an empty list is indistinguishable from silence downstream, and the sentence splitter would refuse anyway with a message about words rather than about alignment. |
| `asrWordsArtifact` | Asr Words Artifact | `json` | wired |  |  | The ASR's [{word, probability}] rows as an artifact reference — normally {{nodes.transcribe.output.asr_words_artifact}}. When present, WHISPER's per-word confidence replaces the wav2vec2 aligner's CTC posterior on every globally aligned word. Split or merged tokens remain unmeasured instead of causing a greedy jump to an unrelated repeated word. |
| `minimumAsrProbabilityCoverage` | Minimum ASR probability coverage | `number` | config | `0.9` |  | Minimum share of joinable aligned words that must receive Whisper probability before output is accepted. Defaults to 0.9. |
| `failOnSparseAsrProbabilityCoverage` | Fail on sparse ASR probability coverage | `boolean` | config | `true` |  | Refuse output below the configured coverage floor instead of publishing zero or biased sentence confidence. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Collects a finished wav2vec2 forced-alignment job and emits the timed WORD |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
