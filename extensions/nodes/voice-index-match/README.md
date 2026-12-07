# Match Voices

Asks the speaker voiceprint index who each of this asset's speakers is, among the voices already indexed, and returns PROPOSALS with their evidence — not links. Binding a voice to a person is the entities domain's decision, and a link written by the pipeline would be a guess no later reader could distinguish from a confirmation; the wrong guess attributes someone's words to another person. Queries several of a speaker's sentences and lets them VOTE rather than averaging them into one centroid, because a centroid over sentences of very different lengths is dominated by whichever was longest. A candidate's standing is how many sentences chose it and its score is the MEAN over those sentences, so one that wins narrowly but consistently beats one that wins once by a wide margin — taking a maximum is exactly the operation that surfaces a lucky accident and hides the sentences that disagreed. This asset's own voiceprints are excluded in the node rather than by the query, because S3 Vectors metadata filtering has no negation.

## Inputs

- `vectors` — any. The vectors Prepare Voice Index Write produced, carrying speaker_id and retained audio per sentence.

## Outputs

- `output` — any. One proposal per speaker: the ranked candidate with its vote count and mean similarity, the runners-up so a close-run decision is visible, and a reason when nothing qualified. Unmatched speakers are included — 'no indexed voice resembles this one' is a real answer.

Runs as `lambda`.
