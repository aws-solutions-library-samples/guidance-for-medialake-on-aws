# Collect Voiceprints

Reads a finished voiceprint job and returns one 256-d WeSpeaker vector per utterance, plus every utterance that could not be embedded and why. Pair it with Submit Voiceprints across a Wait For Async Job step. Accounts for the WHOLE input rather than just the vectors, because the transcript downstream keeps an unlabelled sentence's words and can only do that if it knows the sentence existed. A returned id that was never submitted, or a vector of the wrong width, is a hard failure: both mean the vectors and the utterances are misaligned, and the symptom is a confident wrong speaker label that nothing downstream can detect.

## Inputs

- `job` — any. The resumed Wait For Async Job payload carrying the job handle and the submit step's skip list.

## Outputs

- `output` — any. embeddings (id + 256 floats) and unembeddable (id + reason), covering every utterance submitted. Consumed by Cluster Speakers.

Runs as `lambda`.
