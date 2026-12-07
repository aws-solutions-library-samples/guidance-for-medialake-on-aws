# Cluster Speakers

`cluster-speakers` · latest **1.0.0** · runs as `lambda`

> Global speaker clustering over per-SENTENCE voiceprints.

Global speaker clustering over per-SENTENCE voiceprints. Agglomerative (average linkage) with the speaker count CHOSEN per asset by enumerating k and scoring each clustering on a silhouette/Calinski-Harabasz blend, then trimming a proportionate share of worst-fitting sentences. Replicates the Media2Cloud V6 diarization workflow's global clustering stage from its runtime clu_cfg — including that the unit is the sentence, which its observed run pins exactly: it trimmed 7 outliers from 263 sentences and floor(263 x 0.03) = 7 matches its 97th percentile. Reduce step: takes every sentence voiceprint for one asset and returns one stable speaker label per sentence. Nothing upstream provides identity — the segmentation step reports only how many people were speaking at a time, because pyannote's local speaker indices are scoped to a 10-second window and must never be stitched.

### Inputs

- `voiceprints` — any. Sentences carrying 256-d WeSpeaker voiceprints and their times, from Collect Voiceprints.

### Outputs

- `output` — any. One stable speaker label per clusterable sentence, plus the clustering provenance (method, k, outliers removed) the transcript document reports.

Runs as `lambda`.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `voiceprints` |  | Sentences carrying 256-d WeSpeaker voiceprints and their times, from Collect Voiceprints. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `output` |  | One stable speaker label per clusterable sentence, plus the clustering provenance (method, k, outliers removed) the transcript document reports. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `max_outlier_fraction` | Max outlier fraction | `number` | config | `0.03` |  | Hard cap on outlier removal as a fraction of turns (m2cv6: 0.03). Applied AFTER outlier_global_percentile and it dominates: a percentile alone removes 17% of a 6-turn asset when 3% was asked for. |
| `single_speaker_mean_dist` | Single speaker mean dist | `number` | config | `0.12` |  | SECOND single-speaker criterion (m2cv6: 0.12), and BOTH must hold. The first is single_speaker_threshold against the final dendrogram height. Testing the mean alone collapses genuine two-speaker conversations to one. |
| `k_penalty` | K penalty | `number` | config | `0.02` |  | Penalty on large k in the combined score, as a fraction of k/max_k (m2cv6: 0.02). Stops a marginal gain in separation from buying an extra speaker. |
| `unreliable_silhouette` | Unreliable silhouette | `number` | config | `0.2` |  | A selected silhouette below this is flagged unreliable in the output (m2cv6: 0.20). Advisory only — the labels do not change, because there is nothing better. |
| `elbow_plateau_pct` | Elbow plateau pct | `number` | config | `0.03` |  | The elbow is the LOWEST k whose silhouette is within this fraction of the best (m2cv6: 0.03). |
| `centroid_trim_percentile` | Centroid trim percentile | `number` | config | `90.0` |  | Speaker centroids are computed twice: a draft mean, then a mean over the turns within this percentile of distance to it (m2cv6: 90.0). Keeps one atypical turn from dragging a centroid toward another speaker. |
| `min_turns_for_trim` | Min turns for trim | `number` | config | `5` |  | Clusters smaller than this skip the centroid trim (m2cv6: 5) — trimming 10% of 3 turns removes a third of the evidence, not periphery. |
| `k_selection_method` | K selection method | `text` | config | `elbow` |  | 'elbow' or 'combined'. Only consulted when the two methods DISAGREE; when they agree that k is used regardless (m2cv6 default: elbow). |
| `num_speakers` | Num speakers | `number (integer)` | wired |  |  | Force an exact speaker count and skip enumeration. Leave null for the normal path — speaker count varies per asset and a fixed count over-splits a two-person interview or merges a six-person panel. |
| `max_k` | Max k | `number (integer)` | wired | `50` |  | Upper bound on enumerated k, bounding the scoring loop. |
| `min_cluster_size` | Min cluster size | `number (integer)` | wired | `2` |  | A cluster smaller than this is not a speaker. 2, matching m2cv6's runtime config — NOT pyannote's static default of 15, which erases secondary speakers. |
| `min_turns_per_speaker` | Min turns per speaker | `number (integer)` | wired | `3` |  | A speaker must own at least this many surviving SENTENCES. Keeps Media2Cloud V6's field name so a parity diff against its recorded clu_cfg still lines up. Sentences in a dissolved cluster lose their label rather than being reassigned: a wrong attribution is worse than an absent one, because identity resolution would bind a real person to someone else's words. |
| `sil_weight` | Sil weight | `number` | wired | `0.6` |  | Silhouette weight in the k-selection score. |
| `ch_weight` | Ch weight | `number` | wired | `0.4` |  | Calinski-Harabasz weight in the k-selection score. |
| `outlier_global_percentile` | Outlier global percentile | `number` | wired | `97.0` |  | Trim this share's complement of worst-fitting sentences, as a proportionate COUNT over the whole asset. 100 disables trimming. The count form is what reproduces m2cv6: floor(263 x 0.03) = 7 is exactly the 7 outliers its run removed. |
| `single_speaker_threshold` | Single speaker threshold | `number` | wired | `0.2` |  | If the asset's mean pairwise voiceprint distance is below this, it is one speaker and enumeration is skipped. Without it, scoring finds structure in a monologue and splits one presenter into two. |
| `utterancesPath` | Utterances Path | `text` | wired | `embeddings` |  | Dot path to the sentence voiceprints, which is what Collect Voiceprints emits. Each item needs id, start, end and a 256-d embedding; an item with no embedding is labelled unclusterable rather than dropped. start and end are required: speaker labels are ordered by first utterance so they stay stable across runs, and collect-entities keys personas on {assetId}:{speaker_id} — a label that moved would mint a second persona for the same voice. |
| `turnsPath` | Turns Path | `text` | wired | `` |  | Deprecated alias for utterancesPath, accepted so a pipeline authored before the unit was corrected to the sentence keeps working. Leave blank. |
| `utterancesArtifact` | Utterances Artifact | `json` | wired |  |  | The sentence voiceprints, as an artifact reference — normally {{nodes.<embed>.output.embeddings_artifact}}. Preferred over utterancesPath: one 256-float vector per sentence is ~1.3 KB and the count follows the content, so the inline form overflows a Step Functions payload at about 200 seconds of audio. An unresolved reference is refused rather than falling back, which would report 'no utterances' and blame the producer. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Global speaker clustering over per-SENTENCE voiceprints. |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
