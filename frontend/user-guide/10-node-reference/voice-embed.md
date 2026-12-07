# Collect Voiceprints

`voice-embed` · latest **1.0.0** · runs as `lambda`

> Reads a finished voiceprint job and returns one 256-d WeSpeaker vector per utterance, plus every utterance that could not be embedded and why.

Reads a finished voiceprint job and returns one 256-d WeSpeaker vector per utterance, plus every utterance that could not be embedded and why. Pair it with Submit Voiceprints across a Wait For Async Job step. Accounts for the WHOLE input rather than just the vectors, because the transcript downstream keeps an unlabelled sentence's words and can only do that if it knows the sentence existed. A returned id that was never submitted, or a vector of the wrong width, is a hard failure: both mean the vectors and the utterances are misaligned, and the symptom is a confident wrong speaker label that nothing downstream can detect.

### Inputs

- `job` — any. The resumed Wait For Async Job payload carrying the job handle and the submit step's skip list.

### Outputs

- `output` — any. embeddings (id + 256 floats) and unembeddable (id + reason), covering every utterance submitted. Consumed by Cluster Speakers.

Runs as `lambda`.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `job` |  | The resumed Wait For Async Job payload carrying the job handle and the submit step's skip list. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `output` |  | embeddings (id + 256 floats) and unembeddable (id + reason), covering every utterance submitted. Consumed by Cluster Speakers. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Reads a finished voiceprint job and returns one 256-d WeSpeaker vector per |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
