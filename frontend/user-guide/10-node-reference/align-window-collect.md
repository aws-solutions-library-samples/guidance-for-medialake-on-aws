# Align Words (Collect Windows)

`align-window-collect` · latest **1.0.0** · runs as `lambda`

> Gathers every batch's finished forced alignment after a map-items fan-out of Submit Alignment Window and emits the timed word list the sentence splitter reads, with Align Words' outputs.

Gathers every batch's finished wav2vec2 forced alignment after a map-items fan-out of Submit Alignment Window and emits the timed word list the sentence splitter consumes, with the same outputs as Align Words.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `map_result` |  | map-items' output (reduce strategy 'manifest'): manifest_uri, map_run_id, chunk_count, empty. Every chunk output must carry the job_id align-window-submit wrote. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `words` |  | words_artifact points to the timed words of every batch, in order. asr_probability_coverage and asr_probability_matches report how much Whisper confidence landed; sparse coverage is refused by default. |
| `failure` |  | Emitted when the manifest is missing or unreadable, a batch's job did not succeed, a job returned no words list, a word row has no usable start/end, or nothing aligned while failOnEmpty is on. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `failOnEmpty` | Fail when nothing aligned | `boolean` | config | `true` |  | Fail rather than emit an empty word list. On by default: an empty list is indistinguishable from silence downstream, and the sentence splitter would refuse anyway with a message about words rather than about alignment. |
| `asrWordsArtifact` | Asr Words Artifact | `json` | wired |  |  | The ASR's [{word, probability}] rows as an artifact reference — normally {{nodes.transcribe.output.asr_words_artifact}}. When present, WHISPER's per-word confidence replaces the wav2vec2 aligner's CTC posterior on every globally aligned word, joined over the whole document. |
| `minimumAsrProbabilityCoverage` | Minimum ASR probability coverage | `number` | config | `0.9` |  | Minimum share of joinable aligned words that must receive Whisper probability before output is accepted. Defaults to 0.9. |
| `failOnSparseAsrProbabilityCoverage` | Fail on sparse ASR probability coverage | `boolean` | config | `true` |  | Refuse output below the configured coverage floor instead of publishing zero or biased sentence confidence. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Gathers every batch's finished forced alignment after a map-items fan-out of |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
