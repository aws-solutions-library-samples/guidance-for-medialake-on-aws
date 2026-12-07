# Submit Voiceprints

Submits one batch of utterances to WeSpeaker ResNet34-LM for 256-d voiceprinting and hands a job handle to a Wait For Async Job step. Pair it with Collect Voiceprints. The unit is a SENTENCE, which is Media2Cloud V6's clustering unit — its observed run trimmed 7 outliers from 263 sentences and floor(263 x 0.03) = 7 matches its 97th percentile exactly. Implements exclude_overlap: each utterance has the regions where two people spoke at once removed, and the surviving spans are concatenated into one utterance by the model. Measured against the real graph, excluding a one-second interjection from a five-second sentence moves the voiceprint an order of magnitude closer to a clean reference of the same voice — so an unexcluded overlap does not error, it produces a voiceprint sitting between two people. An utterance left with too little clean audio is reported with a reason, never dropped: it still carries transcript text.

## Inputs

- `utterances` — any. Sentences to voiceprint plus the overlap regions to exclude.

## Outputs

- `output` — any. event_source and job_id flat at the top, plus the utterances that were skipped and why. A null handle when nothing was embeddable.

Runs as `lambda`.

## 1.1.0

`utterances` takes the utterances as a value, read instead of `utterancesPath` when set
(`{{nodes.speakers_plan.output.sentences}}`). The live-hour pipeline lists a new stretch's
utterances in one step and stages its audio in the next, so they are not on this step's input.
An unresolved reference is refused.
