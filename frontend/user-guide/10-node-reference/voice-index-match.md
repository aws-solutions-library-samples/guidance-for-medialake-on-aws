# Match Voices

`voice-index-match` · latest **1.0.0** · runs as `lambda`

> Asks the speaker voiceprint index who each of this asset's speakers is, among the voices already indexed, and returns PROPOSALS with their evidence — not links.

Asks the speaker voiceprint index who each of this asset's speakers is, among the voices already indexed, and returns PROPOSALS with their evidence — not links. Binding a voice to a person is the entities domain's decision, and a link written by the pipeline would be a guess no later reader could distinguish from a confirmation; the wrong guess attributes someone's words to another person. Queries several of a speaker's sentences and lets them VOTE rather than averaging them into one centroid, because a centroid over sentences of very different lengths is dominated by whichever was longest. A candidate's standing is how many sentences chose it and its score is the MEAN over those sentences, so one that wins narrowly but consistently beats one that wins once by a wide margin — taking a maximum is exactly the operation that surfaces a lucky accident and hides the sentences that disagreed. This asset's own voiceprints are excluded in the node rather than by the query, because S3 Vectors metadata filtering has no negation.

### Inputs

- `vectors` — any. The vectors Prepare Voice Index Write produced, carrying speaker_id and retained audio per sentence.

### Outputs

- `output` — any. One proposal per speaker: the ranked candidate with its vote count and mean similarity, the runners-up so a close-run decision is visible, and a reason when nothing qualified. Unmatched speakers are included — 'no indexed voice resembles this one' is a real answer.

Runs as `lambda`.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `vectors` |  | The vectors Prepare Voice Index Write produced, carrying speaker_id and retained audio per sentence. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `output` |  | One proposal per speaker: the ranked candidate with its vote count and mean similarity, the runners-up so a close-run decision is visible, and a reason when nothing qualified. Unmatched speakers are included — 'no indexed voice resembles this one' is a real answer. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `assetId` | Asset Id | `text` | wired | `` |  | The asset being matched. REQUIRED: it is what excludes this asset's own voiceprints from its own match, and without it every speaker matches themselves with near-perfect confidence. |
| `vectorsPath` | Vectors Path | `text` | wired | `vectors` |  | Dot path to the vector envelope Prepare Voice Index Write produced. |
| `vectorsRef` | Vectors Ref | `array` | wired |  |  | The vector envelope supplied directly, as a whole-value reference. Needed when it is not this node's primary upstream. |
| `routeAlias` | Route Alias | `text` | wired | `audio-speaker-segment` |  | The vector route to query. A route alias, not an index id: reads address the route's read_target, which is what makes a revision cutover invisible to this node. |
| `sentencesPerSpeaker` | Sentences Per Speaker | `number (integer)` | wired | `3` |  | How many of each speaker's sentences to query. Longest first, measured by the clean audio RETAINED rather than the wall-clock span — a four-second sentence of which three were another speaker built its voiceprint from one second. Three is enough to corroborate with one to spare for a sentence whose neighbours are all self-hits. |
| `k` | K | `number (integer)` | wired | `25` |  | Neighbours per query. Deliberately larger than the number of candidates worth considering: the asset's own vectors cannot be excluded by the query, so self-hits consume part of the budget and are dropped afterwards. A speaker with many sentences already indexed would otherwise return nothing but themselves. |
| `minScore` | Min Score | `number` | wired | `0.8` |  | Cosine similarity floor for a candidate worth proposing. 0.8 matches the clustering's own single_speaker_threshold of 0.2 mean distance, so 'the same voice' means one thing on both sides of the index rather than two. A hit below it does not vote at all — a weak hit is evidence about a different voice, not weak evidence for this one. |
| `minVotes` | Min Votes | `number (integer)` | wired | `2` |  | Corroborating sentences required before a candidate is proposed. Two, not one: one sentence agreeing is indistinguishable from one sentence being wrong. A speaker with only one usable sentence yields no proposal, which is the honest outcome. |
| `vectorsArtifact` | Vectors Artifact | `json` | wired |  |  | The shaped voiceprints, as an artifact reference — normally {{nodes.<prep>.output.vectors_artifact}}. Preferred over vectorsRef: the inline form is ~1322 bytes per second of audio. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Asks the speaker voiceprint index who each of this asset's speakers is, among |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
