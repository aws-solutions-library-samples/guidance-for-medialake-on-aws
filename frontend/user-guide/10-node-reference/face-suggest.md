# Face Suggest

`face-suggest` · latest **1.0.0** · runs as `lambda`

> Asks the Entity Service who each face cluster is. Match exclusions (keep-distinct decisions) are only added or lifted by reviewers and administrators; this node reads them and never writes them.

The ONLY pipeline node that reads a tenant's persistent face collection. Resolves the collection through GET /entities/face-collection — a route call, never a registry query, because a node cannot read another service's table and because a node re-deriving the collection id would diverge silently the moment the derivation changed. Then one SearchFacesByImage per cluster best-crop, cut as a single-face crop with fixed padding because SearchFacesByImage searches with only the largest face in the image. It writes NO rows and has no datastore to write them to; it produces two artifacts instead. The 'candidate' artifact holds one record per cluster with best-frame crops, the celebrity vote and the ranked collection matches — each recording the face_model_version and the specific matched_face_id it hit, because a similarity score is meaningless without the model that produced it. This is the one artifact read by something outside the run: review creation builds its payload from it, and copies rather than references it. The 'identity-overlay' artifact holds the sparse personId assignments for matches the policy allows to resolve. Matches are routed by band: below the review floor a match is evidence only, retained rather than discarded because it is still information; between the floor and the accept threshold it becomes a review; at or above the accept threshold it is eligible for unattended acceptance, and only where the deployment and pipeline both allow it. Match exclusions (keep-distinct decisions) are consulted before ANY reuse — a human's keep-these-distinct decision is never overridden by automation, and a failed constraint lookup stops the step rather than being read as 'no constraints'. A collection that does not exist yet is an empty tenant, not an error.

### Match exclusions

A match exclusion is a keep-distinct decision: two identities that must never be merged or reused
for each other. This node reads them before it proposes any reuse and never writes them. Only
reviewers and administrators can add or lift a match exclusion, so a pipeline cannot override
one.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `appearances` |  | face-name's output — the appearance artifact reference (for carrying the celebrity vote onto the candidate record) plus the cluster and frames artifact references and the asset id. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `candidates` |  | candidates is the reference to the candidate artifact — one record per cluster with ranked collection matches, each carrying its route (evidence \| review \| accept). identity_overlay is the reference to the sparse personId assignments. collection_id (comma-joined ids of the indexes the Entity Service searched) / collection_exists report what was searched; cluster_count, matched_count, review_count and accepted_count report the outcome. resolve_chunks is the fan-out plan for face-resolve — one descriptor per bounded group of clusters that could actually resolve, each naming its cluster ids and the candidate artifact; it is empty when nobody recurs and nothing matched, so the Map iterates nothing. review_chunks is the fan-out plan for identity-review — ONE cluster per descriptor, because a review asks a person about one identity and a task token is per invocation. Which clusters it names depends on review_mode: 'required' includes both the review band and unnamed recurring clusters, 'confidence' only the review band, and 'off' is always empty. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `assetId` | Asset ID | `text` | config |  |  | Falls back to the asset id on face-name's output. |
| `reviewMode` | Review Mode | `select` | config | `required` |  | Per-pipeline review policy. 'required' is the default and makes every candidate resolution an identity.naming review, whatever the score. 'confidence' applies the bands as written. 'off' creates no reviews and folds the review band into evidence-only — never into acceptance, because turning reviews off must not promote matches that needed one. 'confidence' and 'off' both require the deployment's faces.unattended_identities flag and are rejected at pipeline deploy without it. |
| `identityAutoAccept` | Identity Auto-Accept | `number` | config | `99` |  | Similarity at or above which a match may resolve without a human. Floored at 95 and rejected below that at pipeline deploy. Raising it raises review volume in the ambiguous band, which is the intended cost. |
| `identityReviewFloor` | Identity Review Floor | `number` | config | `85` |  | Similarity at or above which a match is worth a human's attention. Below it, evidence only. Lowering it does not create risk — it creates review volume. |
| `searchThreshold` | Search Threshold | `number` | config | `80` |  | Floor passed to the Entity Service's identify route as minSimilarity (and on to SearchFacesByImage). Below this no match is returned at all, so nothing weaker ever enters the evidence chain. |
| `matchesPerCluster` | Matches Per Cluster | `number (integer)` | config | `3` |  | Ranked matches retained per cluster. The tail is evidence rather than a proposal — a reviewer benefits from seeing the runner-up. |
| `clustersPerResolveChunk` | Clusters Per Resolve Chunk | `number (integer)` | config | `5` |  | How many clusters each face-resolve invocation is given, via the resolve_chunks fan-out plan on this node's output. face-resolve runs at API_PARALLEL (35 seconds) and each cluster is up to four sequential API round-trips, so five is about twenty calls per invocation. Raising it risks a chunk that cannot finish inside its own budget. |
| `clustersArtifact` | Clusters Artifact | `json` | config |  |  | Explicit cluster-artifact reference. |
| `framesArtifact` | Frames Artifact | `json` | config |  |  | Reference to face-plan's frames artifact, used to resolve a frame index back to its S3 key. |
| `appearancesArtifact` | Appearances Artifact | `json` | config |  |  | Reference to face-name's appearance artifact, used to carry the celebrity vote onto the candidate record. Optional — with public-figure naming off there is no vote to carry. |
| `framesBucket` | Frames Bucket | `text` | config |  |  | Bucket holding the extracted frames. Defaults to the pipeline data bucket. |
| `derivedBucket` | Derived Bucket | `text` | config |  |  | Bucket the reviewer crops are published to, so they outlive the run. Defaults to the deployment's derived bucket; without one no crop is published and no face vector can be stored. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Asks the Entity Service who each face cluster is. Match exclusions |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
