# Cluster Speakers

Global speaker clustering over per-SENTENCE voiceprints. Agglomerative (average linkage) with the speaker count CHOSEN per asset by enumerating k and scoring each clustering on a silhouette/Calinski-Harabasz blend, then trimming a proportionate share of worst-fitting sentences. Replicates the Media2Cloud V6 diarization workflow's global clustering stage from its runtime clu_cfg — including that the unit is the sentence, which its observed run pins exactly: it trimmed 7 outliers from 263 sentences and floor(263 x 0.03) = 7 matches its 97th percentile. Reduce step: takes every sentence voiceprint for one asset and returns one stable speaker label per sentence. Nothing upstream provides identity — the segmentation step reports only how many people were speaking at a time, because pyannote's local speaker indices are scoped to a 10-second window and must never be stitched.

## Inputs

- `voiceprints` — any. Sentences carrying 256-d WeSpeaker voiceprints and their times, from Collect Voiceprints.

## Outputs

- `output` — any. One stable speaker label per clusterable sentence, plus the clustering provenance (method, k, outliers removed) the transcript document reports.

Runs as `lambda`.
