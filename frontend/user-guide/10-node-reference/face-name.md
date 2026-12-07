# Face Name

`face-name` · latest **1.0.0** · runs as `lambda`

> Runs a RecognizeCelebrities plurality vote over each cluster's best frames and emits the lane-ready appearance rows; also marks named faces shown on a screen.

Runs a RecognizeCelebrities plurality vote over each cluster's best frames and emits the lane-ready appearance rows. NO PERSISTENT COLLECTION ACCESS — RecognizeCelebrities is a managed model over public figures and takes no collection, which is the capability boundary that lets a deployment run appearance analysis without ever touching a tenant's stored biometrics. The vote decides two ways, and both are needed: a single match at or above the instant score decides outright, because an unambiguous public figure should not need ten frames and demanding them would leave a plainly recognisable person unnamed on short content; otherwise a plurality needs the datapoint minimum, which stops one lucky frame naming somebody. A tie decides nothing — a tie is precisely where a person should look, and picking either name would fabricate confidence. The rows carry NO personId: personId means the canonical entity id and a cluster id is never one, so writing a run-local cluster id into a field that erasure and rollups both depend on is not an option. clusterId is carried instead, as the join key the identity overlay uses to supply a real personId later. In review-gated modes a name here PRE-FILLS the review rather than skipping it; verificationState records the difference either way, and human_confirmed is unreachable without a human. The vote also carries the provider's stable celebrity Id (celebrityVote.celebrityId), the lookup key that lets a reviewer's confirmation bind durable celebrity evidence to the named identity; an id-less vote omits it.

The node also marks the named clusters' tracks whose face is shown ON A SCREEN. With `tracksArtifact` wired to face-track's artifact and `screenExclusion` on, every track of a decided cluster is probed once with DetectLabels on its best frame; a track is on a screen when at least 80% of its face box lies inside a Monitor, Screen, TV, Television, Laptop, Computer, Tablet Computer, phone, Projection Screen or Display instance whose own confidence is 75 or more. Each covered named cluster gains `intervals_excluding_screens` (its presence without those tracks) and `screen_track_ids`, beside the unchanged `intervals`, so a scene step can leave out a person who appears in a scene only as a picture. The fields are omitted when the check did not cover the cluster, and a track the probe never reached counts as not on a screen. DetectLabels takes image bytes and creates nothing, so the node still touches no collection.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `clusters` |  | face-cluster's output — the cluster artifact reference plus the asset id. The frames artifact reference is needed too, to locate the frames the celebrity calls are made against. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `appearances` |  | appearances is the reference to the immutable appearance artifact — write-ready {timeRange, payload} rows for the appearances.people timeline lane, without personId. A decided row's celebrityVote also carries wikidataQid when the provider returned one; an id-less vote omits the key. segments_namespace names the lane a downstream update-asset-metadata step (grain=segments, itemsSourceUri) writes them into; this node performs no metadata write of its own, because exactly two nodes may and the point is that the write is visible in the DAG. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `assetId` | Asset ID | `text` | config |  |  | Falls back to the asset id on face-cluster's output. |
| `clustersArtifact` | Clusters Artifact | `json` | config |  |  | Explicit cluster-artifact reference. Normally wired from face-cluster's output. |
| `framesArtifact` | Frames Artifact | `json` | config |  |  | Reference to face-plan's frames artifact, used to resolve a frame index back to its S3 key. |
| `framesBucket` | Frames Bucket | `text` | config |  |  | Bucket holding the extracted frames. Defaults to the pipeline data bucket. |
| `frameIntervalSec` | Frame Interval (seconds) | `number` | config | `1` |  | Sampling interval, used to convert a cluster's frame span into the segment's OTIO time range. |
| `celebrityNaming` | Public-Figure Naming | `boolean` | config | `true` |  | Per-node opt-out from RecognizeCelebrities. The deployment flag faces.celebrity_naming_enabled dominates: with it off no celebrity call is made whatever this says, and nameSource celebrity_vote never occurs. Turning it off here still produces the appearance rows — unnamed clusters are still appearances. |
| `voteFrames` | Vote Frames Per Cluster | `number (integer)` | config | `24` |  | How many of a cluster's best frames the celebrity call is made against. They are drawn at an even stride across the cluster's WHOLE frame list, not taken from its start: best frames run in track order, which is chronological, so a prefix samples a cluster's opening seconds rather than the cluster and names it after whoever dominates its opening. MUST exceed voteMinDatapoints: reaching that many COUNTED votes out of that many ASKED frames needs every frame to return a celebrity on the cluster's own face box, and frames routinely return none — so an equal value made the plurality tier unreachable and left whichever single match scored highest deciding alone. That named a 556-track cluster of one actor after a different one, from 3 matches in its first 10 frames. 24 rather than more because the plan is served in priority order under voteBudgetSeconds: at 24 every recurring cluster is still reached, at 40 the largest ones eat the budget and a third of them are not. |
| `voteMinDatapoints` | Vote Minimum Datapoints | `number (integer)` | config | `10` |  | Counted votes required before a plurality name is considered at all. |
| `voteMinScore` | Vote Minimum Score | `number` | config | `90` |  | Minimum celebrity match score counted as a vote. Votes below it are not counted at all — counting weak guesses lets ten of them outvote one strong one. |
| `voteInstantScore` | Vote Instant Score | `number` | config | `95` |  | Score at which one datapoint decides the name outright. |
| `voteConcurrency` | Vote Concurrency | `number (integer)` | config | `8` |  | Celebrity calls made in parallel. The default stays well inside Rekognition's per-account TPS quota; throttled calls back off and retry. |
| `voteBudgetSeconds` | Vote Budget (seconds) | `number` | config | `180` |  | Wall-clock budget for celebrity calls. When it runs out no new call starts; unreached clusters are written unnamed instead of failing the run. Keep it well under the node timeout. |
| `tracksArtifact` | Tracks Artifact | `json` | config |  |  | Reference to face-track's tracks artifact. Needed only by the on-screen check: a cluster carries merged presence, and leaving its screen tracks out of that presence needs each track's own frame span. Unwired, the check does not run and named clusters carry intervals alone. |
| `screenExclusion` | Mark Faces Shown On Screens | `boolean` | config | `true` |  | Per-node switch for the on-screen check. On, each track of a named cluster is probed once with DetectLabels and the named cluster gains intervals_excluding_screens. Off, no DetectLabels call is made and named clusters carry no intervals_excluding_screens. |
| `screenProbeConcurrency` | Screen Probe Concurrency | `number (integer)` | config | `8` |  | DetectLabels calls made in parallel. The default stays well inside the account's per-operation TPS quota. |
| `screenProbeBudgetSeconds` | Screen Probe Budget (seconds) | `number` | config | `120` |  | Wall-clock budget for the screen probe, counted from when it starts (after the vote). When it runs out no new call starts and the unprobed tracks count as not on a screen. Keep the vote budget plus this well under the node timeout. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Runs a RecognizeCelebrities plurality vote over each cluster's best frames |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
