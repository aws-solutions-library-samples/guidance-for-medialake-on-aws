# Face Cluster

`face-cluster` · latest **1.0.0** · runs as `lambda`

> Groups tracks that are the same person and emits cluster ids that are STABLE within the run.

Groups tracks that are the same person and emits cluster ids that are STABLE within the run. That stability is load-bearing: the cluster id is the join key across face-cluster, face-name, face-suggest and face-resolve, and it is what makes the mint idempotency key converge on a retry instead of creating a duplicate identity. Clustering runs through a TRANSIENT per-run Rekognition collection (up to 1.1.3 {prefix}-{env}-transient-{run}, created here; since 1.2.0 {prefix}-{env}-ft-run-{tenant_hash8}-{run}, opened and deleted through the entities transient-collections routes, see 1.2.0 below), indexed with a few single-face crops per track, searched by face id, and deleted in this node's own terminal step — including on the failure path, because a leaked collection holds face vectors and is a privacy liability rather than a cost one. The transient namespace is disjoint from the tenant namespace, which is what lets this node hold IndexFaces on its own sandbox while holding no write at all on any tenant's persistent collection. The merge is two-tier: one strong similarity merges outright, and several corroborating weak observations of the same pair also merge — a one-tier design has to choose between losing those (one person becomes several clusters) and merging on noise (two people become one). Every search input is a single-face crop cut with fixed padding, because SearchFacesByImage searches with only the largest face in the image; a crop whose second face is comparable in size is discarded and the track's next-ranked frame used instead. This node writes NO DynamoDB rows and has nowhere to write them — a cluster id is run-scoped workflow state with no meaning once the run ends, so it lives in the run artifact and nowhere else.

A merge must also leave a coherent group: qualifying edges have to reach half of the smaller group's tracks, and the larger group's too. The guard tries pairs by shared neighbours rather than in arrival order, which follows random Rekognition FaceIds, so the same faces give the same clusters on every run.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `tracks` |  | face-track's output — the track artifact reference plus the asset id. The frames artifact reference is needed too, to locate the source frames the crops are cut from. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `clusters` |  | clusters is the reference to the immutable cluster artifact — one row per cluster with its track ids, total sampled screen time, frame span, recurring flag and best frames. Every row also carries frame_intervals: the member tracks' frame ranges merged into when the person is ACTUALLY on screen — inclusive ends, sorted, disjoint. frame_start/frame_end are a BOUNDING BOX and overstate presence badly on real material (one cluster spanned 349 s for 22 s of footage, 6.3%), so anything correlating a cluster to a timeline must read the intervals, not the span. cluster_count, recurring_cluster_count and track_count describe the grouping; transient_collection_id records the sandbox that was used and deleted. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `assetId` | Asset ID | `text` | config |  |  | Falls back to the asset id on face-track's output. |
| `tracksArtifact` | Tracks Artifact | `json` | config |  |  | Explicit track-artifact reference. Normally wired from face-track's output. |
| `framesArtifact` | Frames Artifact | `json` | config |  |  | Reference to face-plan's frames artifact, used to resolve a frame index back to its S3 key so a crop can be cut. |
| `framesBucket` | Frames Bucket | `text` | config |  |  | Bucket holding the extracted frames. Defaults to the pipeline data bucket. |
| `cropsPerTrack` | Crops Per Track | `number (integer)` | config | `3` |  | How many best-frame crops of each track are indexed into the sandbox. More than one because a single crop of a person turning their head is a poor probe for the same person facing the other way; a small number because each crop costs an IndexFaces plus a SearchFaces. |
| `searchThreshold` | Sandbox Search Threshold | `number` | config | `75` |  | Similarity floor for the per-run clustering search. Also the WEAK tier: a match at or above this but below the merge threshold counts as one corroborating observation. |
| `mergeSimilarity` | Merge Similarity | `number` | config | `90` |  | Similarity at which one observation merges two tracks outright. |
| `weakCorroboration` | Weak Corroboration | `number (integer)` | config | `2` |  | Weak observations of the SAME pair required to merge it. Corroboration is per pair — counting across pairs would let three unrelated weak matches merge three people. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Groups tracks that are the same person and emits cluster ids that are STABLE |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
